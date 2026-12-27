"""The menu bar with pull-down menus, as main screen and as a dialog over any other screen (F3)."""

from __future__ import annotations

import re

from ..i18n import Text, tr
from ..values import clean, clip, pad, width
from .dialogs import Dialog, matches
from .screen import Screen, draw_logo
from .terminal import LineEdit
from .work import summary

SYSTEM = "system"  #: id of the menu of this program itself


class PullDown:
    """State and drawing of the menu bar.

    ``path`` is the cursor position per level: ``[5]`` is the sixth menu on the bar,
    ``[5, 0, 2]`` the third line in the first submenu of it.
    """

    def __init__(self, app, path: list[int] | None = None) -> None:
        self.app = app
        self.path = list(path or [0])
        self.edit = LineEdit()
        self.unfolded = False  #: keep unfolding while walking past a menu without lines

    def bar(self) -> list[dict]:
        root = self.app.menus.get("root") or {}
        system = {"id": SYSTEM, "name": tr("Systeem"), "children": [
            {"id": SYSTEM, "name": label, "children": [], "system": key} for key, label in self.app.system_options()]}
        return [*self._children(root), system]

    def _children(self, menu: dict) -> list[dict]:
        children = menu.get("children") or []
        if menu.get("id") == SYSTEM:
            return children
        found = [self.app.menus[str(i)] for i in children if str(i) in self.app.menus]
        return [child for child in found if child.get("actionID") or self._children(child)]

    def levels(self) -> list[list[dict]]:
        """The lines of every open level; moves the cursor back inside the list if needed."""
        result = [self.bar()]
        for depth, index in enumerate(self.path):
            entries = result[depth]
            self.path[depth] = index = max(0, min(index, len(entries) - 1))
            if depth + 1 < len(self.path):
                children = self._children(entries[index])
                if not children:
                    del self.path[depth + 1:]
                    break
                result.append(children)
        return result

    def draw(self, term, top: int, bottom: int) -> None:
        """Draw the bar on line ``top``; pull-down menus stay above ``bottom``."""
        columns = term.size[1]
        levels = self.levels()
        cells, x, row = [], 1, 0
        for number, menu in enumerate(levels[0], 1):
            label = f" {number} {clean(menu['name'])} "
            if x > 1 and x + width(label) > columns - 1:
                x, row = 1, row + 1
            cells.append((row, x, label))
            x += width(label)
        shown = max(1, min(row + 1, (bottom - top) // 3))
        current = self.path[0]
        first = max(0, cells[current][0] - shown + 1)
        for index in range(shown):
            term.fill(top + index, 0, columns)
        term.fill(top + shown, 0, columns, "box", "─")
        for index, (row, x, label) in enumerate(cells):
            if first <= row < first + shown:
                term.put(top + row - first, x, label, "cursor" if index == current else "text")
        left = right = cells[current][1]
        y = top + shown
        for depth in range(1, len(levels)):
            left, right, y = self._box(term, levels[depth], self.path[depth], left, right, y, top + shown, bottom,
                                       last=depth == len(levels) - 1)

    def _box(self, term, entries: list[dict], current: int, left: int, right: int, y: int, low: int,
             bottom: int, last: bool) -> tuple[int, int, int]:
        """One pull-down menu, right of its parent or else left; returns (left, right, line) for a submenu."""
        columns = term.size[1]
        labels = [clean(entry["name"]) + (" ►" if self._children(entry) else "") for entry in entries]
        size = min(max(width(label) for label in labels) + 9, columns)
        height = min(len(entries) + 2, bottom - low)
        x = right if right + size <= columns else left - size + 1 if left - size + 1 >= 0 and left != right \
            else max(0, columns - size)
        y = max(low, min(y, bottom - height))
        term.panel = True
        term.box(y, x, height, size)
        room = height - 2
        start = max(0, min(current - room // 2, len(entries) - room))
        for row in range(room):
            index = start + row
            text = f"{index + 1:>3} {clip(labels[index], size - 8)}"
            term.put(y + 1 + row, x + 1, pad(" " + text, size - 2),
                     ("cursor" if last else "input") if index == current else "text")
        if start:
            term.put(y, x + size - 4, "↑", "bright")
        if start + room < len(entries):
            term.put(y + height - 1, x + size - 4, "↓", "bright")
        term.panel = False
        return x, x + size - 1, y + 1 + current - start

    def draw_prompt(self, term, y: int, size: int) -> None:
        prompt = tr("Keuze of zoekwoord") + " ===> "
        term.put(y, 1, prompt, "text")
        self.edit.draw(term, y, 1 + width(prompt), max(4, size - width(prompt) - 3))

    def back(self) -> bool:
        """One step back; ``False`` if nothing is open any more."""
        if self.edit.text:
            self.edit = LineEdit()
        elif len(self.path) > 1:
            self.path.pop()
            self.unfolded = False
        else:
            return False
        return True

    def fold(self) -> None:
        self.path, self.edit, self.unfolded = self.path[:1], LineEdit(), False

    def handle(self, key: str) -> dict | None:
        """Process a key; returns the chosen menu as soon as there is one."""
        levels = self.levels()
        entries = levels[-1]
        if key == "ENTER":
            text, self.edit = self.edit.text.strip(), LineEdit()
            return self._typed(text) if text else self._enter(entries[self.path[-1]])
        if key in ("LEFT", "RIGHT", "HOME", "END") and self.edit.text:
            self.edit.handle(key)
        elif key in ("DOWN", "UP", "TAB", "BTAB") and len(self.path) > 1:
            self.path[-1] = (self.path[-1] + (1 if key in ("DOWN", "TAB") else -1)) % len(entries)
        elif key == "DOWN":
            self._enter(entries[self.path[0]], run=False)
        elif key in ("HOME", "END"):
            self.path[-1] = 0 if key == "HOME" else len(entries) - 1
        elif key in ("PGUP", "PGDN") and len(self.path) > 1:
            self.path[-1] = max(0, min(len(entries) - 1, self.path[-1] + (10 if key == "PGDN" else -10)))
        elif key in ("LEFT", "BTAB"):
            if len(self.path) > 2:
                self.path.pop()
            else:
                self._sideways(-1, len(levels[0]))
        elif key in ("RIGHT", "TAB"):
            if not (len(self.path) > 1 and self._enter(entries[self.path[-1]], run=False)):
                self._sideways(1, len(levels[0]))
        else:
            self.edit.handle(key)
        return None

    def _sideways(self, step: int, count: int) -> None:
        self.unfolded = self.unfolded or len(self.path) > 1
        self.path = [(self.path[0] + step) % count, *([0] if self.unfolded else [])]
        self.levels()  # a menu without lines does not unfold

    def _enter(self, menu: dict, run: bool = True):
        """Unfold a submenu, or return the menu if it opens something itself."""
        if self._children(menu):
            self.path.append(0)
            return None if run else True
        return menu if run else False

    def _typed(self, text: str) -> dict | None:
        if re.fullmatch(r"\d+(\.\d+)*", text):
            numbers = [int(part) - 1 for part in text.split(".")]
            # a single number counts in the open menu, 6.1 always counts from the bar
            old, path = self.path, [*self.path[:-1], *numbers] if len(numbers) == 1 else numbers
            self.path = list(path)
            levels = self.levels()
            if self.path != path:
                self.path = old
                self.app.say(tr("Keuze {text} bestaat niet.", text=text), "error")
                return None
            return self._enter(levels[-1][path[-1]])
        found = [menu for menu, label in self.app.menu_items() if matches(text, label)]
        if len(found) == 1:
            return found[0]
        self.app.goto(text)  # several menus, or a customer, an order and so on
        return None


class MenuScreen(Screen):
    """The main screen."""

    title = Text("Hoofdmenu")
    help = (Text("←→ kiest een menu op de balk, ↓ of Enter klapt het uit, → opent een submenu (►) en Esc "
                 "gaat een stap terug. Of typ het nummer en druk op Enter; 6.1.2 kiest in één keer menu "
                 "6, submenu 1, regel 2. Typ een woord om menu's, klanten, orders en meer te zoeken. F3 opent dit menu "
                 "ook boven elk ander scherm."))

    def __init__(self, app) -> None:
        super().__init__(app)
        self.pull = PullDown(app)

    @property
    def subtitle(self):
        return tr("Kies een menu:")

    def keys(self):
        return [("←→", tr("Menu")), ("↓", tr("Uitklappen")), ("Enter", tr("Kiezen")), ("Esc", tr("Terug")), ("^G", tr("Zoeken")),
                ("^Z", tr("Ander scherm")),
                *([("F10", tr("Openstaand werk"))] if summary(self.app.work) else []),
                *([("^Y", tr("Laatst geopend"))] if self.app.recent else []),
                ("F9", tr("Systeem")), ("^Q", tr("Afmelden"))]

    def prepare(self, height):
        if self.app.work_at is None:
            self.app.check_work()

    def resume(self):
        self.app.work_at = None

    def draw(self, term, top, height):
        columns = term.size[1]
        bottom = top + height - 1
        if height > 14:
            draw_logo(term, top + 5, height - 8, "dim")
        text = summary(self.app.work)
        if text and height > 8:
            late = any(group.get("overdue_count") for group in self.app.work.get("activities") or [])
            term.put(bottom - 1, 1, clip(text, columns - 2), "warn" if late else "bright")
        self.pull.draw(term, top, bottom)
        self.pull.draw_prompt(term, bottom, columns)

    def handle(self, key):
        if key == "F5":
            self.app.reload_menus()
            self.app.work_at = None
        elif key == "F9":
            self.app.system_menu()
        elif key == "F10":
            self.app.show_work()
        elif key == "F3":
            self.pull.fold()
        elif key in ("ESC", "F12"):
            if not self.pull.back() and len(self.app.desks) > 1:
                self.app.close_desk()
        else:
            menu = self.pull.handle(key)
            if menu:
                self.app.open_menu(menu)


class MenuDialog(Dialog):
    """The same menu, on top of the current screen."""

    def __init__(self, pull: PullDown) -> None:
        super().__init__()
        self.pull = pull

    def draw(self, term):
        rows, columns = term.size
        self.pull.draw(term, 0, rows - 2)
        for y in (rows - 2, rows - 1):
            term.fill(y, 0, columns)
        self.pull.draw_prompt(term, rows - 2, columns)
        term.put(rows - 1, 0, tr("←→ ↑↓=Bewegen  Enter=Kiezen  Esc=Terug  F3=Naar het hoofdmenu"), "key")

    def handle(self, key):
        if key == "F3":
            self.finish("home")
        elif key == "^G":
            self.finish("goto")
        elif key == "F12" or (key == "ESC" and (len(self.pull.path) <= 2 and not self.pull.edit.text)):
            self.finish(None)
        elif key == "ESC":
            self.pull.back()
        else:
            menu = self.pull.handle(key)
            if menu:
                self.finish(menu)
