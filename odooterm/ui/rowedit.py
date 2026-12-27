"""Changing the cells of a list in place, in the lists where Odoo allows it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .. import arch, expr
from ..arch import FieldInfo
from ..i18n import tr
from ..record import Invalid, Record
from ..values import NUMERIC, InputError
from .fieldedit import FieldEditor, is_tags
from .multiedit import TYPES, Draft
from .terminal import LineEdit

if TYPE_CHECKING:
    from .list import ListScreen, Row


def fresh_context(context: dict) -> dict:
    return {key: value for key, value in context.items() if not key.startswith("search_default_")}


class RowEditor(FieldEditor):
    """The line that is being changed; it is saved when the cursor leaves it, as in the browser."""

    def __init__(self, screen: "ListScreen") -> None:
        self.app, self.session, self.screen = screen.app, screen.session, screen
        self.inline = bool(screen.root.get("editable"))
        self.row: Row | None = None
        self.record: Record | None = None
        self.column = 0  #: number of the visible column under the cursor
        self.typing: LineEdit | None = None
        self.saved = False  #: something was saved since the start

    # The line

    def open(self, row: "Row") -> None:
        """Make this the line to change."""
        # without an editable list the browser does not recompute anything before saving either
        kind = Record if self.inline else Draft
        record = kind(self.session, self.screen.model, self.screen.fields, id=row.data.get("id"),
                      context=fresh_context(self.screen.context), warn=self.app.message)
        self.record = record.load() if record.id else record.load_new()
        self.row = row

    def add(self) -> None:
        """A new line, at the side of the list where the browser puts it."""
        from .list import Row
        screen, row = self.screen, Row("record", {"id": None})
        place = 0 if screen.root.get("editable") == "top" else len(screen.rows)
        self.open(row)
        screen.rows.insert(place, row)
        screen.index = place
        self.column = next((i for i, _ in self._cells()), 0)

    def drop(self) -> None:
        """Forget a new line that was not saved."""
        if self.row is not None and not self.record.id and self.row in self.screen.rows:
            self.screen.rows.remove(self.row)

    def info(self, column: arch.Column) -> FieldInfo | None:
        return self.record.fields.get(column.name)

    def editable(self, column: arch.Column) -> bool:
        info = self.info(column)
        if info is None or column.widget == "handle" or not (info.type in TYPES or is_tags(info)):
            return False
        names = self.record.names()
        if expr.test(column.node.get("invisible"), names):
            return False
        own = column.node.get("readonly")
        return not (expr.test(own, names) if own is not None else self.record.readonly(info.name))

    def _cells(self) -> list[tuple[int, arch.Column]]:
        return [(i, c) for i, c in enumerate(self.screen.visible_columns()) if self.editable(c)]

    def texts(self, columns: list[arch.Column]) -> list[str]:
        names = self.record.names()
        return [self.text_value(self.record, self.record.fields[c.name], c.node)
                if c.name in self.record.fields and not expr.test(c.node.get("invisible"), names) else "" for c in columns]

    def save(self) -> bool:
        """Save the line. ``False`` if something is missing or wrong."""
        if not self.commit():
            return False
        if not self.record.dirty:
            return True
        new = not self.record.id
        try:
            self.record.save()
        except Invalid as exc:
            missing = self.record.missing()
            self.column = next((i for i, c in enumerate(self.screen.visible_columns()) if c.name in missing), self.column)
            self.app.say(str(exc), "error")
            return False
        self.saved = True
        self.screen.total += new
        rows = self.session.call(self.screen.model, "web_read", [self.record.id],
                                 arch.spec(self.screen.fields, self.screen.search.names()), context=self.screen.call_context)
        self.row.data = rows[0] if rows else {**self.row.data, "id": self.record.id}
        return True

    # Typing in a cell

    def start_edit(self, record: Record, info: FieldInfo, first: str = "") -> None:
        self.typing = LineEdit(first or self.initial_text(record, info), secret=info.secret,
                               select=not first and info.type in (*NUMERIC, "date", "datetime"))

    def commit(self) -> bool:
        """Process the typed text; after an error the cell stays open."""
        if not self.typing:
            return True
        try:
            if self.accept_text(self.record, self.info(self._current()), self.typing.text):
                self.typing = None
                return True
        except InputError as exc:
            self.app.say(str(exc), "error")
        return False

    def _current(self) -> arch.Column:
        columns = self.screen.visible_columns()
        self.column = min(self.column, len(columns) - 1)
        return columns[self.column]

    # Moving

    def _step(self, step: int) -> None:
        """To the next cell that can be changed, on the next line if needed."""
        ahead = [i for i, _ in self._cells() if (i - self.column) * step > 0]
        if ahead:
            self.column = ahead[0] if step > 0 else ahead[-1]
            return
        new = not self.record.id
        if new and step > 0 and self.record.dirty:
            if self.save():
                self.add()
        elif self._line(step) and (cells := self._cells()):
            self.column = cells[0 if step > 0 else -1][0]

    def _line(self, step: int) -> bool:
        """Save this line and go to the one above or below."""
        screen = self.screen
        if not self.save():
            return False
        self.drop()
        records = [i for i, row in enumerate(screen.rows) if row.kind == "record"]
        place = next((i for i in (records if step > 0 else reversed(records)) if (i - screen.index) * step > 0), None)
        if place is None and not screen.search.group_by and \
                (screen.offset + len(screen.rows) < screen.total if step > 0 else screen.offset):
            screen._page(step)
            place = 0 if step > 0 else len(screen.rows) - 1
        if place is None:
            if self.record.id or not records:
                return False
            place = min(screen.index, records[-1])
        screen.index = place
        self.open(screen.rows[place])
        return True

    # Keys

    def handle(self, key: str) -> bool:
        """Process a key; ``False`` if it is for the list, after the changes have been saved."""
        if self.typing:
            return self._handle_typing(key)
        if key in ("ESC", "F12"):
            self._cancel()
        elif key in ("TAB", "BTAB"):
            self._step(1 if key == "TAB" else -1)
        elif key in ("LEFT", "RIGHT"):
            last = len(self.screen.visible_columns()) - 1
            self.column = max(0, min(last, self.column + (1 if key == "RIGHT" else -1)))
        elif key in ("UP", "DOWN"):
            self._line(1 if key == "DOWN" else -1)
        elif key == "F2":
            if self.save():
                self.app.say(tr("Opgeslagen."), "good")
        elif key in ("F6", "^N") and self.inline and self.screen.can_create and not self.screen.search.group_by:
            if self.save():
                self.drop()
                self.add()
        elif key in ("ENTER", "F4", " ", "BACK", "DEL") or len(key) == 1:
            column = self._current()
            if self.editable(column):
                self.change_cell(self.record, self.info(column), "BACK" if key == "DEL" else key)
            elif key == "ENTER":
                self._step(1)
            else:
                self.app.say(tr("Dit vak is alleen-lezen."), "warn")
        elif self.save():
            self.screen.stop_editing()
            return False
        return True

    def _handle_typing(self, key: str) -> bool:
        info = self.info(self._current())
        if key in ("ESC", "F12"):
            self.typing = None
        elif key == "F4":
            text, self.typing = self.typing.text, None
            if info.type == "many2one":
                self.choose_many2one(self.record, info, text)
            elif info.type == "selection":
                self.choose_selection(self.record, info)
            elif info.type in ("date", "datetime"):
                self.pick_date(self.record, info)
        elif key in ("ENTER", "TAB", "BTAB"):
            if self.commit():
                self._step(-1 if key == "BTAB" else 1)
        elif key in ("UP", "DOWN", "PGUP", "PGDN") or key.startswith("F") and len(key) > 1:
            return not self.commit() or self.handle(key)
        else:
            self.typing.handle(key)
        return True

    def _cancel(self) -> None:
        """Forget the changes in this line; without changes stop altogether."""
        if self.record.dirty:
            if self.app.confirm(tr("Wijzigingen in deze regel vergeten?")):
                if self.record.id:
                    self.open(self.row)
                else:
                    self.screen.stop_editing()
        else:
            self.screen.stop_editing()

    def may_leave(self) -> bool:
        """Ask what to do with a change that is not saved yet; ``False`` to stay."""
        if not self.typing and not self.record.dirty:
            return True
        choice = self.app.message(tr("Er zijn wijzigingen die nog niet zijn bewaard."), tr("Afsluiten"),
                                  [tr("Opslaan"), tr("Niet opslaan"), tr("Terug")])
        if choice == 0:
            done: list[bool] = []
            self.app.guard(lambda: done.append(self.save()))
            return bool(done and done[0])
        return choice == 1


def start(screen: "ListScreen") -> RowEditor | None:
    """Begin with the line under the cursor, or with a new one in an empty list."""
    editor, row = RowEditor(screen), screen.current
    if row is not None and row.kind == "record":
        editor.open(row)
    elif not screen.rows and editor.inline and screen.can_create:
        editor.add()
    else:
        screen.app.say(tr("Zet de cursor eerst op een regel."), "warn")
        return None
    cells = editor._cells()
    if not cells:
        editor.drop()
        screen.app.say(tr("In deze regel is niets te wijzigen."), "warn")
        return None
    editor.column = cells[0][0]
    return editor
