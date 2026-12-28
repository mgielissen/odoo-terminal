"""Form screen: any Odoo form, including lines, buttons and wizards."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .. import arch, expr
from ..arch import (ButtonItem, ColumnsItem, FieldInfo, FieldItem, NotebookItem, TextItem, TitleItem)
from ..i18n import Text, tr
from ..record import CREATE, Invalid, Lines, Record
from ..rpc import OdooError, ServerError
from ..values import NUMERIC, InputError, clean, clip, html_to_text, leader, pad, width, wrap
from .clipboard import record_link, table
from .fieldedit import LINE_TYPES, FieldEditor, is_tags
from .fieldtools import field_actions, set_default, translate
from .grid import GridMixin
from .screen import Screen
from .terminal import LineEdit


@dataclass
class Cell:
    """An item with its place on the (scrolling) form."""

    kind: str
    item: Any
    y: int
    x: int
    w: int
    h: int = 1
    label: str = ""
    label_w: int = 0
    text: list[str] = field(default_factory=list)
    readonly: bool = False
    focus: bool = True


class FormScreen(FieldEditor, GridMixin, Screen):
    help = (Text("Typ direct in een veld; Enter of Tab bevestigt en gaat verder, Esc maakt de invoer "
                 "ongedaan. F4 zoekt op of toont keuzes, spatie zet een vinkje, Del maakt leeg, ^O opent "
                 "het gekoppelde record.\nPgUp/PgDn wisselt van tabblad. F9 toont alle opdrachten, ook om "
                 "het veld te vertalen of de waarde als standaard te bewaren. Ins "
                 "voegt een sectie of notitie toe.\n\nDATUMS: v=vandaag, +7=over een week, 25=de 25e, "
                 "2512=25 december.\nGETALLEN: u mag rekenen, bijvoorbeeld 12*1,21.\n\nREGELS: F6 voegt een "
                 "regel toe, Del verwijdert, ^O opent de details, ^P en ^V verplaatsen de regel omhoog "
                 "en omlaag. Enter in de laatste kolom van de laatste regel begint een nieuwe regel."))

    def __init__(self, app, model: str, record_id: int | None, *, action: dict | None = None, dialog: bool = False,
                 ids: list[int] | None = None, readonly: bool = False, list_root: arch.Node | None = None,
                 embedded: bool = False) -> None:
        super().__init__(app)
        self.model, self.dialog, self.embedded = model, dialog, embedded
        self.action = action or {}
        self.ids = ids or []
        self.locked = readonly
        self.context = dict(self.action.get("context") or {})
        self.toolbar: dict = {}
        views = {mode: view_id for view_id, mode in reversed(self.action.get("views") or [])}
        mode = "form" if list_root is None else "list"
        loaded = self.session.get_views(model, [[views.get(mode) or False, mode]], self.context)
        self.root = arch.parse(loaded["views"][mode]["arch"])
        self.toolbar = loaded["views"][mode].get("toolbar") or {}
        self.fields = arch.collect_fields(self.root, model, loaded["models"], self._load_views)
        self.metas = loaded["models"][model]["fields"]
        self._setup(arch.build_form(self.root, self.fields))
        self.record = self._make(record_id)
        self.can_create = self.root.flag("create", True) and self.context.get("create", True) is not False
        if record_id and not self.root.flag("edit", True):
            self.locked = True
        if self.settings:
            self.can_create = False
            self._open_page(self.context.get("module"))

    @property
    def settings(self) -> bool:
        return self.model == "res.config.settings"

    def _open_page(self, name: str | None) -> None:
        """Start on the tab of the module the menu belongs to."""
        for item in self.form.items:
            if isinstance(item, NotebookItem):
                self.focus = item
                index = next((i for i, page in enumerate(item.pages) if name and page.name == name), None)
                if index is not None:
                    self.pages[id(item)] = index

    def _setup(self, form: arch.Form) -> None:
        self.form = form
        self.focus: Any = None
        self.pages: dict[int, int] = {}
        self.grids: dict[int, dict] = {}
        self.scroll = 0
        self.cells: list[Cell] = []
        self.height = 20
        self.editing: LineEdit | None = None
        self.edit_at: tuple[Record, FieldInfo] | None = None
        self.status_item = FieldItem([], form.status.node, form.status) if form.status else None

    def _load_views(self, model: str, types: list[str], context: str | None) -> dict:
        refs = {k: v for k, v in arch.partial_context(context or "{}", {}).items() if str(k).endswith("_view_ref")}
        return self.session.get_views(model, [[False, kind] for kind in types], refs)

    def _make(self, record_id: int | None) -> Record:
        context = {k: v for k, v in self.context.items() if not k.startswith("search_default_")}
        record = Record(self.session, self.model, self.fields, id=record_id, context=context, warn=self._warn)
        return record.load() if record_id else record.load_new()

    def _warn(self, text: str) -> None:
        self.app.message(text, tr("Let op"))

    @property
    def title(self):
        name = clean(self.action.get("name") or self.root.get("string") or self.model)
        if self.dialog or self.settings:
            return name
        data = self.record.data
        own = data.get("display_name") or data.get("name")
        own = own if isinstance(own, str) else ""
        return f"{name}: {own or (tr('Nieuw') if not self.record.id else self.record.id)}".split("\n")[0]

    @property
    def subtitle(self):
        parts = []
        if len(self.ids) > 1 and self.record.id in self.ids:
            parts.append(tr("Record {number} van {total}", number=self.ids.index(self.record.id) + 1, total=len(self.ids)))
        if not self.record.id and not self.dialog and not self.settings:
            parts.append(tr("Nieuw record"))
        if self.record.dirty and not self.dialog:
            parts.append(tr("Gewijzigd, nog niet bewaard"))
        if self.locked:
            parts.append(tr("Alleen tonen"))
        return "  ".join(parts)

    def keys(self):
        if self.editing:
            return [("Enter", tr("Bevestigen")), ("Tab", tr("Volgend veld")), ("F4", tr("Opzoeken")), ("Esc", tr("Ongedaan")),
                    ("^U", tr("Leegmaken"))]
        grid = self._grid_item()
        main = self._main_button()
        keys = [("F2", clip(self.button_text(main, self.record.names()), 20) if main else tr("Opslaan"))]
        if main is None and self.dialog and self.form.footer:
            keys = []
        keys.append(("F4", tr("Opzoeken")))
        if self._line_target() is not None:
            keys.append(("F6", tr("Regel erbij")))
        if grid is not None:
            keys += [("Del", tr("Regel weg")), ("^O", tr("Detail"))]
        elif not self.dialog and not self.embedded and self.can_create:
            keys.append(("^N", tr("Nieuw")))
        if len(self.ids) > 1:
            keys.append(("F7/F8", tr("Vorige/Volgende")))
        keys.append(("F9", tr("Acties")))
        if self.form.has_chatter:
            keys.append(("F10", tr("Berichten")))
        if any(cell.kind == "tabs" for cell in self.cells):
            keys.append(("PgUp/PgDn", tr("Tabblad")))
        return [*keys, ("F5", tr("Verversen")), ("F3", tr("Menu")), ("F12", tr("Terug"))]

    def _hidden(self, item: Any, names: dict) -> bool:
        return any(expr.test(condition, names) for condition in item.hidden)

    def is_readonly(self, record: Record, info: FieldInfo, node: arch.Node | None = None) -> bool:
        if self.locked:
            return True
        value = node.get("readonly") if node is not None else None
        if value is not None:
            return expr.test(value, record.names())
        return record.readonly(info.name)

    def layout(self, columns: int) -> list[Cell]:
        names = self.record.names()
        cells: list[Cell] = []
        y = 0
        if self.status_item and not self._hidden_status(names):
            cells.append(Cell("status", self.status_item, y, 1, columns - 2,
                              focus=self._status_clickable()))
            y += 1
        buttons = [b for b in self.form.header if not self._hidden(b, names)]
        y = self._place_buttons(cells, buttons, y, columns, names)
        stats = [b for b in self.form.stats if not self._hidden(b, names)]
        y = self._place_buttons(cells, stats, y, columns, names)
        y = self._place(cells, self.form.items, y, 1, columns - 2, names)
        footer = [b for b in self.form.footer if not self._hidden(b, names)]
        if footer:
            self._place_buttons(cells, footer, y + 1, columns, names)
        return cells

    def _hidden_status(self, names: dict) -> bool:
        return any(expr.test(h, names) for h in arch._own_hidden(self.status_item.node))

    def _status_clickable(self) -> bool:
        info = self.form.status
        return bool(info.options.get("clickable")) and not self.is_readonly(self.record, info)

    def button_text(self, button: ButtonItem, names: dict) -> str:
        values = [self.text_value(self.record, self.fields[n.get("name")], n) for n in button.stat
                  if not expr.test(n.get("invisible"), names)]
        return f"{clean(button.label)}: {' / '.join(values)}" if values else clean(button.label)

    def _place_buttons(self, cells: list, buttons: list, y: int, columns: int, names: dict) -> int:
        x = 1
        for button in buttons:
            text = f"[ {self.button_text(button, names)} ]"
            size = min(width(text), columns - 2)
            if x > 1 and x + size > columns - 1:
                y, x = y + 1, 1
            cells.append(Cell("button", button, y, x, size, label=text))
            x += size + 1
        return y + 1 if buttons else y

    def _place(self, cells: list, items: list, y: int, x: int, w: int, names: dict) -> int:
        for item in items:
            if self._hidden(item, names):
                continue
            if isinstance(item, FieldItem):
                y = self._place_field(cells, item, y, x, w, names)
            elif isinstance(item, ColumnsItem):
                y = self._place_columns(cells, item, y, x, w, names)
            elif isinstance(item, NotebookItem):
                y = self._place_notebook(cells, item, y, x, w, names)
            elif isinstance(item, TitleItem):
                cells.append(Cell("title", item, y, x, w, label=clean(item.text), focus=False))
                y += 1
            elif isinstance(item, TextItem):
                if len(item.text.strip()) < 4:  # loose conjunctions and characters from the graphical layout
                    continue
                lines = wrap(item.text, max(10, w - 1))[:12]
                if any(line.strip() for line in lines):
                    cells.append(Cell("text", item, y, x, w, len(lines), text=lines, focus=False))
                    y += len(lines)
            elif isinstance(item, ButtonItem):
                text = f"[ {self.button_text(item, names)} ]"
                cells.append(Cell("button", item, y, x, min(width(text), w), label=text))
                y += 1
        return y

    def _place_columns(self, cells: list, item: ColumnsItem, y: int, x: int, w: int, names: dict) -> int:
        blocks = []
        for column in item.columns:
            probe: list[Cell] = []
            self._place(probe, column, 0, 0, w, names)
            if any(cell.kind != "title" for cell in probe):
                blocks.append(column)
        across = max(1, min(len(blocks), w // 38, 4))
        size = (w - 2 * (across - 1)) // across
        for start in range(0, len(blocks), across):
            bottom = y
            for offset, column in enumerate(blocks[start:start + across]):
                bottom = max(bottom, self._place(cells, column, y, x + offset * (size + 2), size, names))
            y = bottom
        return y

    def _place_notebook(self, cells: list, item: NotebookItem, y: int, x: int, w: int, names: dict) -> int:
        pages = [page for page in item.pages if not self._hidden(page, names)]
        if not pages:
            return y
        current = self._page(item, pages)
        labels = [clean(page.title) for page in pages]
        cells.append(Cell("tabs", item, y, x, w, text=labels, label=str(pages.index(current))))
        return self._place(cells, current.items, y + 1, x, w, names)

    def _page(self, item: NotebookItem, pages: list) -> Any:
        wanted = self.pages.get(id(item), 0)
        return next((p for p in pages if item.pages.index(p) >= wanted), pages[-1])

    def _place_field(self, cells: list, item: FieldItem, y: int, x: int, w: int, names: dict) -> int:
        info, record = item.info, self.record
        if item.grid:
            return self.place_grid(cells, item, y, x, w, names)
        label = clean(item.label(names)) + (" *" if record.required(info.name) and not self.is_readonly(record, info, item.node) else "")
        label_w = max(12, min(30, int(w * (0.47 if w < 60 else 0.3))))
        room = max(4, w - label_w - 2)
        readonly = self.is_readonly(record, info, item.node)
        value = record.data.get(info.name)
        if info.name == "tax_totals" and isinstance(value, dict):
            lines = self._totals(value)
            cells.append(Cell("totals", item, y, x, w, len(lines), text=lines, focus=False))
            return y + len(lines)
        if info.type in ("text", "html"):
            text = html_to_text(value) if info.type == "html" else str(value or "")
            lines = wrap(text, room) if text else [""]
            if len(lines) > 6:
                lines = [*lines[:5], tr("... (Enter toont alles)")]
            cells.append(Cell("field", item, y, x, w, len(lines), label, label_w, lines, readonly))
            return y + len(lines)
        text = self.text_value(record, info, item.node)
        if info.type == "properties":
            text = text or tr("(Enter)")
        cells.append(Cell("field", item, y, x, w, 1, label, label_w, [text], readonly))
        return y + 1

    def _totals(self, value: dict) -> list[str]:
        currency, money = value.get("currency_id"), self.app.locale.money
        rows = []
        for subtotal in value.get("subtotals") or []:
            rows.append((clean(subtotal.get("name", "")), subtotal.get("base_amount_currency")))
            rows += [(clean(group.get("group_name", "")), group.get("tax_amount_currency"))
                     for group in subtotal.get("tax_groups") or []]
        if value.get("cash_rounding_base_amount_currency"):
            rows.append((tr("Afronding"), value["cash_rounding_base_amount_currency"]))
        rows.append((tr("Totaal"), value.get("total_amount_currency")))
        texts = [(name, money(amount, currency)) for name, amount in rows]
        size = max(width(text) for _, text in texts)
        return [f"{name}: {pad(text, size, right=True)}" for name, text in texts]

    def prepare(self, height):
        self.height = height
        self.cells = self.layout(self.app.term.size[1])
        self._settle_focus()
        if self.record.id and not self.dialog and not self.embedded and not self.settings and self.record.parent is None:
            self.app.visited(self.model, self.record.id, self.title, self.action)

    def draw(self, term, top, height):
        columns = term.size[1]
        cell = self.focused
        total = max((c.y + c.h for c in self.cells), default=0)
        if cell:
            first, last = self.focus_span(cell)
            if last >= self.scroll + height:
                self.scroll = last - height + 1
            if first < self.scroll:
                self.scroll = first
            if first < height and last < height and first <= 2:
                self.scroll = 0
        self.scroll = max(0, min(self.scroll, max(0, total - height)))
        for item in self.cells:
            if item.y + item.h > self.scroll and item.y < self.scroll + height:
                self._draw_cell(term, item, top - self.scroll, top, top + height)
        if self.scroll + height < total:
            term.put(top + height - 1, columns - 2, "↓", "bright")
        if self.scroll:
            term.put(top, columns - 2, "↑", "bright")

    def _draw_cell(self, term, cell: Cell, shift: int, low: int, high: int) -> None:
        y, x = cell.y + shift, cell.x
        focused = cell is self.focused

        def put(row: int, column: int, text: str, style: str, limit: int | None = None) -> None:
            if low <= row < high:
                term.put(row, column, text, style, limit)
        if cell.kind == "button":
            put(y, x, cell.label, "cursor" if focused else "bright", cell.w)
        elif cell.kind == "title":
            put(y, x, cell.label, "head", cell.w)
        elif cell.kind == "text":
            for row, line in enumerate(cell.text):
                put(y + row, x, line, "warn" if cell.item.alert else "dim", cell.w)
        elif cell.kind == "totals":
            for row, line in enumerate(cell.text):
                put(y + row, x + max(0, cell.w - width(line) - 1), line,
                    "bright" if row == len(cell.text) - 1 else "value")
        elif cell.kind == "tabs":
            self._draw_tabs(put, cell, y, focused)
        elif cell.kind == "status":
            self._draw_status(put, cell, y, focused)
        elif cell.kind == "grid":
            self.draw_grid(term, cell, shift, low, high)
        else:
            self._draw_field(term, put, cell, y, focused, low <= y < high)

    def _draw_field(self, term, put, cell: Cell, y: int, focused: bool, visible: bool) -> None:
        info: FieldInfo = cell.item.info
        missing = info.name in getattr(self, "missing", ())
        put(y, cell.x, leader(cell.label, cell.label_w), "error" if missing else "text", cell.label_w + 1)
        x, room = cell.x + cell.label_w + 2, max(1, cell.w - cell.label_w - 2)
        size = {"date": 11, "datetime": 17, "integer": 12, "float": 16, "monetary": 18, "boolean": 3}.get(info.type, 60)
        size = min(room, size)
        if focused and self.editing and visible:
            self.editing.draw(term, y, x, min(room, max(size, 20)))
            return
        for row, line in enumerate(cell.text):
            if cell.readonly:
                put(y + row, x, pad(line, room) if focused else line, "edit" if focused else "value", room)
            else:
                put(y + row, x, pad(line, size), "edit" if focused else "field", size)
        if cell.item.suffix and room > size + width(cell.item.suffix):
            put(y, x + size + 1, cell.item.suffix, "dim")

    def _draw_tabs(self, put, cell: Cell, y: int, focused: bool) -> None:
        current = int(cell.label)
        start = 0
        while start < current and sum(width(t) + 3 for t in cell.text[start:current + 1]) > cell.w - 4:
            start += 1
        x = cell.x
        put(y, x, "─" * cell.w, "dim")
        if start:
            put(y, x, "«", "bright")
            x += 2
        for index in range(start, len(cell.text)):
            text = f" {cell.text[index]} "
            if x + width(text) > cell.x + cell.w - 2:
                put(y, cell.x + cell.w - 1, "»", "bright")
                break
            style = ("cursor" if focused else "input") if index == current else "text"
            put(y, x, text, style)
            x += width(text) + 1

    def _status_options(self) -> list[tuple[Any, str]]:
        info = self.form.status
        value = self.record.data.get(info.name)
        if info.type == "many2one":
            cache = self.__dict__.setdefault("_stages", {})
            domain = self.record.field_domain(info.name)
            key = repr(domain)
            if key not in cache:
                self.app._drawing, before = True, self.app._drawing  # this happens while drawing: no "busy" sign
                try:
                    cache[key] = [(row["id"], clean(row["display_name"])) for row in self.session.call(
                        info.meta["relation"], "search_read", domain, ["display_name"], limit=12)]
                except OdooError:
                    cache[key] = []
                finally:
                    self.app._drawing = before
            options = list(cache[key])
            if isinstance(value, dict) and value["id"] not in [o[0] for o in options]:
                options.append((value["id"], clean(value.get("display_name") or "")))
            return options
        shown = [s.strip() for s in (info.node.get("statusbar_visible") or "").split(",") if s.strip()]
        return [(key, clean(label)) for key, label in info.meta.get("selection") or []
                if not shown or key in shown or key == value]

    def _draw_status(self, put, cell: Cell, y: int, focused: bool) -> None:
        value = self.record.data.get(self.form.status.name)
        value = value.get("id") if isinstance(value, dict) else value
        options = self._status_options()
        x = cell.x
        put(y, x, tr("Status:"), "text")
        x += width(tr("Status:")) + 1
        total = sum(width(label) + 5 for _, label in options)
        # brackets around the current status: recognisable without colour too
        if total > cell.w - 8:  # does not fit: only the current status and its place
            place = next((i for i, o in enumerate(options) if o[0] == value), 0)
            options = options[max(0, place - 1):place + 2]
        for index, (key, label) in enumerate(options):
            if index:
                put(y, x, "> ", "dim")
                x += 2
            text = f"[{label}]" if key == value else f" {label} "
            put(y, x, text, "input" if key == value else "dim")
            x += width(text) + 1
        if focused:
            put(y, x, tr("<Enter=Wijzigen>"), "cursor")

    @property
    def focused(self) -> Cell | None:
        return next((cell for cell in self.cells if cell.item is self.focus and cell.focus), None)

    def _settle_focus(self) -> None:
        if self.focused is None:
            cells = [c for c in self.cells if c.focus]
            old = getattr(self, "_focus_y", None)
            if old is not None and cells:
                target = min(cells, key=lambda c: (abs(c.y - old), c.x))
            else:
                needed = () if self.record.id or self.dialog else self.record.missing()
                target = next((c for c in cells if c.kind == "field" and c.item.info.name in needed), None) or \
                    next((c for c in cells if c.kind == "field" and not c.readonly), None) or \
                    next((c for c in cells if c.kind == "grid"), None) or \
                    next((c for c in cells if self.dialog and c.kind == "button"), None) or \
                    next((c for c in cells if c.kind in ("field", "tabs")), None) or (cells[0] if cells else None)
            self.focus = target.item if target else None
        if self.focused:
            self._focus_y = self.focused.y

    def _step(self, step: int, *, inputs: bool = True) -> None:
        """Next or previous input position, in reading order."""
        cells = [c for c in self.cells if c.focus and (c.item is self.focus or not inputs or c.kind in ("grid", "button", "tabs")
                                                      or (c.kind == "field" and not c.readonly))]
        index = next((i for i, c in enumerate(cells) if c.item is self.focus), -1)
        if cells:
            self.move_to(cells[(index + step) % len(cells)], step)

    def move_to(self, cell: Cell, step: int = 1) -> None:
        self.focus = cell.item
        if cell.kind == "grid":
            self.enter_grid(cell.item, step)

    def _vertical(self, step: int) -> None:
        here = self.focused
        if here is None:
            return
        if step > 0:
            below = [c for c in self.cells if c.focus and c.y >= here.y + here.h]
            target = min(below, key=lambda c: (c.y, self._distance(c, here)), default=None)
            near = [c for c in below if self._overlap(c, here)]
            if near and target and min(c.y for c in near) - target.y <= 6:
                target = min(near, key=lambda c: (c.y, self._distance(c, here)))
        else:
            above = [c for c in self.cells if c.focus and c.y + c.h <= here.y]
            target = max(above, key=lambda c: (c.y, -self._distance(c, here)), default=None)
            near = [c for c in above if self._overlap(c, here)]
            if near and target and target.y - max(c.y for c in near) <= 6:
                target = max(near, key=lambda c: (c.y, -self._distance(c, here)))
        if target:
            self.move_to(target, step)
        elif step < 0:
            self.scroll = 0
        else:
            self.scroll += 1

    @staticmethod
    def _overlap(a: Cell, b: Cell) -> bool:
        return a.x < b.x + b.w and b.x < a.x + a.w

    @staticmethod
    def _distance(a: Cell, b: Cell) -> int:
        return abs(a.x - b.x)

    def _horizontal(self, step: int) -> None:
        here = self.focused
        row = [c for c in self.cells if c.focus and c.y <= here.y < c.y + c.h and (c.x - here.x) * step > 0]
        if row:
            self.move_to(min(row, key=lambda c: abs(c.x - here.x)))

    def handle(self, key):
        self.missing = ()
        if self.editing:
            self._handle_edit(key)
            return
        cell = self.focused
        if cell is not None and cell.kind == "grid" and self.handle_grid(cell, key):
            return
        if self._handle_global(key):
            return
        if cell is None:
            return
        if key in ("TAB", "BTAB"):
            self._step(1 if key == "TAB" else -1)
        elif key in ("DOWN", "UP"):
            self._vertical(1 if key == "DOWN" else -1)
        elif cell.kind == "tabs" and key in ("LEFT", "RIGHT"):
            self.turn_page(1 if key == "RIGHT" else -1, cell)
        elif key in ("LEFT", "RIGHT"):
            self._horizontal(1 if key == "RIGHT" else -1)
        elif cell.kind == "button":
            if key == "ENTER":
                self.press(cell.item.node)
        elif cell.kind == "status":
            if key in ("ENTER", "F4", " "):
                self._change_status()
        elif cell.kind == "tabs":
            if key == "ENTER":
                self._step(1)
        elif cell.kind == "field":
            self._handle_field(cell, key)

    def _handle_global(self, key: str) -> bool:
        if key == "F2":
            self.save_key()
        elif key == "F5":
            if not self.record.dirty or self.app.confirm(tr("Wijzigingen verwerpen en opnieuw laden?")):
                self.reload(discard=True)
        elif key == "F6" and self._line_target() is not None:
            self.focus = self._line_target()
            self.add_line(self.focus)
        elif key in ("F6", "^N") and not self.dialog and not self.embedded:
            self.new()
        elif key in ("F7", "F8"):
            self.browse(-1 if key == "F7" else 1)
        elif key == "F9":
            self.show_actions()
        elif key == "F10":
            self.open_chatter()
        elif key in ("PGUP", "PGDN"):
            tabs = [c for c in self.cells if c.kind == "tabs"]
            if tabs:
                self.turn_page(1 if key == "PGDN" else -1, tabs[0])
            else:
                for _ in range(8):
                    self._vertical(1 if key == "PGDN" else -1)
        else:
            return False
        return True

    def _line_target(self) -> FieldItem | None:
        """The lines F6 adds to: those with the focus, otherwise the first on the screen."""
        grid = self._grid_item()
        if grid is not None:
            return grid if self._can_add(grid) else None
        return next((c.item for c in self.cells if c.kind == "grid" and self._can_add(c.item)), None)

    def turn_page(self, step: int, cell: Cell) -> None:
        item, names = cell.item, self.record.names()
        pages = [p for p in item.pages if not self._hidden(p, names)]
        current = pages.index(self._page(item, pages))
        self.pages[id(item)] = item.pages.index(pages[(current + step) % len(pages)])
        self.focus = item

    def _handle_field(self, cell: Cell, key: str) -> None:
        info, record = cell.item.info, self.record
        if key == "^O":
            self.open_related(record, info)
        elif key == "ENTER" or key == "F4":
            if not cell.readonly and info.type in ("date", "datetime") and key == "F4":
                self.pick_date(record, info)
            elif not cell.readonly and info.type in ("integer", "float", "monetary", "char", "date", "datetime"):
                self.start_edit(record, info)
            elif not self.edit_special(record, info, readonly=cell.readonly):
                self.app.say(tr("Dit veld kan alleen in de browser worden gewijzigd."), "warn")
        elif key == " " and info.type == "boolean" and not cell.readonly:
            record.set(info.name, not record.data.get(info.name))
        elif key in ("DEL", "BACK") and not cell.readonly:
            if info.type != "boolean" and info.type not in NUMERIC and not isinstance(record.data.get(info.name), Lines):
                record.set(info.name, False)
            elif info.type in NUMERIC:
                record.set(info.name, 0)
        elif len(key) == 1 and key.isprintable():
            if cell.readonly:
                self.app.say(tr("Dit veld is alleen-lezen."), "warn")
            elif info.type in LINE_TYPES:
                self.start_edit(record, info, key)
            elif is_tags(info) or info.type in ("text", "html", "reference", "properties", "json", "binary"):
                self.edit_special(record, info, readonly=False)

    def start_edit(self, record: Record, info: FieldInfo, first: str = "") -> None:
        self.edit_at = (record, info)
        self.editing = LineEdit(first or self.initial_text(record, info), secret=info.secret,
                                select=not first and info.type in (*NUMERIC, "date", "datetime"))

    def stop_edit(self) -> None:
        self.editing = self.edit_at = None

    def commit(self) -> bool:
        """Process the input. After an error the field stays in edit mode."""
        if not self.editing:
            return True
        record, info = self.edit_at
        try:
            if self.accept_text(record, info, self.editing.text):
                self.stop_edit()
                return True
        except InputError as exc:
            self.app.say(str(exc), "error")
        return False

    def _handle_edit(self, key: str) -> None:
        cell = self.focused
        if key == "ESC" or key == "F12":
            self.stop_edit()
        elif key == "F4":
            record, info = self.edit_at
            text = self.editing.text
            self.stop_edit()
            if info.type == "many2one":
                self.choose_many2one(record, info, text)
            elif info.type == "selection":
                self.choose_selection(record, info)
            elif info.type in ("date", "datetime"):
                self.pick_date(record, info)
        elif key in ("ENTER", "TAB", "BTAB", "UP", "DOWN") or key.startswith("F") and len(key) > 1 or key in ("PGUP", "PGDN"):
            if not self.commit():
                return
            if cell is not None and cell.kind == "grid":
                self.after_cell(cell, key)
            elif key in ("ENTER", "TAB"):
                self.cells = self.layout(self.app.term.size[1])
                self._step(1)
            elif key == "BTAB":
                self._step(-1)
            else:
                self.handle(key)
        else:
            self.editing.handle(key)

    def _change_status(self) -> None:
        info = self.form.status
        value = self.record.data.get(info.name)
        current = value.get("id") if isinstance(value, dict) else value
        options = self._status_options()
        choice = self.app.choose(self.label_of_field(self.record, info), options, current)
        if choice is None or choice == current:
            return
        new = {"id": choice, "display_name": dict(options)[choice]} if info.type == "many2one" else choice
        self.record.set(info.name, new)
        self.save()

    def save_key(self) -> None:
        if self.locked:
            self.app.say(tr("Dit record wordt alleen getoond."), "warn")
        elif self.settings:
            self.apply_settings()
        elif self.dialog and self.form.footer:
            main = self._main_button()
            if main:
                self.press(main.node)
        elif self.save(tell=True) and (self.embedded or self.dialog):
            self._finish()

    def apply_settings(self) -> bool:
        """Settings only apply after 'execute'; the menu may have changed after that."""
        if not self.save():
            return False
        result = self.session.button(self.model, "execute", [[self.record.id]], self.context)
        self.session.forget_views()
        self.app.reload_menus()
        if isinstance(result, dict) and result.get("type") != "ir.actions.client":
            self.app.actions.run(result, self.context)
        else:
            self.record = self._make(None)
        self.app.say(tr("De instellingen zijn toegepast."), "good")
        return True

    def _main_button(self) -> ButtonItem | None:
        """The main button of a dialog: F2 presses it."""
        if not (self.dialog and self.form.footer):
            return None
        names = self.record.names()
        usable = [b for b in self.form.footer if not self._hidden(b, names) and b.node.get("special") != "cancel"]
        return next((b for b in usable if {"oe_highlight", "btn-primary"} & set((b.node.get("class") or "").split())), None)

    def save(self, tell: bool = False) -> bool:
        """Save. ``False`` if something is still missing."""
        if not self.commit():
            return False
        try:
            saved = self.record.save()
        except Invalid as exc:
            self.missing = self.record.missing()
            target = next((c for c in self.cells if isinstance(c.item, FieldItem) and c.item.info.name in self.missing), None)
            if target:
                self.focus = target.item
            self.app.say(str(exc), "error")
            return False
        if tell:
            self.app.say(tr("Opgeslagen.") if saved else tr("Er was niets gewijzigd."), "good")
        if saved and self.record.id not in self.ids:
            self.ids = [*self.ids, self.record.id] if self.ids else []
        return True

    def _finish(self) -> None:
        """Return the saved record to the screen that asked for it."""
        row = self.session.call(self.model, "read", [self.record.id], ["display_name"])[0]
        self.result = {"id": row["id"], "display_name": (row["display_name"] or "").split("\n")[0]}
        callback = self.on_close
        self.app.pop(force=True)
        if callback:
            callback()

    def reload(self, discard: bool = False) -> None:
        if self.record.dirty and not discard:
            return
        self.stop_edit()
        if self.record.id:
            self.record.load()
        else:
            self.record.load_new()
        self.__dict__.pop("_stages", None)

    def resume(self) -> None:
        if self.record.dirty:
            return
        try:
            if self.record.id and not self.settings:
                self.reload()
            elif not self.record.id:
                return
            else:
                self.record = self._make(None)
        except ServerError:
            if self in self.app.stack and self.app.screen is self:
                self.app.pop(force=True)
                self.app.say(tr("Dit record bestaat niet meer."), "warn")

    def can_close(self) -> bool:
        if self.editing and not self.commit():
            return False
        if not self.record.dirty or self.locked or (self.dialog and self.form.footer):
            return True
        choice = self.app.message(tr("Er zijn wijzigingen die nog niet zijn bewaard."), tr("Afsluiten"),
                                  [tr("Opslaan"), tr("Niet opslaan"), tr("Terug")])
        if choice == 0:
            saved = []
            self.app.guard(lambda: saved.append(self.apply_settings() if self.settings else self.save()))
            return bool(saved and saved[0])
        return choice == 1

    def new(self) -> None:
        if not self.can_create:
            self.app.say(tr("Hier kunt u geen nieuwe gegevens toevoegen."), "warn")
        elif self.can_close():
            self.record = self._make(None)
            self.locked = False
            self.focus, self._focus_y, self.scroll = None, None, 0
            self.pages.clear()
            self.grids.clear()

    def browse(self, step: int) -> None:
        if len(self.ids) < 2 or self.record.id not in self.ids:
            self.app.say(tr("Er is geen ander record om naar te bladeren."))
            return
        index = self.ids.index(self.record.id) + step
        if not 0 <= index < len(self.ids):
            self.app.say(tr("Dit is het laatste record.") if step > 0 else tr("Dit is het eerste record."))
        elif not self.record.dirty or self.save():
            self.record = self._make(self.ids[index])
            self.grids.clear()

    def press(self, node: arch.Node) -> None:
        special = node.get("special")
        if special == "cancel":
            if self.settings:
                self.app.pop(force=True)
            else:
                self.app.actions.close()
            return
        if special == "save":
            if self.save():
                self._finish() if self.embedded or self.dialog else None
            return
        if not self.locked and (self.record.dirty or not self.record.id) and not self.save():
            return
        self._execute(node, self.model, [self.record.id], self.record.names())

    def _execute(self, node: arch.Node, model: str, ids: list[int], names: dict) -> None:
        if self.app.actions.button(node, model, ids, self.context, names) and self.app.screen is self \
                and not self.app.status:
            button = clean(arch.button_label(node))
            self.app.say(tr("{button}: uitgevoerd.", button=button), "good")

    def show_actions(self) -> None:
        if not self.commit():
            return
        names, record = self.record.names(), self.record
        items: list[tuple[Any, str]] = []

        def section(title: str, entries: list) -> None:
            if entries:
                items.append((None, title))
                items.extend(entries)
        section(tr("Opdrachten"), [(("press", b.node), self.button_text(b, names)) for b in self.form.header + self.form.footer
                               if not self._hidden(b, names)])
        if self.settings:
            section(tr("Instellingen"), [(("settings",), tr("Opslaan en toepassen")), (("leave",), tr("Terug zonder opslaan"))])
        section(tr("Gekoppeld"), [(("press", b.node), self.button_text(b, names)) for b in self.form.stats
                              if not self._hidden(b, names)])
        section(tr("Regels"), self.line_actions())
        cell = self.focused
        if cell is not None and cell.kind == "field" and not self.settings:
            section(clean(cell.item.info.meta.get("string") or cell.item.info.name), field_actions(self, cell.item.info, cell.readonly))
        if record.id and not self.dialog:
            section(tr("Afdrukken"), [(("run", a), clean(a["name"])) for a in self.toolbar.get("print") or []])
            section(tr("Acties"), [(("run", a), clean(a["name"])) for a in self.toolbar.get("action") or []])
            general: list = [(("attachments",), tr("Bijlagen"))]
            if self.form.has_chatter:
                general.insert(0, (("chatter",), tr("Berichten en activiteiten")))
            if self.root.flag("duplicate", True) and self.can_create:
                general.append((("copy",), tr("Dupliceren")))
            if isinstance(record.data.get("active"), bool) or "active" in self.metas:
                general += [(("archive",), tr("Archiveren")), (("unarchive",), tr("Uit het archief halen"))]
            if self.root.flag("delete", True):
                general.append((("delete",), tr("Verwijderen")))
            general.append((("info",), tr("Gegevens over dit record")))
            section(tr("Algemeen"), general)
        choice = self.app.choose(tr("Acties"), items)
        if choice:
            self._run(choice)

    def _run(self, choice: tuple) -> None:
        kind, record = choice[0], self.record
        if kind == "press":
            self.press(choice[1])
            return
        if kind == "line":
            self.run_line_action(choice)
            return
        if kind == "add":
            self.focus = choice[1]
            self.add_line(choice[1], choice[2])
            return
        if kind == "settings":
            self.apply_settings()
            return
        if kind == "leave":
            self.app.pop(force=True)
            return
        if kind == "default":
            set_default(self, choice[1])
            return
        if (record.dirty or not record.id) and not self.save():
            return
        ids = [record.id]
        if kind == "run":
            self.app.actions.run(choice[1]["id"], {**self.context, "active_model": self.model,
                                                   "active_id": record.id, "active_ids": ids})
        elif kind == "translate":
            translate(self, choice[1])
        elif kind == "chatter":
            self.open_chatter()
        elif kind == "attachments":
            from .chatter import AttachmentsScreen
            self.app.push(AttachmentsScreen(self.app, self.model, record.id, self.title))
        elif kind == "copy":
            new = self.session.call(self.model, "copy", ids, context=record.context)
            self.record = self._make(new[0] if isinstance(new, list) else new)
            self.app.say(tr("Dit is de kopie."), "good")
        elif kind in ("archive", "unarchive"):
            result = self.session.button(self.model, f"action_{kind}", [ids], record.context)
            if result:
                self.app.actions.run(result, self.context)
            self.reload()
            self.app.say(tr("Gearchiveerd.") if kind == "archive" else tr("Uit het archief gehaald."), "good")
        elif kind == "delete":
            if self.app.confirm(tr("'{title}' definitief verwijderen?", title=self.title), tr("Verwijderen"), tr("Behouden")):
                self.session.call(self.model, "unlink", ids, context=record.context)
                self.app.pop(force=True)
                self.app.say(tr("Verwijderd."), "good")
        elif kind == "info":
            self._show_info()

    def _show_info(self) -> None:
        data = self.session.call(self.model, "get_metadata", [self.record.id])[0]
        locale = self.app.locale

        def who(value: Any) -> str:
            return clean(value[1]) if isinstance(value, (list, tuple)) else "-"
        creator, created = who(data.get("create_uid")), locale.datetime(data.get("create_date"))
        writer, written = who(data.get("write_uid")), locale.datetime(data.get("write_date"))
        self.app.message(f"Model: {self.model}\nID: {self.record.id}\nXML-id: {data.get('xmlid') or '-'}\n" +
                         tr("Aangemaakt door: {creator}, {created}", creator=creator, created=created) + "\n" +
                         tr("Gewijzigd door: {writer}, {written}", writer=writer, written=written),
                         tr("Gegevens over dit record"))

    def copies(self):
        cell, result = self.focused, []
        if cell is not None and cell.kind == "grid":
            lines, columns = self.grid_lines(cell.item).records, self.grid_columns(cell.item, self.record.names())
            state, line = self.grid_state(cell.item), self.current_line(cell.item)
            if line is not None and columns:
                column = columns[min(state["col"], len(columns) - 1)]
                result.append((f"{clean(column.label)}: {clip(clean(self._cell_text(line, column)), 40)}", self._cell_text(line, column)))
            if lines:
                result.append((tr("Tabel met {number} regels", number=len(lines)), table(
                    [[column.label for column in columns], *([self._cell_text(line, column) for column in columns] for line in lines)])))
        elif cell is not None and cell.kind == "field":
            info = cell.item.info
            text = self.text_value(self.record, info, cell.item.node)
            result.append((f"{clean(self.record.label(info.name))}: {clip(' '.join(clean(text).split()), 40)}", text))
        name = clean(self.record.data.get("display_name") or "")
        if name and all(text != name for _, text in result):
            result.append((tr("Naam: {name}", name=clip(name, 40)), name))
        if self.record.id:
            result.append((tr("Link naar dit record"), record_link(self.app, self.model, self.record.id)))
        return result

    def open_chatter(self) -> None:
        if not self.form.has_chatter:
            self.app.say(tr("Dit scherm heeft geen berichten."))
        elif not self.record.id:
            self.app.say(tr("Sla het record eerst op."), "warn")
        else:
            from .chatter import ChatterScreen
            self.app.push(ChatterScreen(self.app, self.model, self.record.id, self.title))


class LineScreen(FormScreen):
    """The details of one line; only saved together with the main record."""

    def __init__(self, app, owner: FormScreen, line: Record, before: tuple) -> None:
        Screen.__init__(self, app)
        self.model, self.dialog, self.embedded = line.model, False, True
        self.owner, self.before = owner, before
        self.action, self.ids, self.toolbar = {}, [], {}
        self.locked = owner.locked or owner.is_readonly(line.parent, line.lines.info)
        self.context = line.context
        sub = line.lines.info.sub
        self.root = sub.form_node or sub.list_node
        self.fields, self.metas = line.fields, sub.meta
        self._setup(arch.build_form(self.root, self.fields))
        self.form.has_chatter = False
        self.record = line
        self.can_create = False
        self.accepted = False

    @property
    def title(self):
        parent = self.record.parent
        if self.record not in self.record.lines.records:
            return tr("Regel")
        label, number = parent.label(self.record.lines.info.name), self.record.lines.records.index(self.record) + 1
        return tr("{label}: regel {number}", label=label, number=number)

    @property
    def subtitle(self):
        return tr("Alleen tonen") if self.locked else tr("Wordt bewaard samen met het hoofdscherm")

    def keys(self):
        if self.editing:
            return super().keys()
        return [("F2", "OK"), ("F4", tr("Opzoeken")), ("Tab", tr("Volgend veld")), ("F12", tr("Annuleren"))]

    def save_key(self):
        if not self.commit():
            return
        missing = self.record.missing()
        if missing and not self.locked:
            self.missing = missing
            self.app.say(tr("Verplicht:") + " " + ", ".join(self.record.missing_labels()), "error")
            return
        self.accepted = True
        self.app.pop(force=True)

    def save(self, tell=False):
        self.app.say(tr("Sluit eerst deze regel (F2) en bewaar het hoofdscherm."), "warn")
        return False

    def resume(self):
        pass

    def reload(self, discard=False):
        pass

    def show_actions(self):
        names = self.record.names()
        choice = self.app.choose(tr("Acties"), [(b.node, self.button_text(b, names)) for b in self.form.header + self.form.stats
                                            if not self._hidden(b, names)])
        if choice is not None:
            self.press(choice)

    def press(self, node):
        """A button on a line only works once everything has been saved."""
        owner, line, lines = self.owner, self.record, self.record.lines
        name = lines.info.name
        if not self.commit():
            return
        self.accepted = True
        self.app.pop(force=True, resume=False)
        # Saving gives new lines a number, may leave out empty ones and puts them in the order of the server
        lines.abandon()
        known = {other.id for other in lines.records if other.id}
        created = [op[1] for op in lines.ops if op[0] == CREATE and op[1] in {other.virtual for other in lines.records if not other.id}]
        if not owner.save():
            return
        saved = {other.id: other for other in owner.record.data[name].records}
        found = line.id
        if not found and line.virtual in created:  # Odoo makes them in the order in which they are sent
            new = sorted(saved.keys() - known)
            found = new[created.index(line.virtual)] if len(new) == len(created) else None
        if found in saved:
            owner._execute(node, saved[found].model, [found], saved[found].names())
        else:
            self.app.say(tr("De regel is na het bewaren niet teruggevonden; kies de opdracht opnieuw."), "warn")

    def can_close(self) -> bool:
        if self.editing:
            self.stop_edit()
        owner = self.record.parent
        if not self.accepted and not self.locked:
            if self.record.dirty and not self.app.confirm(tr("Wijzigingen in deze regel vergeten?")):
                return False
            owner.restore(self.before)
        return True


def edit_record(app, model: str, record_id: int | None, context: dict, title: str) -> dict | None:
    """Open a record in a separate screen and return it after saving."""
    screen = FormScreen(app, model, record_id, action={"name": title, "context": context}, embedded=True)
    return app.open(screen)
