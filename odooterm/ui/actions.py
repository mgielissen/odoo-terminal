"""Running Odoo actions: windows, wizards, reports, links and notifications."""

from __future__ import annotations

import atexit
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .. import expr
from ..arch import Node
from ..i18n import tr
from ..rpc import OdooError
from ..values import clean, html_to_text
from .dialogs import Preview, expand_path

if TYPE_CHECKING:
    from .app import App

ANALYSIS = ("pivot", "graph")


def download_dir() -> Path:
    if shutil.which("xdg-user-dir"):
        try:
            found = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=5).stdout
            if found.strip() and Path(found.strip()).is_dir():
                return Path(found.strip())
        except (OSError, subprocess.SubprocessError):
            pass
    return Path.home()


def safe_name(name: str) -> str:
    name = clean(name).replace("/", "-").replace("\\", "-").strip(". ")
    return name[:150] or tr("bestand")


def free_path(folder: Path, name: str) -> Path:
    path = folder / safe_name(name)
    number = 1
    while path.exists():
        path = folder / f"{Path(safe_name(name)).stem}-{number}{Path(safe_name(name)).suffix}"
        number += 1
    return path


#: kinds of files that only hold data; anything else can be a program, or hold one such as a macro
PLAIN_FILES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".pdf", ".txt", ".csv",
               ".docx", ".xlsx", ".pptx", ".mp3", ".mp4", ".ogg", ".wav", ".eml"}
OFFICE_FILES = {".docx", ".xlsx", ".pptx"}
#: how archives, old Office files, RTF, markup, scripts and programs start; some programs look at this and not at the name
OTHER_STARTS = (b"PK", b"\xd0\xcf\x11\xe0", b"{\\rtf", b"<", b"#!", b"[Desktop", b"MZ", b"\x7fELF")


def only_data(name: str, content: bytes) -> bool:
    """Whether a file only holds data, by its name and by what is in it."""
    kind = Path(name).suffix.lower()
    if kind not in PLAIN_FILES:
        return False
    if kind not in OFFICE_FILES:
        return not content[:1024].removeprefix(b"\xef\xbb\xbf").lstrip().startswith(OTHER_STARTS)
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            parts = [part.lower() for part in archive.namelist()]
    except (zipfile.BadZipFile, ValueError, NotImplementedError):
        return False
    return "[content_types].xml" in parts and not any(
        word in part for part in parts for word in ("vba", "activex", "embeddings", "macrosheets", "meta-inf/"))


def has_desktop() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and bool(shutil.which("xdg-open"))


