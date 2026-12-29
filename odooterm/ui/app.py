"""The application: screen stack, main loop, messages and error handling."""

from __future__ import annotations

import curses
import datetime as dt
import os
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from .. import arch, expr, i18n
from ..api import ApiSession
from ..config import Config
from ..i18n import tr
from ..rpc import AuthFailed, OdooError, ServerError, Session, SessionExpired, TotpRequired
from ..values import InputError, Locale, clean, clip, pad, width
from . import clipboard, work
from .actions import Actions
from .chatter import ChatterScreen
from .dialogs import Choice, Dialog, Message, Prompt
from .finder import Finder, search_domain
from .scanner import scan
from .screen import Screen
from .terminal import THEMES, Terminal

#: how old (in seconds) the counters for activities and messages may become
WORK_AGE = 30
DESKS = 9  #: that can be open next to each other


def clock() -> float:
    """Seconds that also count while the computer is asleep, where the system can tell."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()


HELP = """TOETSEN OP ELK SCHERM
F1         Deze hulp
F3         Menu uitklappen boven dit scherm; nog eens F3: hoofdmenu
F12, Esc   Eén stap terug
F5         Gegevens verversen
^G         Zoeken: menu's, klanten, orders, facturen, producten en meer
^D         Openstaand werk: activiteiten, berichten en gesprekken
^Z         Naar een ander scherm; de eerste keer opent er een nieuw naast dit
^Y         Laatst geopende records
^X         Barcode scannen: opent wat erbij hoort, of telt producten op een order
^K         Kopiëren naar het klembord: een waarde, een regel, een tabel of een link
^N         Nieuw record (in lijsten en formulieren)
^L         Scherm opnieuw tekenen
^Q         Afmelden; op het aanmeldscherm: stoppen

