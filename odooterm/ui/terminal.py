"""Thin layer over curses: colour schemes, drawing and key names."""

from __future__ import annotations

import base64
import curses
import sys

from ..values import clean, clip, width

#: per scheme: style -> (256 colour, 8 colour, attribute[, 256 background[, 8 background]]); with 8 colours a
#: background for 256 colours only becomes reverse video
_G, _W, _C, _R, _Y, _B, _K = (curses.COLOR_GREEN, curses.COLOR_WHITE, curses.COLOR_CYAN, curses.COLOR_RED,
                              curses.COLOR_YELLOW, curses.COLOR_BLUE, curses.COLOR_BLACK)
N, B, U, V = curses.A_NORMAL, curses.A_BOLD, curses.A_UNDERLINE, curses.A_REVERSE
BLACK = 16


def _single(normal: int, bright: int, dim: int, base: int, bar: int, panel: int) -> dict:
    return {"text": (normal, base, N), "bright": (bright, base, B), "dim": (dim, base, N),
            "title": (bright, base, B), "head": (bright, base, B | U), "field": (bright, base, U), "searchhint": (dim, base, U),
            "value": (bright, base, N), "cursor": (normal, base, V), "input": (bright, base, V),
            "error": (bright, base, V | B), "danger": (bright, base, B | U), "warn": (bright, base, B), "good": (bright, base, B),
            "info": (bright, base, N), "key": (normal, base, N), "box": (normal, base, N),
            "edit": (bright, base, B | U, bar), "bar": (normal, base, N, bar), "barkey": (bright, base, B, bar),
            "barlow": (dim, base, N, panel), "panel": (normal, base, N, panel)}


def _on(full: int, basic: int, styles: dict[str, tuple]) -> dict:
    """Styles on a coloured background, except those that have their own."""
    return {style: (*look, full, basic) if len(look) == 3 else look for style, look in styles.items()}


THEMES: dict[str, dict] = {
    "green": _single(40, 120, 28, _G, 22, 233),
    "amber": _single(214, 222, 136, _Y, 58, 233),
    "white": _single(252, 231, 244, _W, 238, 234),
    "ibm": {"text": (40, _G, N), "bright": (231, _W, B), "dim": (28, _G, N), "title": (231, _W, B),
            "head": (231, _W, B | U), "field": (51, _C, U), "searchhint": (28, _G, U), "value": (51, _C, N), "cursor": (40, _G, V),
            "input": (231, _W, V), "error": (203, _R, B), "danger": (203, _R, N), "warn": (227, _Y, B), "good": (83, _G, B),
            "info": (51, _C, N), "key": (75, _B, N), "box": (75, _B, N),
            "edit": (231, _W, B | U, 24), "bar": (153, _C, N, 18), "barkey": (231, _C, B, 18),
            "barlow": (67, _C, N, 17), "panel": (40, _G, N, 17)},
    "mc": _on(19, _B, {
        "text": (252, _W, N), "bright": (231, _W, B), "dim": (110, _C, N), "title": (231, _W, B), "head": (227, _Y, B),
        "field": (87, _C, B | U), "searchhint": (110, _C, U), "value": (87, _C, B), "cursor": (BLACK, _K, N, 37, _C),
        "input": (231, _W, B, 30, _K), "error": (231, _W, B, 124, _R), "danger": (217, _R, B), "warn": (227, _Y, B),
        "good": (120, _G, B), "info": (87, _C, B), "key": (252, _W, N), "box": (252, _W, N),
        "edit": (BLACK, _K, N, 37, _C), "bar": (BLACK, _K, N, 37, _C), "barkey": (231, _W, B, BLACK, _K),
        "barlow": (238, _K, N, 37, _C), "panel": (252, _W, N)}),
}

#: the same for the dialogs of a scheme that gives them other colours and not just another background
RAISED: dict[str, dict] = {
    "mc": _on(251, _W, {
        "text": (BLACK, _K, N), "bright": (18, _B, N), "dim": (240, _K, N), "title": (18, _B, N), "head": (18, _B, U),
        "field": (18, _B, U), "searchhint": (240, _K, U), "value": (18, _B, N), "cursor": (BLACK, _K, N, 37, _C),
        "input": (231, _W, B, 30, _K), "error": (231, _W, B, 124, _R), "danger": (124, _R, N), "warn": (88, _R, N),
        "good": (22, _K, N), "info": (18, _B, N), "key": (18, _B, N), "box": (BLACK, _K, N),
        "edit": (BLACK, _K, N, 37, _C), "bar": (BLACK, _K, N, 37, _C), "barkey": (231, _W, B, BLACK, _K),
        "barlow": (238, _K, N, 37, _C), "panel": (BLACK, _K, N)}),
}