def open_external(target: str) -> None:
    subprocess.Popen(["xdg-open", target], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def printers() -> tuple[list[str], str]:
    """The printers CUPS knows and the default one, if there is one."""
    def lpstat(option: str) -> str:
        try:
            return subprocess.run(["lpstat", option], capture_output=True, text=True, timeout=15,
                                  env={**os.environ, "LC_ALL": "C.UTF-8"}).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
    default = lpstat("-d").partition("destination: ")[2].strip()
    return lpstat("-e").split(), default


#: client actions that can be opened from a menu
CLIENT_TAGS = ("mail.action_discuss", "home", "reload", "soft_reload", "reload_context", "display_notification")


class Actions:
    def __init__(self, app: "App") -> None:
        self.app = app

    @property
    def session(self):
        return self.app.session

    def run(self, action: Any, context: dict | None = None, *, on_close: Callable | None = None,
            res_id: int | None = None) -> None:
        """Run an action: a number, an XML id, or a dict as returned by Odoo."""
        for _ in range(20):  # a server action can return a next action
            if action and isinstance(action, (int, str)) and action is not True:
                action = self.session.load_action(action, context)
            if not action or not isinstance(action, dict):
                return self.close(on_close)
            kind = action.get("type") or "ir.actions.act_window"
            if kind == "ir.actions.server":
                action = self.session.run_action(action["id"], {**(context or {}), **self._context(action, context)})
                continue
            if kind == "ir.actions.act_window":
                return self.window(action, context, on_close, res_id)
            if kind == "ir.actions.act_window_close":
                self._infos(action)
                return self.close(on_close)
            if kind == "ir.actions.report":
                self.report(action, context)
                if action.get("close_on_report_download"):
                    self.close(on_close)
                return None
            if kind == "ir.actions.act_url":
                self.url(action)
                if action.get("close"):
                    self.close(on_close)
                return None
            if kind == "ir.actions.client":
                return self.client(action, context, on_close)
            raise OdooError(tr("Actie van het type {kind} wordt niet ondersteund.", kind=kind))
        raise OdooError(tr("Odoo blijft vervolgacties sturen; na {number} is het programma gestopt.", number=20))

    def _infos(self, action: dict) -> None:
        effect = action.get("effect") or {}
        if effect.get("message"):
            self.app.say(html_to_text(effect["message"]), "good")

    def close(self, on_close: Callable | None = None) -> None:
        """Close the active wizard and refresh what is below it."""
        screen = self.app.screen
        if screen is not None and screen.dialog:
            callback = screen.on_close
            self.app.pop(force=True)
            if callback:
                callback()
        elif screen is not None:
            screen.resume()
        if on_close:
            on_close()

    def _context(self, action: dict, extra: dict | None) -> dict:
        names = {**self.session.context, **(extra or {}), "context": {**self.session.context, **(extra or {})},
                 "uid": self.session.uid, "allowed_company_ids": self.session.company_ids}
        return expr.context(action.get("context"), names)

    def window(self, action: dict, extra: dict | None = None, on_close: Callable | None = None,
               res_id: int | None = None) -> None:
        from .form import FormScreen
        from .list import ListScreen
        from .analysis import AnalysisScreen
        from .agenda import AgendaScreen
        from .kanban import KanbanScreen
        from .activities import ActivityScreen

        keep = {key: value for key, value in (extra or {}).items()
                if key in ("active_id", "active_ids", "active_model")}
        context = {**keep, **self._context(action, extra)}
        names = {**self.session.context, **context, "context": {**self.session.context, **context},
                 "uid": self.session.uid, "allowed_company_ids": self.session.company_ids}
        action = {**action, "context": context, "domain": expr.domain(action.get("domain"), names)}
        views = [tuple(view) for view in action.get("views") or [
            (action.get("view_id") or False, mode.strip()) for mode in (action.get("view_mode") or "list,form").split(",")]]
        views = [(view[0] if isinstance(view, (list, tuple)) else view, "list" if mode == "tree" else mode)
                 for view, mode in views]
        action["views"] = views
        modes = [mode for _, mode in views]
        res_id = res_id or action.get("res_id") or None
        dialog = action.get("target") == "new"

        previous = self.app.screen
        if previous is not None and previous.dialog:
            on_close = on_close or previous.on_close
            self.app.pop(force=True, resume=False)
        if (res_id and "form" in modes) or modes[0] == "form":
            screen = FormScreen(self.app, action["res_model"], res_id, action=action, dialog=dialog)
        elif modes[0] in ANALYSIS:
            screen = AnalysisScreen(self.app, action)
        elif modes[0] == "calendar":
            screen = AgendaScreen(self.app, action)
        elif modes[0] == "activity":
            screen = ActivityScreen(self.app, action)
        else:
            board = KanbanScreen(self.app, action) if modes[0] == "kanban" and not dialog else None
            # cards without columns are easier to read as a list
            screen = board if board and board.group else ListScreen(self.app, action, dialog=dialog)
        screen.on_close = on_close
        if action.get("target") == "main":
            self.app.home()
        self.app.push(screen)
        if action["res_model"] == "auth_totp.wizard":
            screen.show_qr(screen.record)

    def other_views(self, screen, current: str) -> list[tuple[str, str]]:
        """The views to choose from with F11; everything can be shown as a list."""
        labels = {"list": tr("Lijst"), "kanban": tr("Kanban"), "calendar": tr("Agenda"), "pivot": tr("Draaitabel"),
                  "graph": tr("Grafiek"), "activity": tr("Activiteiten")}
        return [(mode, label) for mode, label in labels.items()
                if mode != current and (mode in screen.views or mode == "list")]

    def switch(self, screen, mode: str) -> None:
        """Show the same data in another view (F11)."""
        from .activities import ActivityScreen
        from .agenda import AgendaScreen
        from .analysis import AnalysisScreen
        from .kanban import KanbanScreen
        from .list import ListScreen
        kinds = {"kanban": KanbanScreen, "calendar": AgendaScreen, "pivot": AnalysisScreen, "graph": AnalysisScreen,
                 "activity": ActivityScreen}
        new = kinds.get(mode, ListScreen)(self.app, screen.action, search=screen.search)
        if mode in ANALYSIS:
            new.mode = mode
        if mode == "kanban" and not new.group and not (new.search.ask_group() and new.group):
            return
        new.on_close = screen.on_close
        self.app.replace(new)

    def button(self, node: Node, model: str, ids: list[int], context: dict | None = None,
               names: dict | None = None, on_close: Callable | None = None) -> bool:
        """Press a button. ``False`` if the user declines the confirmation."""
        if node.get("confirm") and not self.app.confirm(node.get("confirm")):
            return False
        base = {key: value for key, value in (context or {}).items()
                if not key.startswith(("default_", "search_default_")) and key != "group_by"
                and not key.endswith("_view_ref")}
        extra = expr.context(node.get("context"), names)
        active = {"active_model": model, "active_id": ids[0] if ids else False, "active_ids": ids}
        name = node.get("name")
        if node.get("type") == "action":
            merged = {**base, **extra, **active}
            action = self.session.load_action(int(name) if name.isdigit() else name, merged)
            self.run(action, merged, on_close=on_close)
        else:
            args: list = [ids]
            if node.get("args"):
                parsed = expr.evaluate(node.get("args"), names)
                args += list(parsed) if isinstance(parsed, (list, tuple)) else [parsed]
            action = self.session.button(model, name, args, {**base, **extra})
            self.run(action, {**base, **extra, **active}, on_close=on_close)
        return True

    def client(self, action: dict, context: dict | None, on_close: Callable | None) -> None:
        tag, params = action.get("tag") or "", action.get("params") or {}
        if tag == "display_notification":
            text = html_to_text(params.get("message"))
            for link in params.get("links") or []:
                text = text.replace("%s", clean(link.get("label", "")), 1)
            if params.get("title"):
                text = f"{params['title']}: {text}" if text else params["title"]
            style = {"danger": "error", "warning": "warn", "success": "good"}.get(params.get("type"), "bright")
            following = params.get("next")
            if following:
                self.run(following, context, on_close=on_close)
            else:
                self.close(on_close)
            if style == "error" or len(text) > 120:
                self.app.message(text, params.get("title") or tr("Melding"))
            else:
                self.app.say(text, style)
        elif tag in ("reload", "soft_reload", "reload_context"):
            self.app.refresh_user()
            self.close(on_close)
        elif tag == "mail.action_discuss":
            from .chatter import ChannelsScreen
            self.app.push(ChannelsScreen(self.app))
        elif tag == "mail.store_insert":  # Odoo 20: data for the browser, then the real action
            if params.get("next_action"):
                self.run(params["next_action"], on_close=on_close)
            else:
                self.close(on_close)
        elif tag == "home":
            self.app.home()
        elif tag == "action_send_mail_callback":  # the mail wizard is done
            self.close(on_close)
            self.app.say(tr("Bericht verstuurd."), "good")
        elif tag in ("project_show_template_notification", "project_template_show_notification"):
            if params.get("next"):
                self.run(params["next"], context, on_close=on_close)
            else:
                self.close(on_close)
        elif tag == "display_exception":
            raise self.session._error(params)
        else:
            self.app.say(tr("Dit onderdeel bestaat alleen in de browser."), "warn")

    def usable(self, action: dict) -> bool:
        """Whether an action from a menu does something here, or only exists in the browser."""
        if action.get("type") == "ir.actions.client":
            return action.get("tag") in CLIENT_TAGS
        if action.get("type") == "ir.actions.act_url":
            return self._is_download(self._full_url(action), action)
        return True

    def _full_url(self, action: dict) -> str:
        return urllib.parse.urljoin(self.session.url + "/", str(action.get("url") or ""))

    def _is_download(self, full: str, action: dict) -> bool:
        parts = urllib.parse.urlsplit(full)
        return full.startswith(self.session.url + "/") and (
            action.get("target") == "download" or parts.path.startswith(("/web/content", "/web/image"))
            or "download=" in parts.query)

    def url(self, action: dict) -> None:
        full = self._full_url(action)
        if self._is_download(full, action):
            content, name = self.session.download(full)
            self.save_file(content, name or Path(urllib.parse.urlsplit(full).path).name)
        else:
            self.app.say(tr("Dit onderdeel bestaat alleen in de browser."), "warn")

    def save_file(self, content: bytes, name: str) -> Path | None:
        """Ask where the file should go and save it."""
        text = self.app.ask(tr("Bestand bewaren"), tr("Opslaan als:"), str(free_path(download_dir(), name)))
        if not text:
            return None
        path = expand_path(text)
        if path.is_dir():
            path = free_path(path, name)
        if path.exists() and not self.app.confirm(tr("{path} bestaat al. Overschrijven?", path=path)):
            return None
        try:
            path.write_bytes(content)
        except OSError as exc:
            reason = exc.strerror or exc
            raise OdooError(tr("Bewaren mislukt: {reason}", reason=reason)) from exc
        self.app.say(tr("Bewaard: {path}", path=path), "good")
        return path

    def report(self, action: dict, context: dict | None = None) -> None:
        merged = {**(context or {}), **self._context(action, context)}
        ids = merged.get("active_ids") or ([merged["active_id"]] if merged.get("active_id") else [])
        action = {**action, "context": {k: v for k, v in merged.items() if _jsonable(v)}}
        self.app.busy(tr("Rapport maken"))
        content, name = self.session.report(action, ids)
        self.show_file(content, name)

    def show_file(self, content: bytes, name: str) -> None:
        """Show a file as text, from where it can be saved or printed. Without text (a photo) offer the choices."""
        pdf, printer = content.startswith(b"%PDF"), bool(shutil.which("lp"))
        text = ""
        if not pdf and _is_text(content) or pdf and shutil.which("pdftotext"):
            text = _as_text(content, pdf)
        if text.strip(" \n─"):
            choice = self.app.dialog(Preview(name, text, printer=printer, page=pdf))
        else:
            options = [("save", tr("Bewaren als bestand"))]
            if has_desktop() and not pdf:
                options.append(("open", tr("Openen in een programma")))
            if printer:
                options.append(("print", tr("Afdrukken op de printer")))
            choice = self.app.choose(f"{name} ({len(content) // 1024 + 1} kB)", options)
        if choice == "save":
            self.save_file(content, name)
        elif choice == "print":
            self.print_file(content, name)
        elif choice == "open":
            file_name = safe_name(name)
            if not only_data(file_name, content) and not self.app.confirm(
                    tr("{name} kan een programma bevatten. Open het alleen als u de afzender vertrouwt. Toch openen?", name=file_name)):
                return
            folder = Path(tempfile.mkdtemp(prefix="odooterm-"))
            atexit.register(shutil.rmtree, folder, ignore_errors=True)  # the other program may need it until then
            path = folder / file_name
            path.write_bytes(content)
            open_external(str(path))
            self.app.say(tr("Geopend: {name}", name=name), "good")

    def print_file(self, content: bytes, name: str) -> None:
        """Send a file to a printer; with several printers ask which one, starting at the one used last."""
        self.app.busy(tr("Printers zoeken"))
        names, default = printers()
        if not names:
            raise OdooError(tr("Er is geen printer ingesteld op deze computer."))
        printer = names[0]
        if len(names) > 1:
            last = self.app.config.printer
            printer = self.app.choose(tr("Afdrukken op"), [(n, n) for n in names], last if last in names else default)
            if not printer:
                return
        with tempfile.TemporaryDirectory(prefix="odooterm-") as folder:
            path = Path(folder) / safe_name(name)
            path.write_bytes(content)
            try:
                result = subprocess.run(["lp", "-d", printer, "-t", safe_name(name), "--", str(path)],
                                        capture_output=True, text=True, timeout=60)
            except (OSError, subprocess.SubprocessError) as exc:
                raise OdooError(tr("Afdrukken mislukt: {stderr}", stderr=exc)) from exc
        if result.returncode:
            raise OdooError(tr("Afdrukken mislukt: {stderr}", stderr=clean(result.stderr)))
        self.app.say(tr("Naar {printer} gestuurd: {name}", printer=printer, name=name), "good")
        if len(names) > 1 and printer != self.app.config.printer:
            self.app.config.printer = printer
            try:
                self.app.config.save()
            except OSError:
                pass  # only a preference


def _jsonable(value: Any) -> bool:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _is_text(content: bytes) -> bool:
    if b"\0" in content[:4096]:
        return False
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _as_text(content: bytes, pdf: bool) -> str:
    if not pdf:
        return content.decode("utf-8", "replace")
    try:
        result = subprocess.run(["pdftotext", "-layout", "-", "-"], input=content, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OdooError(tr("Rapport kan niet worden getoond: {exc}", exc=exc)) from exc
    text = re.sub("[\u200b\u2060\ufeff]", "", result.stdout.decode("utf-8", "replace"))  # they take no room on paper
    return text.replace("\f", "\n" + "─" * 60 + "\n")
