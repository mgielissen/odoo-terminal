"""Dialogs that appear over the screen and return one answer."""

from __future__ import annotations

import calendar
import datetime as dt
import re
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import unquote

from .. import qr
from ..i18n import month as month_name, Text, tr
from ..preview import fit
from ..richtext import Document, Rich
from ..values import SERVER_DATE, InputError, clean, clip, pad, server_date, width, wrap
from .terminal import LineEdit, Terminal

if TYPE_CHECKING:
    from .attach import Attachments


class Dialog:
    """Base class. ``done`` becomes true once ``result`` is final."""

    title = ""
    hint = Text("Enter=OK  Esc=Terug")
    poll = -1  #: time in ms to wait before ``idle`` is called

    def __init__(self) -> None:
        self.done = False
        self.result: Any = None

    def finish(self, result: Any = None) -> None:
        self.result = result
        self.done = True

    def draw(self, term: Terminal) -> None:
        raise NotImplementedError

    def handle(self, key: str) -> None:
        raise NotImplementedError

    def idle(self) -> None:
        pass

    def unsaved(self) -> bool:
        """Whether closing without a result loses something the user should be asked about."""
        return False

    def frame(self, term: Terminal, height: int, size: int) -> tuple[int, int, int, int]:
        """Draw the frame; returns (y, x, height, width) of the inside."""
        rows, columns = term.size
        height, size = min(height + 2, rows), min(size + 4, columns)
        y, x = max(0, (rows - height) // 2), max(0, (columns - size) // 2)
        term.box(y, x, height, size, self.title)
        if self.hint:
            term.put(y + height - 1, x + 2, f" {clip(self.hint, size - 6)} ", "key")
        return y + 1, x + 2, height - 2, size - 4


class QrCode(Dialog):
    """The QR code for an authenticator app, on the whole screen because a phone needs it large and undisturbed."""

    def __init__(self, address: str, secret: str) -> None:
        super().__init__()
        self.secret = secret
        #: the last parts are what every app assumes already; without the issuer it fits in an even smaller window
        short = address.replace("&algorithm=SHA1", "").replace("&digits=6", "").replace("&period=30", "")
        self.addresses = [short, re.sub(r"&issuer=[^&]*", "", short)]

    def draw(self, term: Terminal) -> None:
        rows, columns = term.size
        term.begin()
        code: list[str] = []
        for address in self.addresses:
            try:
                code = code or qr.lines(address, rows, columns)
            except ValueError:
                pass  # too long, try the shorter one
        for y, line in enumerate(code):
            term.put(y, 0, line, "qr")
        left = len(code[0]) + 2 if code else 1
        key = tr("Sleutel:") + "\n" + self.secret
        if code:
            text = tr("Scan deze code met de app op uw telefoon.\n\nDruk daarna op Enter en typ de code die de app laat zien.")
        else:
            text = tr("Het venster is te klein voor de QR-code. Maak het groter, of typ deze sleutel over in de app.")
        if columns - left >= 20:
            for y, line in enumerate(wrap(f"{text}\n\n{key}\n\n" + tr("Enter=Verder"), columns - left - 1)):
                term.put(y + 1, left, line, "text")

    def handle(self, key: str) -> None:
        if key in ("ENTER", "ESC", "F12", "F2"):
            self.finish()


class Message(Dialog):
    """Show text; with ``buttons`` the dialog returns the chosen index."""

    def __init__(self, text: str, title: str = "", buttons: list[str] | None = None,
                 default: int = 0, style: str = "text") -> None:
        super().__init__()
        self.text, self.title, self.style = text.strip(), title or tr("Bericht"), style
        self.buttons = buttons or ["OK"]
        self.current = default
        self.top = 0

    def draw(self, term: Terminal) -> None:
        rows, columns = term.size
        bar = "  ".join(f"[ {b} ]" for b in self.buttons)
        size = min(columns - 6, max(44, width(bar), min(90, max((width(l) for l in self.text.split("\n")), default=0))))
        self.lines = wrap(self.text, size)
        self.hint = tr("←→=Kiezen  Enter=OK") if len(self.buttons) > 1 else tr("Enter=Verder")
        if len(self.lines) + 2 > rows - 4:
            self.hint = tr("↑↓=Lezen") + "  " + self.hint
        y, x, height, size = self.frame(term, min(len(self.lines) + 2, rows - 4), size)
        self.room = max(1, height - 2)
        self.top = max(0, min(self.top, len(self.lines) - self.room))
        for index, line in enumerate(self.lines[self.top:self.top + self.room]):
            term.put(y + index, x, line, self.style, size)
        if self.top + self.room < len(self.lines):
            term.put(y + self.room, x, tr("meer ↓"), "dim")
        x = x + max(0, (size - width(bar)) // 2)
        for index, label in enumerate(self.buttons):
            x = term.put(y + height - 1, x, f"[ {label} ]", "cursor" if index == self.current else "text") + 2

    def handle(self, key: str) -> None:
        if key == "ENTER":
            self.finish(self.current)
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)
        elif key in ("LEFT", "BTAB"):
            self.current = (self.current - 1) % len(self.buttons)
        elif key in ("RIGHT", "TAB"):
            self.current = (self.current + 1) % len(self.buttons)
        elif key in ("UP", "PGUP"):
            self.top -= 1 if key == "UP" else self.room
        elif key in ("DOWN", "PGDN", " "):
            self.top += 1 if key == "DOWN" else self.room
        elif len(key) == 1:
            matches = [i for i, b in enumerate(self.buttons) if b.lower().startswith(key.lower())]
            if len(matches) == 1 and len(self.buttons) > 1:
                self.finish(matches[0])


class Prompt(Dialog):
    """Ask for one line of text."""

    def __init__(self, title: str, label: str, text: str = "", *, secret: bool = False,
                 check: Callable[[str], Any] | None = None, mention: Callable[[], str] | None = None,
                 files: "Attachments | None" = None) -> None:
        super().__init__()
        self.title, self.label, self.check, self.mention, self.files = title, label, check, mention, files
        if files is not None:
            self.hint = tr("Enter=Versturen  @=Collega noemen  F6=Bijlage  Esc=Terug")
        self.edit = LineEdit(text, secret=secret, select=bool(text))
        self.error = ""

    def draw(self, term: Terminal) -> None:
        lines = wrap(self.label, 60)
        y, x, height, size = self.frame(term, len(lines) + 3, 60)
        for index, line in enumerate(lines):
            term.put(y + index, x, line, "text", size)
        if self.error:
            term.put(y + len(lines) + 1, x, self.error, "error", size)
        elif self.files:
            term.put(y + len(lines) + 1, x, clip(self.files.text, size), "dim", size)
        self.edit.draw(term, y + len(lines), x, size)

    def handle(self, key: str) -> None:
        if key == "ENTER":
            try:
                self.finish(self.check(self.edit.text) if self.check else self.edit.text)
            except InputError as exc:
                self.error = str(exc)
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)
        elif key == "F6" and self.files is not None:
            self.files.change()
        else:
            self.error = ""
            self.edit.handle(key)
            if key == "@" and self.mention and starts_word(self.edit.text, self.edit.position - 1):
                for char in self.mention():
                    self.edit.handle(char)


