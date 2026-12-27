"""Input per field type. Shared by single fields and cells in lines."""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import urllib.parse
from typing import Any

from ..arch import FieldInfo
from ..i18n import tr
from ..record import Lines, Record
from ..richtext import Document
from ..rpc import OdooError
from ..values import NUMERIC, X2MANY, InputError, clean, display, edit_text, label_of, parse, text_to_html
from .dialogs import Calendar, Choice, QrCode, TextEditor, existing_file
from .list import lookup, select_records

LINE_TYPES = {"char", "integer", "float", "monetary", "date", "datetime", "many2one", "selection"}


def is_tags(info: FieldInfo) -> bool:
    return info.type in X2MANY and info.sub is None


class TagDialog(Choice):
    """Multiple choice with the option to add something new."""

    def __init__(self, title: str, items: list, marked: set, create: bool) -> None:
        super().__init__(title, items, multi=True, marked=marked)
        self.create = create
        if create:
            self.hint = tr("Spatie=Markeren  F6=Nieuw  Enter=OK  Esc=Terug")

    def handle(self, key: str) -> None:
        if key == "F6" and self.create:
            self.finish(("create", self.filter))
        else:
            super().handle(key)


class FieldEditor:
    """Mixin that changes one field of one record; ``app`` and ``session`` come from the class that uses it."""

    def label_of_field(self, record: Record, info: FieldInfo) -> str:
        return record.label(info.name)

    def text_value(self, record: Record, info: FieldInfo, node: Any = None) -> str:
        """The value as it appears on the screen."""
        value = record.data.get(info.name, False)
        node = node or info.node
        if info.name == "analytic_distribution" and isinstance(value, dict):
            return self._analytic_text(value)
        widget = (node.get("widget") if node is not None else "") or info.widget
        if info.name == "qrcode":
            return tr("<Enter=Tonen>")
        if widget in ("password",) or (node is not None and node.flag("password")):
            return "********" if value else ""
        options = info.options.get("currency_field") or info.meta.get("currency_field") or "currency_id"
        currency = record.data.get(options)
        if isinstance(currency, dict):
            currency = currency.get("id")
        if isinstance(value, Lines):
            value.ensure()
            value = list(value)
        return display(value, info.meta, self.app.locale, widget=widget,
                       currency=currency if isinstance(currency, int) else None, node=node)

    def initial_text(self, record: Record, info: FieldInfo) -> str:
        return edit_text(record.data.get(info.name, False), info.meta, self.app.locale, info.widget, info.node)

    def accept_text(self, record: Record, info: FieldInfo, text: str) -> bool:
        """Process typed text. ``False`` if the user has not made a choice yet."""
        if text == self.initial_text(record, info):
            return True
        if info.type == "many2one":
            return self._accept_many2one(record, info, text.strip())
        if info.type == "selection":
            return self._accept_selection(record, info, text.strip())
        if info.type == "html":
            value: Any = text_to_html(text) or False
        else:
            value = parse(text, info.meta, self.app.locale, info.widget)
        size = info.meta.get("size")
        if size and isinstance(value, str) and len(value) > size:
            raise InputError(tr("Maximaal {size} tekens toegestaan", size=size))
        record.set(info.name, value)
        return True

    def _accept_many2one(self, record: Record, info: FieldInfo, text: str) -> bool:
        if not text:
            record.set(info.name, False)
            return True
        domain, context = record.field_domain(info.name), record.field_context(info.name)
        rows = self.session.call(info.meta["relation"], "name_search", text, domain, "ilike", 80, context=context)
        rows = [(row[0], (row[1] or "").split("\n")[0]) for row in rows]
        exact = [row for row in rows if clean(row[1]).lower() == text.lower()]
        if len(rows) == 1 or len(exact) == 1:
            row = (exact or rows)[0]
            record.set(info.name, {"id": row[0], "display_name": row[1]})
            return True
        return self.choose_many2one(record, info, text, rows)

    def _accept_selection(self, record: Record, info: FieldInfo, text: str) -> bool:
        options = [(key, clean(label)) for key, label in info.meta.get("selection") or []]
        if not text:
            record.set(info.name, False)
            return True
        match = [o for o in options if o[1].lower() == text.lower()] or \
                [o for o in options if o[1].lower().startswith(text.lower())]
        if len(match) == 1:
            record.set(info.name, match[0][0])
            return True
        return self.choose_selection(record, info)

    def may_create(self, info: FieldInfo) -> bool:
        blocked = info.options.get("no_create") or info.options.get("no_create_edit")
        return not blocked and (info.node is None or info.node.flag("can_create", True))

    def choose_many2one(self, record: Record, info: FieldInfo, text: str = "", rows: list | None = None) -> bool:
        answer = lookup(self.app, info.meta["relation"], record.field_domain(info.name), record.field_context(info.name),
                        self.label_of_field(record, info), text=text, rows=rows, create=self.may_create(info))
        if answer is None:
            return False
        record.set(info.name, answer)
        return True

    def choose_selection(self, record: Record, info: FieldInfo) -> bool:
        options = [(("value", key), clean(label)) for key, label in info.meta.get("selection") or [] if label]
        if not record.required(info.name):
            options.append((("clear",), tr("(leeg)")))
        answer = self.app.choose(self.label_of_field(record, info), options, ("value", record.data.get(info.name)))
        if answer is None:
            return False
        record.set(info.name, answer[1] if answer[0] == "value" else False)
        return True

    def choose_tags(self, record: Record, info: FieldInfo) -> None:
        lines: Lines = record.data[info.name]
        lines.ensure()
        model, title = info.meta["relation"], self.label_of_field(record, info)
        domain, context = record.field_domain(info.name), record.field_context(info.name)
        current = {line.id: clean(line.data.get("display_name") or f"#{line.id}") for line in lines.records if line.id}
        found = self.session.call(model, "name_search", "", domain, "ilike", 301, context=context)
        if len(found) > 300:  # too many to show: search first
            choice = self.app.choose(title, [("add", tr("Toevoegen...")), *(
                (("drop", key), tr("Verwijderen: {name}", name=name)) for key, name in current.items())])
            if choice == "add":
                rows = select_records(self.app, model, domain, context, title, multi=True)
                if rows:
                    lines.link(rows)
            elif choice:
                lines.replace([{"id": k, "display_name": v} for k, v in current.items() if k != choice[1]])
            return
        names = {**{row[0]: clean(row[1]) for row in found}, **current}
        items = sorted(names.items(), key=lambda item: item[1].lower())
        answer = self.app.dialog(TagDialog(title, items, set(current), self.may_create(info)))
        if answer is None:
            return
        if isinstance(answer, tuple):
            name = answer[1] or self.app.ask(title, tr("Naam:"))
            if name and name.strip():
                new = self.session.call(model, "name_create", name.strip(), context=context)
                lines.link([{"id": new[0], "display_name": new[1]}])
            return
        if set(answer) != set(current):
            lines.replace([{"id": key, "display_name": names[key]} for key in answer])

    def start_edit(self, record: Record, info: FieldInfo, first: str = "") -> None:
        """Let the user type in the field, starting with ``first``."""
        raise NotImplementedError

    def change_cell(self, record: Record, info: FieldInfo, key: str) -> None:
        """A key on a cell of a table: start typing, empty it, or show the choices."""
        value = record.data.get(info.name)
        plain = info.type in LINE_TYPES or (info.type == "text" and "\n" not in str(value or ""))
        if key == "F4" and info.type in ("date", "datetime"):
            self.pick_date(record, info)
        elif key == "BACK":
            if info.type in NUMERIC:
                record.set(info.name, 0)
            elif info.type != "boolean" and not isinstance(value, Lines):
                record.set(info.name, False)
        elif key == " " and info.type == "boolean":
            record.set(info.name, not value)
        elif len(key) == 1 and plain:
            self.start_edit(record, info, key)
        elif key == "ENTER" and plain and info.type not in ("many2one", "selection"):
            self.start_edit(record, info)
        elif key == "ENTER" and info.type == "many2one" and value:
            self.start_edit(record, info)
        else:
            self.edit_special(record, info, readonly=False)

    def edit_special(self, record: Record, info: FieldInfo, *, readonly: bool) -> bool:
        """Open the matching dialog (Enter/F4). ``False`` if the field is simply edited by typing."""
        kind, title = info.type, self.label_of_field(record, info)
        value = record.data.get(info.name, False)
        if info.name == "qrcode":
            self.show_qr(record)
        elif kind in ("text", "html"):
            new = self.app.dialog(TextEditor(title, Document(value) if kind == "html" else (value or ""), readonly=readonly))
            if new is not None and new != (value or "") and not readonly:
                record.set(info.name, new or False)
        elif kind == "binary":
            self._binary(record, info, readonly)
        elif readonly:
            if kind == "many2one" and value:
                self.open_related(record, info)
            elif len(self.text_value(record, info)) > 20:
                self.app.message(self.text_value(record, info), title)
            else:
                self.app.say(tr("Dit veld is alleen-lezen."), "warn")
        elif kind == "boolean":
            record.set(info.name, not value)
        elif kind == "selection":
            self.choose_selection(record, info)
        elif kind == "many2one":
            self.choose_many2one(record, info)
        elif is_tags(info):
            self.choose_tags(record, info)
        elif kind == "reference":
            self._reference(record, info)
        elif kind == "properties":
            self._properties(record, info)
        elif info.name == "analytic_distribution":
            self._analytic(record, info)
        else:
            return False
        return True

    def pick_date(self, record: Record, info: FieldInfo) -> None:
        locale, value = self.app.locale, record.data.get(info.name)
        clock = "00:00:00"
        if value and info.type == "datetime":
            local = locale.to_local(value)
            value, clock = local.strftime("%Y-%m-%d"), local.strftime("%H:%M:%S")
        day = self.app.dialog(Calendar(value or None, locale.today()))
        if not day:
            return
        if info.type == "datetime":
            if not value:
                clock = dt.datetime.now(locale.tz).strftime("%H:%M:00")
            record.set(info.name, locale.to_server(dt.datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M:%S")))
        else:
            record.set(info.name, day)

    def open_related(self, record: Record, info: FieldInfo) -> None:
        from .form import edit_record
        value = record.data.get(info.name)
        if info.type == "reference" and isinstance(value, dict) and isinstance(value.get("id"), dict):
            edit_record(self.app, value["id"]["model"], value["id"]["id"], {}, label_of(value))
            return
        if info.type != "many2one" or not isinstance(value, dict):
            self.app.say(tr("Hier is niets om te openen."), "warn")
            return
        changed = edit_record(self.app, info.meta["relation"], value["id"], record.field_context(info.name),
                              self.label_of_field(record, info))
        if changed and changed["display_name"] != value.get("display_name"):
            record.data[info.name] = changed

    def _reference(self, record: Record, info: FieldInfo) -> None:
        model = self.app.choose(self.label_of_field(record, info), [
            (key, clean(label)) for key, label in info.meta.get("selection") or []])
        if not model:
            return
        row = lookup(self.app, model, [], {}, self.label_of_field(record, info), create=False)
        if row is not None:
            record.set(info.name, {"id": {"id": row["id"], "model": model}, "display_name": row["display_name"]}
                       if row else False)

    def show_qr(self, record: Record) -> None:
        """The code with which an authenticator app takes over the key."""
        address = self.session.call(record.model, "read", [record.id], ["url"])[0]["url"] or ""
        self.app.dialog(QrCode(address, clean(record.data.get("secret") or "")))

    def _binary(self, record: Record, info: FieldInfo, readonly: bool) -> None:
        value = record.data.get(info.name)
        name_field = info.node.get("filename") if info.node is not None else None
        name = clean(record.data.get(name_field) or "") if name_field else ""
        options = [("get", tr("Bekijken of bewaren"))] if value else []
        if not readonly:
            options.append(("put", tr("Bestand kiezen")))
            if value:
                options.append(("clear", tr("Bestand verwijderen")))
        choice = self.app.choose(self.label_of_field(record, info), options) if options else None
        if choice == "get":
            if record.id and info.name not in record.changed:
                query = urllib.parse.urlencode({"model": record.model, "id": record.id, "field": info.name,
                                                "download": "true", **({"filename_field": name_field} if name_field else {})})
                content, found = self.session.download(f"/web/content?{query}")
                name = name or found
            else:
                try:
                    content = base64.b64decode(value, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise OdooError(tr("Sla het record eerst op om het bestand te openen.")) from exc
            self.app.actions.show_file(content, name or info.name)
        elif choice == "put":
            path = self.app.ask(tr("Bestand kiezen"), tr("Pad naar het bestand:"), check=existing_file)
            if path:
                limit = self.session.info.get("max_file_upload_size") or 128 * 1024 * 1024
                if path.stat().st_size > limit:
                    raise OdooError(tr("Het bestand is groter dan {limit} MB.", limit=limit // 1024 ** 2))
                values: dict[str, Any] = {info.name: base64.b64encode(path.read_bytes()).decode()}
                if name_field in record.fields:
                    values[name_field] = path.name
                record.set_many(values)
        elif choice == "clear":
            record.set(info.name, False)

    # analytic distribution: {"12": 60.0, "14": 40.0}

    def _analytic_text(self, value: dict) -> str:
        cache = self.app.__dict__.setdefault("analytic_names", {})
        ids = {int(part) for key in value for part in str(key).split(",") if part.isdigit()}
        unknown = [i for i in ids if i not in cache]
        if unknown:
            for row in self.session.call("account.analytic.account", "search_read", [["id", "in", unknown]], ["display_name"]):
                cache[row["id"]] = clean(row["display_name"])
        parts = []
        for key, share in value.items():
            name = "+".join(cache.get(int(p), f"#{p}") for p in str(key).split(",") if p.isdigit())
            parts.append(name if share == 100 else f"{name} {self.app.locale.number(share, 0)}%")
        return ", ".join(parts)

    def _analytic(self, record: Record, info: FieldInfo) -> None:
        value = dict(record.data.get(info.name) or {})
        choice = self.app.choose(self.label_of_field(record, info), [
            ("add", tr("Analytische rekening toevoegen")),
            *(((key,), tr("Verwijderen: {key}", key=self._analytic_text({key: share}))) for key, share in value.items())])
        if choice == "add":
            row = lookup(self.app, "account.analytic.account", [], {}, tr("Analytische rekening"), create=False)
            if not row:
                return
            left = max(0.0, 100.0 - sum(value.values())) or 100.0
            share = self.app.ask(tr("Verdeling"), tr("Percentage:"), self.app.locale.number(left, 0),
                                 check=self.app.locale.parse_number)
            if share:
                value[str(row["id"])] = share
        elif choice:
            value.pop(choice[0], None)
        else:
            return
        record.set(info.name, value or False)

    def _properties(self, record: Record, info: FieldInfo) -> None:
        """Extra properties that are set up per project, team etc."""
        items = [dict(p) for p in record.data.get(info.name) or [] if p.get("type") != "separator"]
        full = [dict(p) for p in record.data.get(info.name) or []]
        if not items:
            self.app.say(tr("Er zijn geen kenmerken ingesteld; dat kan in de browser."), "warn")
            return
        name = self.app.choose(self.label_of_field(record, info), [
            (p["name"], f"{clean(p.get('string') or p['name'])}: {_property_text(p, self.app.locale)}") for p in items])
        if not name:
            return
        target = next(p for p in full if p["name"] == name)
        kind, title = target["type"], clean(target.get("string") or name)
        meta = {"type": kind, "string": title}
        if kind == "boolean":
            target["value"] = not target.get("value")
        elif kind in ("selection", "tags"):
            source = target.get(kind) or []
            options = [(o[0], clean(o[1])) for o in source]
            if kind == "tags":
                answer = self.app.dialog(Choice(title, options, multi=True, marked=set(target.get("value") or [])))
            else:
                answer = self.app.choose(title, options, target.get("value"))
            if answer is None:
                return
            target["value"] = answer
        elif kind == "many2one":
            row = lookup(self.app, target["comodel"], [], {}, title, create=False)
            if row is None:
                return
            target["value"] = [row["id"], row["display_name"]] if row else False
        elif kind in ("char", "integer", "float", "date", "datetime", "text"):
            answer = self.app.ask(title, f"{title}:", edit_text(target.get("value"), meta, self.app.locale),
                                  check=lambda text: (parse(text, meta, self.app.locale),))
            if answer is None:
                return
            target["value"] = answer[0]
        else:
            self.app.say(tr("Dit kenmerk kan alleen in de browser worden gewijzigd."), "warn")
            return
        record.set(info.name, full)


def _property_text(item: dict, locale) -> str:
    kind, value = item.get("type"), item.get("value")
    if kind == "selection":
        return clean(dict(map(tuple, item.get("selection") or [])).get(value, "")) if value else ""
    if kind == "tags":
        names = {tag[0]: tag[1] for tag in item.get("tags") or []}
        return ", ".join(clean(names.get(v, v)) for v in value or [])
    return display(value, {"type": kind}, locale)