_NAMED = {
    curses.KEY_UP: "UP", curses.KEY_DOWN: "DOWN", curses.KEY_LEFT: "LEFT", curses.KEY_RIGHT: "RIGHT",
    curses.KEY_PPAGE: "PGUP", curses.KEY_NPAGE: "PGDN", curses.KEY_HOME: "HOME", curses.KEY_END: "END",
    curses.KEY_BTAB: "BTAB", curses.KEY_DC: "DEL", curses.KEY_IC: "INS", curses.KEY_BACKSPACE: "BACK",
    curses.KEY_ENTER: "ENTER", curses.KEY_RESIZE: "RESIZE", curses.KEY_LL: "END", curses.KEY_FIND: "HOME",
    curses.KEY_SELECT: "END", curses.KEY_MOUSE: "",
    **{curses.KEY_F0 + number: f"F{number}" for number in range(1, 25)},
}
_CONTROL = {"\n": "ENTER", "\r": "ENTER", "\t": "TAB", "\x7f": "BACK", "\x08": "BACK"}
#: replacements for function keys that a terminal window keeps to itself
ALIASES = {"^S": "F2", "^R": "F5", "^F": "F7", "^B": "F8", "^A": "F9", "^T": "F10", "^W": "F11"}
_ESCAPED = dict(zip("1234567890-=", [f"F{n}" for n in range(1, 13)]))


class Terminal:
    def __init__(self, window, theme: str = "green") -> None:
        self.window = window
        self.styles: dict[str, int] = {}
        self.raised: dict[str, int] = {}  #: the same styles on the background of a dialog
        self.panel = False  #: draw on the background of a dialog
        self.theme = theme
        window.keypad(True)
        curses.raw()  # Ctrl-S, Ctrl-Z and so on are ordinary keys
        curses.nonl()
        curses.set_escdelay(40)
        self.set_theme(theme)
        self.cursor: tuple[int, int] | None = None

    def set_theme(self, name: str) -> None:
        self.theme = name if name in THEMES or name == "mono" else "green"
        self.styles, self.raised = {}, {}
        colors = curses.has_colors() and self.theme != "mono"
        rich = colors and curses.COLORS >= 256
        #: the Linux console cannot combine colour with underline; an empty field would be invisible
        self.plain_fields = bool(colors and max(0, curses.tigetnum("ncv")) & 2)
        look = self.theme if colors else "white"
        scheme = THEMES[look]
        pairs: dict[tuple[int, int], int] = {}

        def pair(color: int, background: int) -> int:
            if (color, background) not in pairs:
                pairs[color, background] = len(pairs) + 1
                curses.init_pair(len(pairs), color, background)
            return curses.color_pair(pairs[color, background])
        raised = RAISED.get(look, scheme)
        for styles, looks, background in ((self.styles, scheme, BLACK), (self.raised, raised, scheme["panel"][3])):
            for style, (full, basic, attribute, *own) in looks.items():
                if rich:
                    styles[style] = pair(full, own[0] if own else background) | attribute
                elif colors and len(own) > 1:
                    styles[style] = pair(basic, own[1]) | attribute
                else:
                    if own and style != "panel":
                        attribute = (attribute | V) & ~U
                    styles[style] = (pair(basic, curses.COLOR_BLACK) if colors else 0) | attribute
        # a QR code has to be dark on light, whatever the colours of the screen are
        light = (pair(BLACK, 231) if rich else pair(curses.COLOR_BLACK, curses.COLOR_WHITE)) if curses.has_colors() else V
        self.styles["qr"] = self.raised["qr"] = light
        if not colors:
            self.styles["dim"] = self.raised["dim"] = curses.A_DIM
        self.window.bkgd(" ", self.styles["text"] if colors else curses.A_NORMAL)

    @property
    def size(self) -> tuple[int, int]:
        return self.window.getmaxyx()

    def put(self, y: int, x: int, text: str, style: str = "text", limit: int | None = None) -> int:
        """Draw text; returns the column after the text."""
        height, columns = self.size
        room = columns - x if limit is None else min(limit, columns - x)
        if not 0 <= y < height or x < 0 or room <= 0:
            return x
        text = clip(clean(text), room)
        if style == "field" and self.plain_fields:
            text = text.rstrip() + "_" * (len(text) - len(text.rstrip()))
        try:
            self.window.addstr(y, x, text, (self.raised if self.panel else self.styles).get(style, 0))
        except curses.error:
            pass  # curses cannot write the bottom right cell without scrolling
        return x + width(text)

    def fill(self, y: int, x: int, size: int, style: str = "text", char: str = " ") -> None:
        self.put(y, x, char * max(0, size), style)

    def box(self, y: int, x: int, height: int, size: int, title: str = "") -> None:
        for row in range(y, y + height):
            self.fill(row, x, size)
        self.put(y, x, "┌" + "─" * (size - 2) + "┐", "box")
        for row in range(y + 1, y + height - 1):
            self.put(row, x, "│", "box")
            self.put(row, x + size - 1, "│", "box")
        self.put(y + height - 1, x, "└" + "─" * (size - 2) + "┘", "box")
        if title:
            self.put(y, x + 2, f" {clip(clean(title), size - 6)} ", "title")

    def begin(self) -> None:
        self.window.erase()
        self.cursor, self.panel = None, False

    def end(self) -> None:
        try:
            curses.curs_set(1 if self.cursor else 0)
        except curses.error:
            pass
        if self.cursor:
            height, columns = self.size
            y, x = self.cursor
            self.window.move(min(y, height - 1), min(x, columns - 1))
        self.window.refresh()

    def key(self, timeout: int = -1) -> str:
        """Next key as a name (``F2``, ``ENTER``, ``^O``) or character; ``""`` on a timeout."""
        self.window.timeout(timeout)
        try:
            raw = self.window.get_wch()
        except curses.error:
            return ""
        except KeyboardInterrupt:
            return "^C"
        if isinstance(raw, int):
            return _NAMED.get(raw, "")
        if raw == "\x1b":
            return self._escape()
        if raw in _CONTROL:
            return _CONTROL[raw]
        if ord(raw) < 32:
            name = "^" + chr(ord(raw) + 64)
            return ALIASES.get(name, name)
        return raw

    def _escape(self) -> str:
        """Alt+digit counts as a function key, for terminals without F keys. Any other Alt key does nothing."""
        self.window.timeout(0)
        try:
            follow = self.window.get_wch()
        except curses.error:
            return "ESC"
        if isinstance(follow, str) and follow in _ESCAPED:
            return _ESCAPED[follow]
        if follow == "\x1b":
            return "ESC"
        try:
            while follow in ("[", "O") or isinstance(follow, str) and (follow.isdigit() or follow in ";?<"):
                follow = self.window.get_wch()  # the rest of a key that curses does not know
        except curses.error:
            pass
        return ""

    def bell(self) -> None:
        curses.beep()

    def clipboard(self, text: str) -> None:
        """Hand text to the clipboard of the terminal window (OSC 52), which also works over SSH."""
        sys.stdout.write(f"\x1b]52;c;{base64.b64encode(text.encode()).decode()}\x07")
        sys.stdout.flush()