def starts_word(text: str, position: int) -> bool:
    """Whether a word begins here; the @ in an e-mail address does not mention anyone."""
    return not text[:position].strip() or text[position - 1].isspace()


def matches(needle: str, text: str) -> bool:
    """All typed words occur, in any order."""
    text = text.lower()
    return all(word in text for word in needle.lower().split())


class Choice(Dialog):
    """Numbered list of choices; typing filters, digits choose directly.

    ``items`` are (value, text) pairs; a value of ``None`` is a heading.
    With ``multi`` the dialog returns a list of all marked values. With ``switches`` space marks
    those values; the result is a list if that changed something, otherwise the chosen value.
    """

    def __init__(self, title: str, items: list[tuple[Any, str]], *, current: Any = None, multi: bool = False,
                 marked: set | None = None, numbered: bool = True, switches: set | None = None) -> None:
        super().__init__()
        self.title, self.items, self.multi = title, items, multi
        self.marked = set(marked or ())
        self.before = set(self.marked)
        self.switches = switches or set()
        self.numbered = numbered and not multi
        self.filter = ""
        self.top = 0
        self.index = next((i for i, item in enumerate(self.visible()) if item[0] == current and current is not None), 0)
        self._skip(1)
        self.hint = tr("Spatie=Markeren  Enter=OK  Esc=Terug") if multi or switches else tr("Typ=Zoeken  Enter=Kiezen  Esc=Terug")

    def _markable(self, item: tuple[Any, str]) -> bool:
        return self.multi or bool(self.switches) and item[0] in self.switches

    def visible(self) -> list[tuple[Any, str]]:
        if not self.filter or self._number() is not None:
            return self.items
        return [item for item in self.items if item[0] is not None and matches(self.filter, item[1])]

    def _number(self) -> int | None:
        """The position in ``items`` of the typed number, or ``None``."""
        if not (self.numbered and self.filter.isdigit()):
            return None
        real = [index for index, item in enumerate(self.items) if item[0] is not None]
        return real[int(self.filter) - 1] if 1 <= int(self.filter) <= len(real) else None

    def _filtered(self, text: str) -> None:
        self.filter = text
        self.index = self._number() or 0
        self._skip(1)

    def _skip(self, step: int) -> None:
        items = self.visible()
        for _ in items:
            if self.index < len(items) and items[self.index][0] is None:
                self.index = (self.index + step) % len(items)

    def draw(self, term: Terminal) -> None:
        rows, columns = term.size
        items = self.visible()
        size = max([width(clean(i[1])) + 7 for i in self.items] + [width(self.title) + 4, width(self.hint) + 2, 30])
        y, x, height, size = self.frame(term, min(len(self.items) + 1, rows - 3), min(size, columns - 4))
        room = max(1, height - 1)
        self.room = room
        self.index = max(0, min(self.index, len(items) - 1))
        self.top = max(0, min(max(self.index - room + 1, self.top), self.index))
        if self.index == 1 and self.top == 1:
            self.top = 0
        numbers = {id(item): n for n, item in enumerate((i for i in items if i[0] is not None), 1)}
        for row, item in enumerate(items[self.top:self.top + room]):
            text = clean(item[1])
            if item[0] is None:
                term.put(y + row, x, text, "head", size)
                continue
            if self._markable(item):
                text = ("[X] " if item[0] in self.marked else "[ ] ") + text
            elif self.switches:
                text = "    " + text
            elif self.numbered:
                text = f"{numbers[id(item)]:>3}. {text}"
            style = "cursor" if self.top + row == self.index else "text"
            term.put(y + row, x, pad(text, size), style, size)
        if self.filter:
            if not items:
                term.put(y, x, tr("Niets gevonden."), "dim", size)
            what = tr("Keuze") if self._number() is not None else tr("Zoek")
            term.put(y + height - 1, x, f"{what}: {self.filter}_", "bright", size)
        elif len(items) > room:
            number, total = self.index + 1, len(items)
            term.put(y + height - 1, x, tr("{number} van {total}", number=number, total=total), "dim", size)

    def handle(self, key: str) -> None:
        items = self.visible()
        moves = {"UP": -1, "BTAB": -1, "DOWN": 1, "TAB": 1}
        if key in moves and items:
            self.index = (self.index + moves[key]) % len(items)
            self._skip(moves[key])
        elif key in ("PGUP", "PGDN") and items:
            self.index = max(0, min(len(items) - 1, self.index + (self.room if key == "PGDN" else -self.room)))
            self._skip(1)
        elif key == "HOME":
            self.index = 0
            self._skip(1)
        elif key == "END":
            self.index = len(items) - 1
            self._skip(-1)
        elif key in ("ESC", "F12", "F3"):
            if self.filter:
                self._filtered("")
            else:
                self.finish(None)
        elif key == "ENTER":
            self._accept(items)
        elif key == " " and items and self._markable(items[self.index]):
            self.marked ^= {items[self.index][0]}
        elif key == " " and not self.filter:
            return  # space only marks; Enter carries out
        elif key == "BACK":
            self._filtered(self.filter[:-1])
        elif len(key) == 1 and key.isprintable():
            self._filtered(self.filter + key)

    def _accept(self, items: list) -> None:
        if self.multi or self.marked != self.before:
            self.finish([item[0] for item in self.items if item[0] in self.marked])
            return
        if items:
            self.finish(items[self.index][0])


