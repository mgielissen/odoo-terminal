"""Changing one field of all marked lines at once, under the same rules as the browser."""

from __future__ import annotations

from typing import Any

from .. import arch, expr
from ..arch import FieldInfo
from ..i18n import tr
from ..record import Lines, Record
from ..values import NUMERIC, InputError, clean, parse
from .dialogs import TextEditor
from .fieldedit import FieldEditor, is_tags

TYPES = {"char", "text", "boolean", "date", "datetime", "many2one", "selection", *NUMERIC}


class Draft(Record):
    """Holds the new value. As in the browser, nothing is recomputed before saving."""

    def _onchange(self, names: list[str]) -> None:
        pass


class MultiEdit(FieldEditor):
    def __init__(self, screen) -> None:
        self.app, self.session, self.screen = screen.app, screen.session, screen
        self.context = {k: v for k, v in screen.context.items() if not k.startswith("search_default_")}
        ids = list(screen.marked)
        rows = self.session.call(screen.model, "web_read", ids, arch.spec(screen.fields, screen.search.names()),
                                 context=screen.call_context)
        self.records = [self._record(row) for row in rows]

    def _record(self, row: dict) -> Draft:
        record = Draft(self.session, self.screen.model, self.screen.fields, id=row["id"], context=self.context)
        record.reset(row)
        return record

    def _open(self, record: Record, info: FieldInfo) -> bool:
        """Whether the field can be changed in this record."""
        return not record.readonly(info.name) and not expr.test(info.invisible, record.names())

    def choices(self) -> list[tuple[str, str]]:
        """The columns that can be changed in at least one of the lines."""
        found = {}
        for column in self.screen.columns:
            info = self.screen.fields.get(column.name)
            if info and column.widget != "handle" and (info.type in TYPES or info.type == "many2many" and is_tags(info)) \
                    and any(self._open(record, info) for record in self.records):
                found.setdefault(column.name, clean(column.label))
        return list(found.items())

    def run(self) -> list[int]:
        """Ask for a field and its new value; returns the ids of the changed records."""
        items = self.choices()
        if not items:
            self.app.say(tr("In deze regels is niets te wijzigen."), "warn")
            return []
        name = self.app.choose(tr("Wijzigen in {number} regel(s)", number=len(self.records)), items)
        if not name:
            return []
        info = self.screen.fields[name]
        records = [record for record in self.records if self._open(record, info)]
        draft = records[0]
        texts = {self.text_value(record, info) for record in records}
        draft.changed = {}
        if is_tags(info):
            draft.data[name] = Lines(draft, info)
        elif len(texts) > 1 or info.secret:  # stars do not tell whether passwords are the same
            draft.data[name] = False
        if not self._ask(draft, info) or name not in (values := draft.changes()):
            return []
        empty = values[name] is False and info.type not in ("boolean", *NUMERIC)
        ids = [record.id for record in records if not (empty and record.required(name))]
        if not ids:
            raise InputError(tr("Verplicht:") + " " + draft.label(name))
        value = clean(self.text_value(draft, info)) or tr("(leeg)")
        question = tr("{label}: {value} toevoegen aan {number} regel(s)?") if is_tags(info) else \
            tr("{label} wijzigen in {value} voor {number} regel(s)?")
        question = question.format(label=draft.label(name), value=value, number=len(ids))
        if len(ids) < len(self.records):
            question += "\n\n" + tr("{number} gemarkeerde regel(s) blijven gelijk: dit veld is daar niet te wijzigen.",
                                    number=len(self.records) - len(ids))
        if not self.app.confirm(question, tr("Wijzigen"), tr("Terug")):
            return []
        self.session.call(self.screen.model, "write", ids, values, context=self.screen.call_context)
        return ids

    def _ask(self, draft: Record, info: FieldInfo) -> bool:
        """Let the user enter the new value. ``False`` if nothing was entered."""
        title = draft.label(info.name)
        if info.type == "boolean":
            value: Any = self.app.choose(title, [(True, tr("Ja")), (False, tr("Nee"))])
        elif info.type == "many2one":
            return self.choose_many2one(draft, info)
        elif info.type == "selection":
            return self.choose_selection(draft, info)
        elif info.type == "many2many":
            self.choose_tags(draft, info)
            return bool(draft.data[info.name])
        elif info.type == "text":
            value = self.app.dialog(TextEditor(title, draft.data.get(info.name) or ""))
        else:
            text = self.initial_text(draft, info) if draft.data.get(info.name) is not False else ""
            answer = self.app.ask(title, tr("Nieuwe waarde:"), text, secret=info.secret,
                                  check=lambda new: (parse(new, info.meta, self.app.locale, info.widget),))
            value = answer[0] if answer else None
        if value is None:
            return False
        draft.set(info.name, value or False if info.type not in NUMERIC else value)
        return True