Werkt een functietoets niet omdat het terminalvenster die zelf gebruikt?
Gebruik dan ^S=F2  ^R=F5  ^F=F7  ^B=F8  ^A=F9  ^T=F10  ^W=F11
of Alt+cijfer (Alt+1 = F1 ... Alt+0 = F10, Alt+- = F11, Alt+= = F12)."""


class App:
    def __init__(self, config: Config, session: Session | None = None) -> None:
        self.config = config
        arch.hide_widgets(config.secret_widgets)
        self.session: Session | None = session
        self.locale = Locale()
        self.term: Terminal = None
        self.desks: list[list[Screen]] = [[]]  #: work next to each other (Ctrl+Z): for each a pile of screens
        self.desk = self.last_desk = 0  #: the one in front, and the one before that
        self.waiting: list[tuple[Screen, list[Screen]]] = []  #: screens that others wait for, and the desk they are on
        self.dialogs: list[Dialog] = []
        self.actions = Actions(self)
        self.menus: dict = {}
        self.usable_actions: dict[int, bool] = {}  #: whether a menu action works outside the browser
        self.running = True
        self.debug = False
        self.status, self.status_style = "", "bright"
        self._drawing = False
        self.locked = False  #: nothing but the question for the password may be on the screen
        self.typed_at = clock()  #: when the last key was pressed
        self.errors = 0
        self.start_action: str | None = None
        self.work: dict = {}  #: activities and unread messages
        self.work_at: float | None = None  #: when that was fetched; None: fetch it again
        self.recent: list[tuple[str, int, str, dict]] = []  #: the records opened last: model, id, title and action

    def run(self) -> None:
        curses.wrapper(self._main)

    def _main(self, window) -> None:
        self.term = Terminal(window, self.config.theme)
        if self.config.damaged:
            self.message(tr("Het instellingenbestand {path} kan niet worden gelezen. Bij het bewaren van nieuwe instellingen blijft "
                            "het oude bestand bestaan als {spare}.", path=self.config.path, spare=self.config.spare_path().name), tr("Let op"))
        while self.running:
            self.stack, self.dialogs = [], []
            if self.session is None or not self.session.uid:
                from .login import LoginScreen
                i18n.use(i18n.FALLBACK)  # the language of the user is only known after logging in
                self.push(LoginScreen(self))
            else:
                self.start_session(self.session)
            self.loop()

    def start_session(self, session: Session) -> None:
        """Go to the main menu after a successful login."""
        from .menu import MenuScreen
        self.session = session
        self.typed_at = clock()
        session.on_call = self.busy
        self.load_locale()
        self.usable_actions, self.recent, self.debug = {}, [], False
        self.work, self.work_at = {}, None
        self.export_format = "xlsx"
        self.unknown_models: set[str] = set()  #: models that are not there, or not for this user
        self.reload_menus()
        self.stack, self.waiting = [MenuScreen(self)], []
        if self.start_action:
            action, self.start_action = self.start_action, None
            self.guard(lambda: self.actions.run(int(action) if action.isdigit() else action))

    def load_locale(self) -> None:
        lang = {}
        try:
            rows = self.session.call("res.lang", "search_read", [["code", "=", self.session.context.get("lang")]],
                                     ["date_format", "time_format", "decimal_point", "thousands_sep"], limit=1)
            lang = rows[0] if rows else {}
        except OdooError:
            pass
        i18n.use(self.session.context.get("lang"))
        self.locale = Locale(lang, self.session.context.get("tz") or None, self.session.info.get("currencies"))
        expr.use_timezone(self.locale.tz)

    def refresh_user(self) -> None:
        """Pick up changed preferences (language, time zone) without logging in again."""
        self.session.refresh()
        self.load_locale()
        self.reload_menus()

    def reload_menus(self) -> None:
        """Load the menus, without what only exists in the browser."""
        menus = self.session.menus(self.debug)
        for menu in menus.values():
            number = menu.get("actionID")
            if number and menu.get("actionModel") in ("ir.actions.client", "ir.actions.act_url"):
                if number not in self.usable_actions:
                    try:
                        action = self.session.jsonrpc("/web/action/load", {"action_id": number}) or {}
                    except ServerError:
                        action = {}
                    self.usable_actions[number] = self.actions.usable(action)
                if not self.usable_actions[number]:
                    menu["actionID"] = False
        self.menus = menus

    @property
    def stack(self) -> list[Screen]:
        """The screens on top of each other on the desk in front."""
        return self.desks[self.desk]

    @stack.setter
    def stack(self, screens: list[Screen]) -> None:
        self.desks, self.desk, self.last_desk = [screens], 0, 0

    @property
    def screen(self) -> Screen | None:
        return self.stack[-1] if self.stack else None

    def push(self, screen: Screen) -> None:
        self.stack.append(screen)

    def pop(self, *, force: bool = False, resume: bool = True) -> bool:
        """Close the top screen. ``False`` if the user wants to stay."""
        if not self.stack or not (force or self.screen.can_close()):
            return False
        if isinstance(self.stack.pop(), ChatterScreen):
            self.work_at = None  # messages read or activities done
        if resume and self.stack:
            self.screen.resume()
        return True

    def replace(self, screen: Screen) -> None:
        self.stack[-1] = screen

    def home(self) -> bool:
        """Close everything above the main menu. ``False`` if the user wants to stay."""
        while len(self.stack) > 1:
            if not self.pop(resume=False):
                return False
        return True

    def logout(self) -> None:
        """Log out and go back to the login screen."""
        if self.confirm(tr("Afmelden?"), default=1) and self.close_desks() and self.home():
            self.session.logout()
            self.session = None
            self.stack = []

    def quit(self) -> None:
        if self.close_desks() and self.home():
            if self.session:
                self.session.logout()
            self.running = False

    def switch_desk(self) -> None:
        """Go to the other desk; the first time a new one with the main menu. With more than two there is a choice."""
        if len(self.desks) == 1:
            self.new_desk()
            return
        number = 1 - self.desk
        if len(self.desks) > 2:
            names = [(index, clean(desk[-1].title)) for index, desk in enumerate(self.desks) if index != self.desk]
            number = self.choose(tr("Naar welk scherm?"), names, self.last_desk)
        if number is not None:
            self.show_desk(number)

    def show_desk(self, number: int) -> bool:
        """``False`` if something has to be finished first on the desk in front."""
        target = self.desks[number]
        # a window that opened later has to close first, because the program waits for them in that order
        if any(desk is target for _, desk in self.waiting) and self.waiting[-1][1] is not target:
            screen, desk = self.waiting[-1]
            place = next(index for index, other in enumerate(self.desks) if other is desk) + 1
            self.say(tr("Sluit eerst '{title}' op scherm {number}.", title=clean(screen.title), number=place), "warn")
            return False
        self.desk, self.last_desk = number, self.desk
        return True

    def new_desk(self) -> None:
        from .menu import MenuScreen
        if len(self.desks) >= DESKS:
            self.say(tr("Er zijn al {number} schermen open.", number=DESKS), "warn")
            return
        self.desks.append([MenuScreen(self)])
        self.show_desk(len(self.desks) - 1)
        self.say(tr("Een nieuw scherm. ^Z gaat terug naar het andere, Esc sluit dit."), "good")

    def close_desk(self) -> None:
        """Close the desk in front, which only shows the main menu, and go back to the one before."""
        gone, target = self.desk, self.desks[self.last_desk if self.last_desk != self.desk else self.desk - 1]
        if self.show_desk(next(index for index, desk in enumerate(self.desks) if desk is target)):
            del self.desks[gone]
            self.desk = self.last_desk = next(index for index, desk in enumerate(self.desks) if desk is target)
            self.last_desk = 0 if self.desk else len(self.desks) - 1

    def close_desks(self) -> bool:
        """Close the other desks. ``False`` if the user wants to stay on one of them."""
        here = self.stack
        for desk in [desk for desk in self.desks if desk is not here]:
            if not self.show_desk(next(index for index, other in enumerate(self.desks) if other is desk)) or not self.home():
                return False
        self.stack = here
        return True

    def loop(self, until: Screen | None = None) -> None:
        """Process keys until the program stops or ``until`` is closed."""
        while self.running and self.stack and (until is None or any(until in desk for desk in self.desks)):
            self.draw()
            key = self.key(self.screen.wait)
            if key:
                self.status = ""
                vars(self.screen).pop("wait", None)
                self.guard(lambda: self.dispatch(key))
            elif self.session and self.session.uid:
                screen = self.screen
                if self.quietly(screen.idle):
                    vars(screen).pop("wait", None)
                else:
                    screen.wait = 30000  # the server does not answer; do not keep the user waiting
                self.check_work(WORK_AGE)

    def key(self, timeout: int) -> str:
        """Wait for a key, and lock the program if that takes too long."""
        limit = self.config.lock_minutes * 60
        while limit and not self.locked and self.session and self.session.uid:
            left = self.typed_at + limit - clock()
            if left > 0:
                wait = int(left * 1000) + 1
                short = timeout < 0 or wait < timeout
                key = self.term.key(wait if short else timeout)
                if clock() < self.typed_at + limit:
                    if key and key != "RESIZE":
                        self.typed_at = clock()
                    if key or not short:
                        return key
                    continue
            self.lock()  # a key that came too late, after the computer was asleep, does nothing
            return "^L"
        return self.term.key(timeout)

    def lock(self) -> None:
        """End the session and hide everything until the user logs in again. What was typed is kept."""
        session = self.session
        dialogs, self.dialogs, self.locked = self.dialogs, [], True
        try:
            self.draw()
            self.quietly(session.logout)
            problem = ""
            while self.running and not session.uid:
                password = self.dialog(Prompt(tr("Vergrendeld"), problem + tr("Meld opnieuw aan als {user}. Ingevulde gegevens blijven staan.",
                                                                    user=session.info.get("username") or "") + "\n" +
                                              (tr("API-sleutel") if isinstance(session, ApiSession) else tr("Wachtwoord")) + ":", secret=True))
                problem = ""
                if password is None:
                    if self.confirm(tr("Programma stoppen? Wat nog niet is opgeslagen, gaat verloren.")):
                        self.running = False
                elif password:
                    try:
                        self._authenticate(password)
                    except OdooError as exc:
                        problem = str(exc) + "\n\n"
        finally:
            self.dialogs, self.locked = dialogs, False
            self.typed_at = clock()

    def quietly(self, ask: Callable[[], Any]) -> bool:
        """Ask the server something the user did not ask for: no messages and no long wait."""
        session = self.session
        before, session.on_call, session.timeout = (session.on_call, session.timeout), None, 5
        try:
            ask()
            return True
        except (OdooError, LookupError, TypeError, ValueError, AttributeError):  # also an answer in an unknown shape
            return False
        finally:
            session.on_call, session.timeout = before

    def check_work(self, age: float = 0) -> None:
        """Count activities and messages again if the last time is ``age`` seconds ago."""
        now = time.monotonic()
        if self.work_at is not None and now - self.work_at < age:
            return
        found: list[dict] = []
        self.quietly(lambda: found.append(work.fetch(self.session)))
        self.work_at = now
        if found:
            text = work.news(self.work, found[0]) if self.work else ""
            self.work = found[0]
            if text:
                self.say(text, "good")
                self.term.bell()

    def show_work(self) -> None:
        self.check_work()
        work.choose(self)

    def open(self, screen: Screen) -> Any:
        """Show a screen and wait for its result."""
        dialogs, self.dialogs = self.dialogs, []
        self.push(screen)
        self.waiting.append((screen, self.stack))
        try:
            self.loop(until=screen)
        finally:
            self.waiting.pop()
        self.dialogs = dialogs
        return screen.result

    def dispatch(self, key: str) -> None:
        screen = self.screen
        if key == "RESIZE" or key == "^L":
            self.term.window.clear()
        elif key == "^Q" or key == "^C":
            if self.session and self.session.uid:
                self.logout()
            else:
                self.running = False
        elif key == "F1":
            self.message((clean(screen.title).upper() + "\n" + screen.help + "\n\n" if screen.help else "") + tr(HELP), tr("Hulp"))
        elif key == "^G" and self.menus:
            self.goto()
        elif key == "^X" and self.session and self.session.uid:
            scan(self)
        elif key == "^K" and self.session and self.session.uid:
            clipboard.ask(self)
        elif key == "^Z" and self.session and self.session.uid:
            self.switch_desk()
        elif key == "^D" and self.session and self.session.uid:
            self.show_work()
        elif key == "^Y" and self.session and self.session.uid:
            self.open_recent()
        elif key == "F3" and len(self.stack) > 1:
            self.pull_down()
        elif key in ("F12", "ESC") and len(self.stack) > 1 and not getattr(screen, "editing", None):
            self.pop()
        else:
            screen.handle(key)

    def guard(self, task: Callable[[], Any]) -> Any:
        """Carry out a task and show errors from Odoo as a message instead of stopping."""
        try:
            return task()
        except SessionExpired:
            self.guard(self._login_again)
        except ServerError as exc:
            self._show_error(exc)
        except (OdooError, InputError) as exc:
            self.say(str(exc), "error") if width(str(exc)) < 75 else self.message(str(exc), tr("Fout"))
        except Exception as exc:  # a program error must not cost the user any input
            self._crash(exc)
        return None

    def _crash(self, exc: Exception) -> None:
        text = f"{type(exc).__name__}: {exc}"
        path = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "odooterm" / "errors.log"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # only for the user: a message can hold data from Odoo
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as log:
                os.fchmod(log.fileno(), 0o600)  # also if an earlier version made the file
                log.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {''.join(traceback.format_exception(exc))}\n")
            text += "\n\n" + tr("Details staan in {path}", path=path)
        except OSError:
            pass
        self.errors += 1
        if self.errors > 25:  # avoid an endless series of messages
            raise exc
        self.message(tr("Er ging iets mis in dit programma. Uw invoer is niet verloren.") + "\n\n" + text, tr("Programmafout"))

    def _show_error(self, exc: ServerError) -> None:
        redirect = exc.redirect
        if redirect:
            action, label, extra = redirect
            if self.message(str(exc), tr("Let op"), [tr("Terug"), label]) == 1:
                self.guard(lambda: self.actions.run(action, extra))
            return
        kind = exc.name.rsplit(".", 1)[-1]
        known = kind in ("UserError", "ValidationError", "AccessError", "MissingError", "RedirectWarning", "LockError")
        text = str(exc) if known else f"{kind or tr('Serverfout')}: {exc}"
        company = exc.context.get("suggested_company") if isinstance(exc.context, dict) else None
        if company and company.get("id") in self.session.companies and company["id"] not in self.session.company_ids:
            name = clean(company.get("display_name"))
            if self.message(text, tr("Odoo meldt"), [tr("Terug"), tr("{name} erbij tonen", name=name)]) == 1:
                self.session.set_companies([*self.session.company_ids, company["id"]])
                self.say(tr("{name} staat erbij. Herhaal de laatste opdracht.", name=name), "good")
        elif known or not exc.debug:
            self.message(text, tr("Odoo meldt"))
        elif self.message(text, tr("Serverfout"), ["OK", tr("Details")]) == 1:
            from .dialogs import TextEditor
            self.dialog(TextEditor(tr("Details van de fout"), exc.debug, readonly=True))

    def _login_again(self) -> None:
        user = self.session.info.get("username") or ""
        password = self.dialog(Prompt(tr("Sessie verlopen"), tr("Meld opnieuw aan als {user}. Ingevulde gegevens "
                                                            "blijven staan.\nWachtwoord:", user=user), secret=True))
        if password is None:
            return
        try:
            if self._authenticate(password):
                self.say(tr("Weer aangemeld. Herhaal de laatste opdracht."), "good")
        except AuthFailed:
            self.say(tr("Aanmelden mislukt; probeer het opnieuw."), "error")

    def _authenticate(self, password: str) -> bool:
        """Start a new session for the same user. ``False`` if the user gave no verification code."""
        session, companies = self.session, self.session.company_ids
        try:
            session.login(session.info.get("username") or "", password)
        except TotpRequired:
            code = self.ask(tr("Tweestapsverificatie"), tr("Code uit uw verificatie-app:"))
            if not code:
                return False
            session.submit_totp(code)
        session.set_companies(companies)
        if self.debug:
            self.quietly(lambda: session.set_debug(True))
        return True

    def draw(self) -> None:
        if self.screen is not None and not self.locked:
            rows, columns = self.term.size
            screen, height = self.screen, rows - len(self._key_lines(self.screen, columns)) - 3
            self.guard(lambda: screen.prepare(max(1, height)))
        self._drawing = True
        try:
            self.term.begin()
            if not self.locked:
                self._draw_screen()
            for dialog in self.dialogs:
                self.term.cursor, self.term.panel = None, True
                dialog.draw(self.term)
            self.term.end()
        finally:
            self._drawing = False

    def _draw_screen(self) -> None:
        term, screen = self.term, self.screen
        rows, columns = term.size
        if screen is None:
            return
        if rows < 12 or columns < 40:
            term.put(0, 0, tr("Venster te klein"), "error")
            return
        now = dt.datetime.now(self.locale.tz if self.session and self.session.uid else None)
        stamp = now.strftime(f"{self.locale.date_format} %H:%M")
        session = self.session
        left = "ODOO TERMINAL"
        if session and session.uid:
            more = f" +{len(session.company_ids) - 1}" if len(session.company_ids) > 1 else ""
            left = clip(session.company_name or session.db, columns // 3 - len(more)) + more
        right = f"{session.info.get('username', '')}@{session.db}" if session and session.uid else ""
        right = clip(right, columns // 3)
        if getattr(screen, "every", 0):
            right = tr("Ververst {time}", time=screen.fetched_at) + "  " + right
        term.fill(0, 0, columns, "bar")
        term.put(0, 1, left, "bar")
        term.put(0, columns - width(stamp) - 1, stamp, "bar")
        number = work.unread(self.work) if session and session.uid else 0
        if number:
            text = f" {tr('{number} nieuw', number=number)} "
            term.put(0, columns - width(stamp) - 2 - width(text), text, "cursor")
            stamp += text + " "
        term.put(1, columns - width(right) - 1, right, "dim")
        if len(self.desks) > 1:
            text = f" {self.desk + 1}/{len(self.desks)} "
            term.put(1, columns - width(right) - 2 - width(text), text, "input")
            right += text + " "
        title = clip(clean(screen.title), columns - 2 * max(width(left), width(stamp)) - 6)
        term.put(0, (columns - width(title)) // 2, title, "barkey")
        if screen.search_bar is None:
            term.put(1, 1, clip(clean(screen.subtitle), columns - width(right) - 4), "info")
        else:
            x = term.put(1, 1, tr("Zoek") + ": ", "text")
            room = columns - width(right) - 3 - x
            active = " ".join(f"[{clean(label)}]" for label in screen.search_bar)
            term.put(1, x, pad(active or tr("typ / om te zoeken"), room), "field" if active else "searchhint")
        lines = self._key_lines(screen, columns)
        bottom = rows - len(lines)
        for index, line in enumerate(lines):
            # these keys do not work while a dialog is open
            term.fill(bottom + index, 0, columns, "barlow" if self.dialogs else "bar")
            x = 1
            for key, label in line:
                x = term.put(bottom + index, x, key, "barlow" if self.dialogs else "barkey")
                x = term.put(bottom + index, x, f"={label}", "barlow" if self.dialogs else "bar") + 2
        if self.status:
            term.fill(bottom - 1, 0, columns, self.status_style if self.status_style == "error" else "text")
            term.put(bottom - 1, 0, " " + self.status, self.status_style)
        screen.draw(term, 2, bottom - 3)

    @staticmethod
    def _key_lines(screen: Screen, columns: int) -> list[list[tuple[str, str]]]:
        """Spread the keys over at most two lines; the last two are never dropped."""
        keys = [("F1", tr("Hulp")), *screen.keys()]
        while True:
            lines: list[list] = [[]]
            used = 0
            for key, label in keys:
                size = width(key) + width(label) + 3
                if used + size > columns and lines[-1]:
                    lines.append([])
                    used = 0
                lines[-1].append((key, label))
                used += size
            if len(lines) <= 2 or len(keys) < 4:
                return lines[:2]
            del keys[-3]

    def busy(self, text: str = "") -> None:
        """Show that the system is working (like the X at the bottom left of old terminals)."""
        if self.term is None or self._drawing:
            return
        rows, columns = self.term.size
        text = text or tr("Bezig")
        label = f" X {text} "
        self.term.put(rows - 1, columns - width(label) - 1, label, "cursor")
        self.term.window.refresh()

    def say(self, text: str, style: str = "bright") -> None:
        self.status, self.status_style = clean(text), style

    def dialog(self, dialog: Dialog) -> Any:
        self.dialogs.append(dialog)
        try:
            while self.running:
                if dialog.done:
                    if dialog.result is not None or not dialog.unsaved() or self.confirm(tr("Getypte tekst weggooien?")):
                        break
                    dialog.done = False
                self.draw()
                key = self.key(dialog.poll)
                if key == "RESIZE" or key == "^L":
                    self.term.window.clear()
                elif key:
                    self.guard(lambda: dialog.handle(key))
                else:
                    self.guard(dialog.idle)
        finally:
            if dialog in self.dialogs:
                self.dialogs.remove(dialog)
        return dialog.result

    def message(self, text: str, title: str = "", buttons: list[str] | None = None) -> int | None:
        return self.dialog(Message(clean_lines(text), title, buttons))

    def confirm(self, text: str, yes: str = "", no: str = "", default: int = 0) -> bool:
        return self.dialog(Message(clean_lines(text), tr("Bevestigen"), [no or tr("Nee"), yes or tr("Ja")], default)) == 1

    def choose(self, title: str, items: list[tuple[Any, str]], current: Any = None) -> Any:
        return self.dialog(Choice(title, items, current=current)) if items else None

    def ask(self, title: str, label: str, text: str = "", check: Callable | None = None, *, secret: bool = False) -> Any:
        return self.dialog(Prompt(title, label, text, secret=secret, check=check))

    def menu_items(self) -> list[tuple[dict, str]]:
        """All menus with an action, with their full path."""
        found = []

        def visit(ids: list, path: list[str]) -> None:
            for menu_id in ids:
                menu = self.menus.get(str(menu_id))
                if not menu:
                    continue
                here = path + [menu["name"]]
                if menu.get("actionID") and not (menu["children"] and len(here) == 1):
                    found.append((menu, " > ".join(here)))
                visit(menu["children"], here)
        visit((self.menus.get("root") or {}).get("children") or [], [])
        return found

    def goto(self, text: str = "") -> None:
        """Search for a menu or a record and open it."""
        found = self.dialog(Finder(self, text))
        if found is None:
            return
        kind, target, *more = found
        if kind == "menu":
            self.open_menu(self.menus[str(target)])
            return
        name = self.session.call("ir.model", "display_name_for", [target])[0]["display_name"]
        action = {"type": "ir.actions.act_window", "res_model": target, "name": name}
        if kind == "record":
            self.actions.run({**action, "views": [(False, "form")], "res_id": more[0]})
        else:
            self.actions.run({**action, "views": [(False, "list"), (False, "form")], "domain": search_domain(target, more[0])})

    def visited(self, model: str, record_id: int, title: str, action: dict) -> None:
        """Remember a record for the list of records opened last."""
        if not self.recent or self.recent[0][:3] != (model, record_id, title):
            self.recent = [(model, record_id, title, action),
                           *(row for row in self.recent if row[:2] != (model, record_id))][:20]

    def open_recent(self) -> None:
        from .form import FormScreen
        here = (getattr(self.screen, "model", None), getattr(getattr(self.screen, "record", None), "id", None))
        rows = [row for row in self.recent if row[:2] != here]
        if not rows:
            self.say(tr("U hebt nog geen andere records geopend."))
            return
        choice = self.choose(tr("Laatst geopend"), [(row[:2], row[2]) for row in rows])
        if choice:
            action = next(row[3] for row in rows if row[:2] == choice)
            try:
                self.push(FormScreen(self, *choice, action=action))
            except ServerError:  # deleted, or not accessible any more
                self.recent = [row for row in self.recent if row[:2] != choice]
                raise

    def pull_down(self) -> None:
        """Unfold the menu over the current screen, which stays until something is chosen."""
        from .menu import MenuDialog
        pull = self.stack[0].pull
        if len(pull.path) == 1:
            pull.path.append(0)
        choice = self.dialog(MenuDialog(pull))
        if choice == "home":
            if self.home():
                pull.fold()
        elif choice == "goto":
            self.goto()
        elif choice:
            self.open_menu(choice)

    def open_menu(self, menu: dict) -> None:
        if menu.get("system"):
            self.run_system(menu["system"])
        elif self.home():
            self.actions.run(menu["actionID"])

    def system_options(self) -> list[tuple[str, str]]:
        session = self.session
        options = [("theme", tr("Schermkleur ({theme})", theme=self.term.theme)), ("prefs", tr("Mijn voorkeuren in Odoo"))]
        if len(session.companies) > 1:
            options.insert(0, ("company", tr("Bedrijf wisselen ({company_name})", company_name=session.company_name)))
        if session.info.get("is_system"):
            options.append(("debug", tr("Technische menu's verbergen") if self.debug else tr("Technische menu's tonen")))
        if len(self.desks) < DESKS:
            options.append(("desk", tr("Nog een scherm openen")))
        options += [("about", tr("Over dit systeem")), ("logout", tr("Afmelden")), ("quit", tr("Afmelden en stoppen"))]
        return options

    def system_menu(self) -> None:
        self.run_system(self.choose(tr("Systeem"), self.system_options()))

    def run_system(self, choice: str | None) -> None:
        session = self.session
        if choice == "company":
            self.choose_companies()
        elif choice == "theme":
            self.choose_theme()
        elif choice == "desk":
            self.new_desk()
        elif choice == "prefs":
            action = session.call("res.users", "action_get")
            self.actions.run(action, res_id=session.uid)
        elif choice == "debug":
            self.debug = not self.debug
            session.set_debug(self.debug)
            session.forget_views()
            self.reload_menus()
        elif choice == "about":
            from .. import __author__, __version__
            rows = [("Odoo", session.info.get("server_version")), (tr("Server"), session.url), (tr("Database"), session.db),
                    (tr("Gebruiker"), f"{session.info.get('name')} ({session.info.get('username')})")]
            self.message(f"Odoo Terminal {__version__}\n" + tr("Auteur: {name}", name=__author__) + "  (MIT)\n\n" +
                         "\n".join(f"{label}: {value}" for label, value in rows), tr("Over"))
        elif choice == "logout":
            self.logout()
        elif choice == "quit":
            self.quit()

    def choose_companies(self) -> None:
        companies = sorted(self.session.companies.values(), key=lambda c: (c.get("sequence", 0), c["name"]))
        current = (self.session.company_ids or [None])[0]
        main = self.choose(tr("Werken in bedrijf"), [(c["id"], c["name"]) for c in companies], current)
        if main is None or not self.close_desks():
            return
        others = [(c["id"], c["name"]) for c in companies if c["id"] != main]
        # like the browser: another company starts with only its own branches
        marked = set(self.session.companies[main].get("child_ids") or [])
        if main == current:
            marked |= set(self.session.company_ids) - {main}
        extra = self.dialog(Choice(tr("Ook gegevens tonen van"), others, multi=True, marked=marked))
        self.session.set_companies([main, *(extra or [])])
        self.reload_menus()
        self.say(tr("U werkt nu in {company_name}.", company_name=self.session.company_name.rstrip(".")), "good")

    def choose_theme(self) -> None:
        names = {"green": tr("Groen fosfor"), "amber": tr("Amber"), "white": tr("Wit"), "ibm": tr("IBM 5250 (meerkleurig)"),
                 "mc": "Midnight Commander",
                 "mono": tr("Kleuren van het terminalvenster")}
        choice = self.choose(tr("Schermkleur"), [(k, names[k]) for k in [*THEMES, "mono"]], self.term.theme)
        if choice:
            self.term.set_theme(choice)
            self.config.theme = choice
            try:
                self.config.save()
            except OSError as exc:
                self.say(tr("Voorkeur niet bewaard: {exc}", exc=exc), "warn")


def clean_lines(text: str) -> str:
    return "\n".join(clean(line) for line in str(text).split("\n"))