class Lookup(Dialog):
    """Look up a record by name (F4 on a relation field).

    ``search(text)`` returns (id, name) pairs. The result is ``("pick", id, name)``,
    ``("create", text)``, ``("edit", text)``, ``("more", text)``, ``("clear",)`` or ``None``.
    """

    hint = Text("Typ=Zoeken  Enter=Kiezen  F6=Nieuw  F7=Uitgebreid  F4=Leeg  Esc=Terug")
    poll = 250

    def __init__(self, title: str, search: Callable[[str], list], text: str = "", *, create: bool = True,
                 rows: list | None = None) -> None:
        super().__init__()
        self.title, self.search, self.create = title, search, create
        self.edit = LineEdit(text, select=bool(text))
        self.rows = search(text) if rows is None else rows
        self.searched = text
        self.index = self.top = 0
        if not create:
            self.hint = tr("Typ=Zoeken  Enter=Kiezen  F7=Uitgebreid  F4=Leeg  Esc=Terug")

    def idle(self) -> None:
        if self.edit.text != self.searched:
            self.searched = self.edit.text
            self.rows, self.index, self.top = self.search(self.searched.strip()), 0, 0

    def draw(self, term: Terminal) -> None:
        rows, columns = term.size
        y, x, height, size = self.frame(term, min(18, rows - 3), min(76, columns - 4))
        room = height - 2
        self.room = room
        self.top = max(0, min(max(self.index - room + 1, self.top), self.index))
        for row, item in enumerate(self.rows[self.top:self.top + room]):
            style = "cursor" if self.top + row == self.index else "text"
            term.put(y + 2 + row, x, pad(clean(item[1]), size), style, size)
        if not self.rows:
            term.put(y + 2, x, tr("Niets gevonden.") + (" " + tr("F6 maakt een nieuw record.") if self.create else ""), "warn", size)
        start = term.put(y, x, tr("Zoek:"), "text") + 1
        self.edit.draw(term, y, start, x + size - start)

    def handle(self, key: str) -> None:
        if key in ("UP", "BTAB"):
            self.index = max(0, self.index - 1)
        elif key in ("DOWN", "TAB"):
            self.index = min(max(0, len(self.rows) - 1), self.index + 1)
        elif key == "PGUP":
            self.index = max(0, self.index - self.room)
        elif key == "PGDN":
            self.index = min(max(0, len(self.rows) - 1), self.index + self.room)
        elif key == "ENTER":
            self.idle()
            if self.rows:
                row = self.rows[self.index]
                self.finish(("pick", row[0], row[1]))
        elif key == "F4":
            self.finish(("clear",))
        elif key == "F6" and self.create:
            self.finish(("edit", self.edit.text.strip()))
        elif key == "F7":
            self.finish(("more", self.edit.text.strip()))
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)
        else:
            self.edit.handle(key)