class Part:
    """Some columns of the screen, to draw in as if they were the whole screen."""

    def __init__(self, term: Terminal, left: int, columns: int) -> None:
        self.term, self.left, self.columns = term, left, columns

    @property
    def size(self) -> tuple[int, int]:
        return self.term.size[0], self.columns

    @property
    def cursor(self) -> tuple[int, int] | None:
        return self.term.cursor

    @cursor.setter
    def cursor(self, place: tuple[int, int] | None) -> None:
        self.term.cursor = place and (place[0], place[1] + self.left)

    def put(self, y: int, x: int, text: str, style: str = "text", limit: int | None = None) -> int:
        room = self.columns - x
        if x < 0 or room <= 0:
            return x
        return self.term.put(y, x + self.left, text, style, room if limit is None else min(limit, room)) - self.left

    def fill(self, y: int, x: int, size: int, style: str = "text", char: str = " ") -> None:
        self.put(y, x, char * max(0, size), style)


class LineEdit:
    """One input line with a cursor, scrolling horizontally."""

    def __init__(self, text: str = "", *, secret: bool = False, select: bool = False) -> None:
        self.text = text
        self.position = len(text)
        self.secret = secret
        self.fresh = select  #: the first character replaces the existing text
        self.offset = 0

    def handle(self, key: str) -> bool:
        """Process a key; ``True`` if it was meant for the input line."""
        text, position = self.text, self.position
        if len(key) == 1:
            if self.fresh:
                text, position = "", 0
            self.text = text[:position] + key + text[position:]
            self.position = position + 1
        elif key == "BACK":
            if self.fresh:
                self.text, self.position = "", 0
            elif position:
                self.text, self.position = text[:position - 1] + text[position:], position - 1
        elif key == "DEL":
            if self.fresh:
                self.text, self.position = "", 0
            else:
                self.text = text[:position] + text[position + 1:]
        elif key == "LEFT":
            self.position = max(0, position - 1)
        elif key == "RIGHT":
            self.position = min(len(text), position + 1)
        elif key == "HOME":
            self.position = 0
        elif key == "END":
            self.position = len(text)
        elif key == "^U":
            self.text, self.position = "", 0
        else:
            return False
        self.fresh = False
        return True

    def draw(self, terminal: Terminal, y: int, x: int, size: int, style: str = "edit") -> None:
        shown = "*" * len(self.text) if self.secret else clean(self.text.replace("\n", "¶"))
        if self.position < self.offset:
            self.offset = self.position
        while self.offset < self.position and width(shown[self.offset:self.position]) >= size:
            self.offset += 1
        visible = clip(shown[self.offset:], size, mark=False)
        terminal.fill(y, x, size, style)
        terminal.put(y, x, visible, style, size)
        terminal.cursor = (y, x + width(shown[self.offset:self.position]))