class Calendar(Dialog):
    """Pick a date. The result is a server date (YYYY-MM-DD)."""

    title = Text("Datum kiezen")
    hint = Text("Pijlen  PgUp/PgDn=Maand  V=Vandaag  Enter")

    def __init__(self, value: str | None, today: dt.date) -> None:
        super().__init__()
        self.today = today
        self.day = server_date(value) if value else today

    def draw(self, term: Terminal) -> None:
        y, x, _, size = self.frame(term, 9, 42)
        term.put(y, x, f"{month_name(self.day.month)} {self.day.year}".center(size), "title")
        term.put(y + 1, x, "  {}   {}  {}  {}  {}  {}  {}  {}".format(*tr("wk ma di wo do vr za zo").split()), "dim")
        for row, week in enumerate(calendar.Calendar().monthdatescalendar(self.day.year, self.day.month)):
            term.put(y + 2 + row, x, f"  {week[0].isocalendar()[1]:>2}", "dim")
            for column, day in enumerate(week):
                if day.month != self.day.month:
                    continue
                style = "cursor" if day == self.day else "bright" if day == self.today else "text"
                term.put(y + 2 + row, x + 7 + column * 4, f"{day.day:>2}", style)

    def handle(self, key: str) -> None:
        days = {"LEFT": -1, "RIGHT": 1, "UP": -7, "DOWN": 7}
        if key in days:
            self.day += dt.timedelta(days=days[key])
        elif key in ("PGUP", "PGDN"):
            month = self.day.year * 12 + self.day.month - 1 + (1 if key == "PGDN" else -1)
            year, month = divmod(month, 12)
            self.day = dt.date(year, month + 1, min(self.day.day, calendar.monthrange(year, month + 1)[1]))
        elif key.lower() in ("v", "t", tr("vandaag")[0]):
            self.day = self.today
        elif key == "ENTER":
            self.finish(self.day.strftime(SERVER_DATE))
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)


class TextEditor(Dialog):
    """Edit or read multi-line text. With a ``Document`` the formatting stays; the result is html then."""

    def __init__(self, title: str, text: str | Document = "", *, readonly: bool = False, mention: Callable[[], str] | None = None,
                 files: "Attachments | None" = None) -> None:
        super().__init__()
        self.title, self.readonly, self.files = title, readonly, files
        self.mention = mention  #: asks for the name to put after an @
        self.document = text if isinstance(text, Document) else None
        self.lines: list[str] = list(text.lines) if isinstance(text, Document) else text.split("\n")
        self.original = list(self.lines)
        self.row = self.column = self.top = 0
        if mention:  # a message: go on where it ends
            self.row, self.column = len(self.lines) - 1, len(self.lines[-1])
        self.hint = tr("↑↓ PgUp/PgDn=Bladeren  Esc=Terug") if readonly else tr("F2=Klaar  Esc=Annuleren  ^K=Regel weg")
        if self.document and not readonly:
            self.hint = tr("F2=Klaar  Esc=Annuleren  ^K=Regel weg") + "  " + (
                tr("F8=Afvinken") if any("[" in line.prefix for line in self.document.lines) else tr("**tekst**=Vet"))
        if mention:
            self.hint = tr("F2=Klaar  @=Collega noemen  F6=Bijlage  Esc=Annuleren")

    def unsaved(self) -> bool:
        return not self.readonly and self.lines != self.original

    def _layout(self, size: int) -> list[tuple[int, int, str]]:
        """Screen lines as (line, start column, text), wrapped to the width."""
        layout = []
        for number, line in enumerate(self.lines):
            start = 0
            while True:
                part = clip(line[start:], size, mark=False)
                if start + len(part) < len(line) and " " in part.strip():
                    part = part[: part.rstrip().rfind(" ") + 1] or part
                layout.append((number, start, part))
                start += len(part)
                if start >= len(line) or not part:
                    break
        return layout

    def draw(self, term: Terminal) -> None:
        rows, columns = term.size
        y, x, height, size = self.frame(term, rows - 4, min(100, columns - 6))
        if self.files:
            height -= 1
            term.put(y + height, x, clip(self.files.text, size), "dim", size)
        self.size, self.room = size - 1, height
        layout = self._layout(self.size)
        at = max(i for i, (n, start, _) in enumerate(layout) if n < self.row or (n == self.row and start <= self.column))
        if self.readonly:
            self.top = max(0, min(self.top, len(layout) - height))
        else:
            self.top = max(0, min(max(at - height + 1, self.top), at))
        for index, (number, start, text) in enumerate(layout[self.top:self.top + height]):
            line, column = self.lines[number], x
            if not isinstance(line, Rich):
                term.put(y + index, x, text, "value", size)
                continue
            for style, chars in groupby(range(start, start + len(text)), lambda place: _style(line, place)):
                column = term.put(y + index, column, "".join(line[place] for place in chars), style, x + size - column)
        if self.readonly:
            if self.top + height < len(layout):
                term.put(y + height - 1, x + size - 6, tr("meer ↓"), "dim")
        else:
            term.cursor = (y + at - self.top, x + width(layout[at][2][: self.column - layout[at][1]]))

    def _vertical(self, step: int) -> None:
        layout = self._layout(self.size)
        at = max(i for i, (n, start, _) in enumerate(layout) if n < self.row or (n == self.row and start <= self.column))
        offset = self.column - layout[at][1]
        target = max(0, min(len(layout) - 1, at + step))
        number, start, text = layout[target]
        self.row, self.column = number, min(start + min(offset, len(text)), len(self.lines[number]))

    def handle(self, key: str) -> None:
        if key in ("ESC", "F12", "F3"):
            self.finish(None)
        elif self.readonly:
            steps = {"UP": -1, "DOWN": 1, "PGUP": -self.room, "PGDN": self.room, " ": self.room}
            if key in steps:
                self.top += steps[key]
            elif key == "ENTER":
                self.finish(None)
        elif key == "F2":
            self.finish(self.document.html(self.lines) if self.document else "\n".join(self.lines))
        elif key == "F6" and self.files is not None:
            self.files.change()
        elif key in ("UP", "DOWN", "PGUP", "PGDN"):
            self._vertical({"UP": -1, "DOWN": 1, "PGUP": -self.room, "PGDN": self.room}[key])
        else:
            self._edit(key)

    def _edit(self, key: str) -> None:
        line, column = self.lines[self.row], self.column
        if self.document and self._edit_rich(key, line, column):
            return
        if key == "ENTER":
            self.lines[self.row:self.row + 1] = [line[:column], line[column:]]
            self.row, self.column = self.row + 1, 0
        elif key == "BACK":
            if column:
                self.lines[self.row], self.column = line[:column - 1] + line[column:], column - 1
            elif self.row:
                previous = self.lines[self.row - 1]
                self.lines[self.row - 1:self.row + 1] = [previous + line]
                self.row, self.column = self.row - 1, len(previous)
        elif key == "DEL":
            if column < len(line):
                self.lines[self.row] = line[:column] + line[column + 1:]
            elif self.row + 1 < len(self.lines):
                self.lines[self.row:self.row + 2] = [line + self.lines[self.row + 1]]
        elif key == "LEFT":
            if column:
                self.column -= 1
            elif self.row:
                self.row, self.column = self.row - 1, len(self.lines[self.row - 1])
        elif key == "RIGHT":
            if column < len(line):
                self.column += 1
            elif self.row + 1 < len(self.lines):
                self.row, self.column = self.row + 1, 0
        elif key == "HOME":
            self.column = 0
        elif key == "END":
            self.column = len(line)
        elif key == "^K":
            del self.lines[self.row]
            self.lines = self.lines or [Rich() if self.document else ""]
            self.row, self.column = min(self.row, len(self.lines) - 1), 0
        elif key == "TAB":
            self._type("    ")
        elif len(key) == 1:
            if key == "@" and self.mention and starts_word(line, column):
                key += self.mention()
            self._type(key)

    def _type(self, text: str) -> None:
        line, column = self.lines[self.row], self.column
        self.lines[self.row] = line.insert(column, text) if isinstance(line, Rich) else line[:column] + text + line[column:]
        self.column = column + len(text)

    def _edit_rich(self, key: str, line: Rich, column: int) -> bool:
        """What is different in a text with lists and with parts that cannot be changed. ``False``: nothing."""
        sign = len(line.prefix)
        other = self.lines[self.row - 1] if key == "BACK" and not column and self.row else \
            self.lines[self.row + 1] if key == "DEL" and column == len(line) and self.row + 1 < len(self.lines) else None
        if key == "ENTER":
            if line.locked:
                new = [line, Rich()] if column else [Rich(), line]
            else:
                new = line.split(column)
            self.lines[self.row:self.row + 1] = new
            if len(new) > 1:
                self.row += 1
                line = new[1]
                self.column = 0 if line.locked or column < sign else len(line.prefix)
            else:
                self.column = 0
        elif line.locked and key in ("BACK", "DEL", "TAB") or line.locked and len(key) == 1 or other is not None and other.locked:
            self.hint = tr("Dit deel kan hier niet worden gewijzigd.  ^K=Regel weg")
        elif key == "F8" and "[" in line.prefix:
            place = line.index("[") + 1
            mark = " " if line[place] in "xX" else "x"
            self.lines[self.row] = line[:place] + mark + line[line.index("]"):]
        elif key == "BACK" and sign and column == sign:  # the dash goes in one stroke
            self.lines[self.row], self.column = line[column:], 0
        elif key == "DEL" and other is not None and other.prefix:
            self.lines[self.row:self.row + 2] = [line + other[len(other.prefix):]]
        elif key == "TAB" and sign and column <= sign:  # one level deeper
            self.lines[self.row], self.column = Rich("  ", (), line.leaf) + line, column + 2
        else:
            return False
        return True


def _style(line: Rich, place: int) -> str:
    """How a character of a formatted text looks."""
    if line.locked or place < len(line.prefix):
        return "key"
    if line.leaf is not None and line.leaf.node.tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        return "head"
    around = line.marks[place]
    if any(node.tag == "a" for node in around):
        return "field"
    return "bright" if any(node.tag in ("b", "strong") or "font-weight: b" in node.start for node in around) else "value"


class Preview(Dialog):
    """A print preview as text. Returns "save", "print" or None."""

    def __init__(self, title: str, text: str, *, printer: bool = False, page: bool = False) -> None:
        super().__init__()
        self.title, self.printer = title, printer
        self.source = self.lines = [line.expandtabs().rstrip() for line in text.strip("\n").split("\n")]
        self.page = page  #: a page of a report may lose empty space to fit on the screen
        self.fitted = 0
        self.top = self.left = 0
        self.room, self.size = 1, 1
        self.hint = (tr("P=Afdrukken") + "  " if printer else "") + tr("S=Bewaren  ↑↓←→=Bladeren  Esc=Terug")

    def draw(self, term: Terminal) -> None:
        rows, columns = term.size
        if self.page and self.fitted != columns:
            self.lines, self.fitted = fit(self.source, columns - 4), columns
        longest = max(map(width, self.lines))
        y, x, self.room, self.size = self.frame(term, rows - 2, min(max(longest, 60), columns - 4))
        self.top = max(0, min(self.top, len(self.lines) - self.room))
        self.left = max(0, min(self.left, longest - self.size))
        for index, line in enumerate(self.lines[self.top:self.top + self.room]):
            term.put(y + index, x, line[self.left:], "value", self.size)

    def handle(self, key: str) -> None:
        down = {"UP": -1, "DOWN": 1, "PGUP": -self.room, "PGDN": self.room, " ": self.room,
                "HOME": -len(self.lines), "END": len(self.lines)}
        if key in down:
            self.top += down[key]
        elif key in ("LEFT", "RIGHT"):
            self.left += 10 if key == "RIGHT" else -10
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)
        elif key in ("s", "S", "F2"):
            self.finish("save")
        elif key in ("p", "P") and self.printer:
            self.finish("print")


def expand_path(text: str) -> Path:
    """The path that was typed, or that the terminal typed for a file that was dropped on it."""
    text = text.strip()
    if text.startswith("file://"):
        text = unquote(text[7:])
    elif len(text) > 1 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return Path(text).expanduser()


def existing_file(text: str) -> Path | None:
    if not text.strip():
        return None
    path = expand_path(text)
    if not path.is_file():
        raise InputError(tr("Bestand niet gevonden: {path}", path=path))
    return path
