"""List screen with option codes per line, like on a classic terminal."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .. import arch, expr
from ..i18n import Text, tr
from ..record import _strip_context
from ..values import X2MANY, clean, clip, display, pad, width
from . import charts
from .clipboard import record_link, table
from .dialogs import Choice, Lookup
from .export import export
from .panel import SIDE, WIDE, Panel
from .screen import LiveScreen
from .search import SearchState

if TYPE_CHECKING:
    from .rowedit import RowEditor
from .terminal import Part

OPTIONS = {"2": "Wijzigen", "3": "Kopiëren", "4": "Verwijderen", "5": "Tonen", "X": "Markeren"}
DECORATIONS = [("danger", "danger"), ("warning", "warn"), ("success", "good"), ("info", "info"),
               ("primary", "info"), ("muted", "dim"), ("bf", "bright")]
GROUP_LIMIT = 80
GRAPH_FIELDS = ("kanban_dashboard_graph", "dashboard_graph_data")


def row_names(row: dict, metas: dict, base: dict) -> dict:
    """Record values in the shape view conditions expect."""
    names = dict(base)
    for name, value in row.items():
        kind = metas.get(name, {}).get("type")
        if kind == "many2one" and isinstance(value, dict):
            value = value.get("id") or False
        elif kind in X2MANY and isinstance(value, list):
            value = [item["id"] if isinstance(item, dict) else item for item in value]
        names[name] = value
    return names


def decoration(node: arch.Node, names: dict) -> str:
    for key, style in DECORATIONS:
        condition = node.get(f"decoration-{key}")
        if condition and expr.test(condition, names):
            return style
    return ""


def currency_of(meta: dict, node: Any, row: dict) -> int | None:
    options = expr.context(node.get("options")) if node is not None else {}
    name = options.get("currency_field") or meta.get("currency_field") or "currency_id"
    value = row.get(name)
    return value.get("id") if isinstance(value, dict) else value if isinstance(value, int) else None


def fit_columns(headers: list[str], samples: list[list[str]], fixed: list[bool], room: int,
                first: int = 0) -> tuple[list[tuple[int, int]], bool]:
    """Divide ``room`` positions. Returns ([(column, width)], is there more to the right)."""
    wanted, minimum = [], []
    for index, header in enumerate(headers):
        longest = min(max([width(row[index]) for row in samples] + [0]), 24 if fixed[index] else 60)
        size = max(longest, min(width(header), 20), 3)
        wanted.append(size)
        minimum.append(max(longest, min(width(header), 7), 3) if fixed[index] else min(size, 10 if index else 14))
    order = [0] + [i for i in range(1, len(headers)) if i > first] if headers else []
    chosen, used = [], 0
    for index in order:
        if chosen and used + minimum[index] + 1 > room:
            break
        chosen.append(index)
        used += minimum[index] + 1
    more = len(chosen) < len(order)
    sizes = {index: minimum[index] for index in chosen}
    spare = room - used
    while spare > 0:
        growing = [i for i in chosen if sizes[i] < wanted[i]]
        if not growing:
            break
        for index in growing:
            if spare <= 0:
                break
            sizes[index] += 1
            spare -= 1
    if chosen and sizes[chosen[0]] > room:
        sizes[chosen[0]] = room
    return [(index, sizes[index]) for index in chosen], more


@dataclass
class Row:
    kind: str  #: "record", "group" or "more"
    data: dict = field(default_factory=dict)
    level: int = 0
    domain: list = field(default_factory=list)
    label: str = ""
    count: int = 0
    open: bool = False
    path: tuple = ()
    offset: int = 0


class ListScreen(LiveScreen):
    board = False  #: draw the kanban view as cards in columns
    help = (Text("Typ een keuzecode voor een regel en druk op Enter: 2=Wijzigen 3=Kopiëren 4=Verwijderen "
                 "5=Tonen X=Markeren. Na een code springt de cursor naar de volgende regel, zo zet u er "
                 "snel meer. Enter zonder code opent de regel. E wijzigt de cellen in de lijst zelf; de regel wordt "
                 "bewaard zodra u hem verlaat.\n/ of F7 zoekt en filtert, F8 groepeert. "
                 "S of < en > gaat naar de kolomkoppen: ←→ kiest een kolom, Enter sorteert en nog eens "
                 "Enter draait de volgorde om.\n←→ schuift de kolommen, K kiest kolommen, ^E exporteert "
                 "naar Excel of CSV. P gaat naar het zoekpaneel en ^P en ^V verplaatsen de regel, in lijsten die dat "
                 "hebben. R ververst de lijst vanzelf. A markeert alles op het scherm, F2 wijzigt een veld in "
                 "alle gemarkeerde regels en F9 toont alle opdrachten ervoor."))

    def __init__(self, app, action: dict, *, dialog: bool = False, search: SearchState | None = None,
                 select: bool = False, multi: bool = False) -> None:
        super().__init__(app)
        self.action, self.dialog = action, dialog
        self.model = action["res_model"]
        self.context = action.get("context") or {}
        self.select, self.multi = select, multi
        self.search = search or SearchState(app, action)
        views = dict((mode, view_id) for view_id, mode in reversed(action.get("views") or [(False, "list")]))
        self.views = views
        self.mode = "kanban" if "kanban" in views and (self.board or "list" not in views) else "list"
        wanted = [[views[mode] or False, mode] for mode in ("list", "kanban") if mode in views] or [[False, "list"]]
        loaded = self.session.get_views(self.model, wanted, self.context, action.get("id") or None)
        self.metas = {**self.search.metas, **loaded["models"][self.model]["fields"]}
        self.root = arch.parse(loaded["views"][self.mode]["arch"])
        self.toolbar = loaded["views"][self.mode].get("toolbar") or {}
        models = {**loaded["models"], self.model: {"fields": self.metas}}
        self.fields = arch.collect_fields(self.root, self.model, models)
        self.columns = [c for c in arch.list_columns(self.root, self.metas, self.model)
                        if not expr.test(c.hidden, self.search.names())]
        if not self.columns:
            name = "display_name"
            meta = self.metas.get(name) or {"type": "char", "string": tr("Naam")}
            node = arch.parse('<field name="display_name"/>')
            self.columns = [arch.Column(name, meta["string"], meta, node)]
            self.fields[name] = arch.field_info(node, meta)
        dull = {"activity_ids"} if len(self.session.company_ids) > 1 else {"activity_ids", "company_id"}
        self.shown = [c.name + str(i) for i, c in enumerate(self.columns)
                      if not c.optional and not (c.name in dull and len(self.columns) > 3)]
        self.card_buttons: list[arch.ButtonItem] = []
        if "kanban" in loaded["views"]:
            kanban = arch.parse(loaded["views"]["kanban"]["arch"])
            self.card_buttons = arch.kanban_buttons(kanban)
            if self.mode == "kanban":
                self.kanban = kanban
        #: the small charts on the cards of a dashboard
        self.graph = next((n.get("name") for n in self.root.iter() if n.tag == "field" and n.get("name") in GRAPH_FIELDS
                           and n.get("name") in self.metas), "") if self.mode == "kanban" and not select else ""
        self.can_create = self.root.flag("create", True) and self.context.get("create", True) is not False
        self.can_delete = self.root.flag("delete", True) and self.context.get("delete", True) is not False
        self.can_edit = self.root.flag("edit", True) and self.context.get("edit", True) is not False
        #: the field with the order that the user can change
        self.handle_field = next((n.get("name") for n in self.root.iter() if n.tag == "field" and n.get("widget") == "handle"
                                  and n.get("name") in self.metas), "")
        #: Odoo decides per list whether several lines may be changed at once
        self.can_multi_edit = self.can_edit and not select and self.root.flag("multi_edit")
        self.panel = Panel(self.search) if self.search.search.panel else None
        self.on_panel = False  #: the cursor is in the search panel
        self.editor: RowEditor | None = None  #: the cells of a line are being changed
        self.heading: int | None = None  #: the column under the cursor while it is on the headings
        self.rows: list[Row] = []
        self.options: dict[int, str] = {}
        self.marked: dict[int, None] = {}
        self.index = self.top = self.left = 0
        self.offset = self.total = 0
        self.page = 0
        self.sums: dict[str, Any] = {}
        self.expanded: set[tuple] = set()
        self.loaded = False

    @property
    def title(self):
        return self.action.get("name") or self.action.get("display_name") or self.model

    @property
    def search_bar(self):
        return self.search.labels()

    @property
    def call_context(self) -> dict:
        return {**_strip_context(self.context), **self.search.extra_context, "bin_size": True}

    @property
    def order(self) -> str | None:
        return self.search.order or self.root.get("default_order") or None

    @property
    def orders(self) -> list[tuple[str, bool]]:
        """The order as (field, descending)."""
        parts = [part.split() for part in (self.order or "").split(",")]
        return [(part[0], "desc" in map(str.lower, part[1:])) for part in parts if part]

    @property
    def can_order(self) -> bool:
        """Whether lines can be moved up and down: only while the list is sorted by that order."""
        return bool(self.handle_field) and self.can_edit and not self.select and len(self.search.group_by) < 2 \
            and (not self.orders or self.orders[0][0] == self.handle_field)

    @property
    def can_edit_cells(self) -> bool:
        return not self.select and not self.board and self.mode == "list" and self.can_edit \
            and bool(self.root.get("editable") or self.can_multi_edit)

    @property
    def editing(self) -> bool:
        """On the headings and in the search panel Esc goes back to the lines instead of closing the list."""
        return self.heading is not None or self.on_panel or self.editor is not None

    @property
    def side(self) -> int:
        """Width of the search panel, which a small window only shows while it is used."""
        return SIDE if self.panel and (self.on_panel or self.app.term.size[1] >= WIDE) else 0

    def visible_columns(self) -> list[arch.Column]:
        return [c for i, c in enumerate(self.columns) if c.name + str(i) in self.shown] or self.columns[:1]

    def reload(self) -> None:
        self.rows, self.loaded = [], True
        domain = self.search.domain()
        if self.search.group_by:
            self._load_groups(domain, 0, (), self.rows)
            self.total = sum(row.count for row in self.rows if row.level == 0)
        else:
            result = self._read(domain, self.offset, max(1, self.page))
            if not result["records"] and self.offset:
                self.offset = max(0, (result["length"] - 1) // max(1, self.page) * max(1, self.page))
                result = self._read(domain, self.offset, max(1, self.page))
            self.total = result["length"]
            self.rows = [Row("record", record) for record in result["records"]]
        self.index = max(0, min(self.index, len(self.rows) - 1))
        self._load_sums(domain)

    def fetch(self) -> None:
        """Fetch the lines again and stay on the same record."""
        if self.side:
            self.panel.load(force=True)
        before = self.current.data.get("id") if self.current and self.current.kind == "record" else None
        self.reload()
        self.index = next((i for i, row in enumerate(self.rows) if before and row.kind == "record"
                           and row.data["id"] == before), self.index)

    def _read(self, domain: list, offset: int, limit: int) -> dict:
        return self.session.call(self.model, "web_search_read", domain, arch.spec(self.fields, self.search.names()),
                                 offset=offset, limit=limit, order=self.order, context=self.call_context)

    def _aggregates(self) -> list[str]:
        result = []
        for column in self.visible_columns():
            how = next((h for h in ("sum", "avg") if column.node.get(h)), None) or \
                (column.meta.get("aggregator") if self.search.group_by and column.numeric else None)
            if how in ("sum", "avg", "max", "min") and column.meta.get("store", True):
                result.append(f"{column.name}:{how}")
        return list(dict.fromkeys(result))

    def _load_sums(self, domain: list) -> None:
        self.sums = {}
        wanted = [a for a in self._aggregates()
                  if any(c.node.get("sum") or c.node.get("avg") for c in self.visible_columns() if c.name == a.split(":")[0])]
        if wanted and self.total > 0:
            rows = self.session.group(self.model, domain, [], wanted, context=self.call_context)
            if rows:
                self.sums = {key.split(":")[0]: value for key, value in rows[0].items() if ":" in key}

    def _load_groups(self, domain: list, level: int, path: tuple, target: list[Row]) -> None:
        group = self.search.group_spec(self.search.group_by[level])
        name = group.split(":")[0]
        rows = self.session.group(self.model, domain, [group],
                                  [*self._aggregates(), "__count"], context=self.call_context)
        for data in rows:
            value = data.get(group)
            label = self._group_label(name, value)
            here = (*path, str(value))
            row = Row("group", data, level, expr.join(domain, data.get("__extra_domain") or []), label,
                      data.get("__count", 0), here in self.expanded, here)
            target.append(row)
            if row.open:
                target += self._children(row)

    def _group_label(self, name: str, value: Any) -> str:
        meta = self.metas.get(name.split(".")[0], {})
        if value is False or value is None or value == "":
            return tr("Nee") if meta.get("type") == "boolean" else tr("Geen")
        if isinstance(value, (list, tuple)):
            return clean(value[-1])
        if arch.is_secret(name, meta.get("type", "")):
            return "********"
        if meta.get("type") == "boolean":
            return tr("Ja")
        return display(value, meta, self.app.locale) or clean(value)

    def _children(self, row: Row, offset: int = 0) -> list[Row]:
        children: list[Row] = []
        if row.level + 1 < len(self.search.group_by):
            self._load_groups(row.domain, row.level + 1, row.path, children)
            return children
        result = self._read(row.domain, offset, GROUP_LIMIT)
        children = [Row("record", record, row.level + 1, path=row.path) for record in result["records"]]
        rest = result["length"] - offset - len(children)
        if rest > 0:
            children.append(Row("more", level=row.level + 1, domain=row.domain, count=rest, path=row.path,
                                offset=offset + len(children)))
        return children

    def _toggle(self, row: Row) -> None:
        position = self.rows.index(row)
        if row.open:
            end = position + 1
            while end < len(self.rows) and self.rows[end].level > row.level:
                end += 1
            del self.rows[position + 1:end]
            self.expanded = {p for p in self.expanded if p[: len(row.path)] != row.path}
        else:
            self.expanded.add(row.path)
            self.rows[position + 1:position + 1] = self._children(row)
        row.open = not row.open

    def resume(self) -> None:
        if self.loaded and not self.editor:
            self.reload()

    def panel_keys(self) -> list[tuple[str, str]]:
        return [("↑↓", tr("Kiezen")), ("←→", tr("In-/uitklappen")), (tr("Spatie"), tr("Markeren")), ("Enter", tr("Toepassen")),
                ("Esc", tr("Terug naar de regels"))]

    def keys(self):
        if self.on_panel:
            return self.panel_keys()
        if self.heading is not None:
            return [("←→", tr("Kolom")), ("Enter", tr("Sorteren")), ("Esc", tr("Terug naar de regels"))]
        if self.editor:
            extra = [("F6", tr("Nieuwe regel"))] if self.editor.inline and self.can_create and not self.search.group_by else []
            return [("Enter", tr("Wijzigen")), ("Tab", tr("Volgend vak")), ("↑↓", tr("Andere regel")), ("F4", tr("Opzoeken")), *extra,
                    ("F2", tr("Opslaan")), ("Esc", tr("Klaar"))]
        if self.select:
            keys = [("Enter", tr("Kiezen")), ("F7", tr("Zoeken")), ("F8", tr("Groeperen")), ("F12", tr("Terug"))]
            return [(tr("Spatie"), tr("Markeren")), *keys] if self.multi else keys
        keys = [("Enter", tr("Openen")), ("F7", tr("Zoeken")), ("F8", tr("Groeperen")), ("F9", tr("Acties")), ("F5", tr("Verversen"))]
        if self.can_create:
            keys.insert(1, ("F6", tr("Nieuw")))
        if self.marked and self.can_multi_edit:
            keys.insert(1, ("F2", tr("Gemarkeerde wijzigen")))
        if self._other_modes():
            keys.append(("F11", tr("Weergave")))
        if self.can_edit_cells:
            keys.insert(2, ("E", tr("Cellen wijzigen")))
        if self.can_order:
            keys.insert(3, ("^P ^V", tr("Omhoog/omlaag")))
        if self.panel:
            keys.insert(3, ("P", tr("Zoekpaneel")))
        return [*keys, ("PgUp/PgDn", tr("Bladeren")), ("F3", tr("Menu")), ("F12", tr("Terug"))]

    def _cells(self, row: Row, columns: list[arch.Column]) -> list[str]:
        return [self._cell(row.data, column) for column in columns]

    def _cell(self, data: dict, column: arch.Column) -> str:
        condition = column.node.get("invisible")
        if condition and expr.test(condition, row_names(data, self.metas, self.search.names())):
            return ""
        value = data.get(column.name)
        if column.secret:
            return "********" if value else ""
        text = display(value, column.meta, self.app.locale, widget=column.widget,
                       currency=currency_of(column.meta, column.node, data), node=column.node)
        return "" if column.widget == "list_activity" and text == "(0)" else text

    def prepare(self, height):
        if self.side:
            self.panel.load()
        room = max(1, height - 3 - (1 if self._aggregates() else 0))
        if room != self.page or not self.loaded:
            self.page = room
            if not self.search.group_by or not self.loaded:
                self.offset = self.offset // room * room
                self.reload()

    def draw(self, term, top, height):
        if side := self.side:
            self.panel.draw(Part(term, 0, side - 1), top, height, self.on_panel)
            for y in range(top, top + height):
                term.put(y, side - 1, "│", "box")
            term = Part(term, side, term.size[1] - side)
        self.draw_rows(term, top, height)

    def draw_rows(self, term, top, height):
        columns = term.size[1]
        room = self.page
        fields = self.visible_columns()
        self.index = max(0, min(self.index, len(self.rows) - 1))
        self.top = max(0, min(max(self.index - room + 1, self.top), self.index))
        shown = self.rows[self.top:self.top + room]
        cells = {id(row): self.editor.texts(fields) if self.editor and row is self.editor.row else self._cells(row, fields)
                 for row in shown if row.kind == "record"}
        samples = list(cells.values())
        if self.sums:
            samples.append([self._sum_text(c) for c in fields])
        if self.editor:  # room to type
            samples.append(["x" * (10 if c.fixed else 18) if self.editor.editable(c) else "" for c in fields])
        for row in shown:
            if row.kind == "group":
                samples.append([""] + [self._group_sum(row, c) for c in fields[1:]])
        self.left = max(0, min(self.left, len(fields) - 1))
        arrows = self._arrows(fields)
        labels = [clean(c.label) + arrow for c, arrow in zip(fields, arrows)]

        def fit():
            return fit_columns(labels, samples or [[""] * len(fields)], [c.fixed for c in fields], columns - 7, self.left)
        focus = self.editor.column if self.editor else self.heading  # this column has to be on the screen
        if focus:
            self.left = min(self.left, focus - 1)
        sizes, more = fit()
        while focus and self.left < focus - 1 and focus not in dict(sizes):
            self.left += 1
            sizes, more = fit()
        if not self.select:
            term.put(top, 1, "  ".join(f"{k}={tr(v)}" for k, v in OPTIONS.items()), "dim")
        y = top + 1
        term.put(y, 1, tr("Opt") if not self.select else "", "head")
        x = 5
        for index, size in sizes:
            arrow = arrows[index]
            label = pad(clip(clean(fields[index].label), size - width(arrow)) + arrow, size, right=fields[index].numeric)
            term.put(y, x, label, "cursor" if index == self.heading else "head")
            x += size + 1
        if more:
            term.put(y, columns - 1, "»", "bright")
        for number, row in enumerate(shown):
            self._draw_row(term, y + 1 + number, row, self.top + number == self.index, fields, sizes, cells)
        if self.graph and room - len(shown) >= 9:
            self._draw_chart(term, y + 2 + len(shown), room - len(shown) - 1)
        if not self.rows and self.loaded:
            hint = " " + tr("F6 voegt het eerste toe.") if self.can_create and not self.select else ""
            term.put(y + 2, 5, tr("Geen gegevens gevonden.") + hint, "warn")
        bottom = top + height - 1
        if self.sums:
            x = 5
            term.put(bottom - 1, 1, tr("Tot"), "dim")
            for index, size in sizes:
                term.put(bottom - 1, x, pad(self._sum_text(fields[index]), size, right=True), "bright")
                x += size + 1
        self._draw_footer(term, bottom, columns)

    def _arrows(self, fields: list[arch.Column]) -> list[str]:
        """Per column the sign that shows the order of the list."""
        orders = self.orders[:1]
        return ["" if (c.name, True) not in orders and (c.name, False) not in orders else
                " ▼" if orders[0][1] else " ▲" for c in fields]

    def _draw_chart(self, term, y: int, height: int) -> None:
        """The chart on the card of the current line, below the list."""
        row = self.current
        data = json.loads(row.data.get(self.graph) or "[]") if row and row.kind == "record" else []
        if not data or not data[0].get("values") or data[0].get("is_sample_data"):
            return
        labels, values, line = charts.card_values(data[0])
        locale = self.app.locale
        digits = 0 if all(value == int(value) for value in values) else 2
        chart = charts.Chart([clean(label) for label in labels], values,
                             lambda value: locale.number(value, digits),
                             lambda value, step: locale.number(value, 0 if step >= 1 else 2))
        name = clean(row.data.get("display_name") or row.data.get("name") or "")
        key = clean(data[0].get("key") or "")
        term.put(y, 1, key if name in key else f"{name}: {key}", "title")
        (charts.lines if line else charts.columns)(term, y + 1, min(height - 1, 18), chart)

    def _draw_footer(self, term, y, columns):
        if self.search.group_by:
            groups = sum(1 for r in self.rows if r.kind == "group" and r.level == 0)
            text = tr("{total} records in {groups} groepen", total=self.total, groups=groups)
        elif self.total:
            pages = -(-self.total // max(1, self.page))
            page = self.offset // max(1, self.page) + 1
            first, last = self.offset + 1, min(self.total, self.offset + len(self.rows))
            text = tr("{first}-{last} van {total}", first=first, last=last, total=self.total) + "   " + \
                tr("Bladzijde {page} van {pages}", page=page, pages=pages)
            text += "" if last < self.total else "   " + tr("Einde")
        else:
            text = ""
        if self.marked:
            number = len(self.marked)
            text += "   " + tr("{number} gemarkeerd", number=number)
        if hidden := len(self.options.keys() - {row.data["id"] for row in self.rows if row.kind == "record"}):
            text += "   " + tr("{number} keuze(s) op andere bladzijden", number=hidden)
        term.put(y, columns - width(text) - 1, text, "dim")

    def _sum_text(self, column: arch.Column) -> str:
        value = self.sums.get(column.name)
        if value is None:
            return ""
        first = next((row.data for row in self.rows if row.kind == "record"), {})
        return display(value, column.meta, self.app.locale, widget=column.widget,
                       currency=currency_of(column.meta, column.node, first), node=column.node)

    def _group_sum(self, row: Row, column: arch.Column) -> str:
        value = next((v for k, v in row.data.items() if k.split(":")[0] == column.name and ":" in k
                      and k.split(":")[1] in ("sum", "avg", "max", "min")), None)
        if value is None or not column.numeric:
            return ""
        return display(value, {**column.meta, "type": "float"} if column.meta["type"] == "monetary" else column.meta,
                       self.app.locale, widget=column.widget, node=column.node)

    def _draw_row(self, term, y, row, current, fields, sizes, cells):
        columns = term.size[1]
        if row.kind != "record":
            style = "cursor" if current else "bright"
            if row.kind == "more":
                term.put(y, 5 + row.level * 2, tr("... nog {count} regels (Enter)", count=row.count), style)
                return
            text = f"{'  ' * row.level}{'-' if row.open else '+'} {row.label} ({row.count})"
            sums = [(index, size, self._group_sum(row, fields[index])) for index, size in sizes]
            starts, x = [], 5
            for index, size, value in sums:
                starts.append((x, size, value))
                x += size + 1
            room = next((x - 1 for x, _, value in starts[1:] if value), columns) - 5
            if current:
                term.fill(y, 5, columns - 6, "cursor")
            term.put(y, 5, clip(text, room), style)
            for x, size, value in starts[1:]:
                if value:
                    term.put(y, x, pad(value, size, right=True), style)
            return
        data = row.data
        option = self.options.get(data["id"]) or ("X" if data["id"] in self.marked else "")
        if not self.select or self.multi:
            term.put(y, 1, (option or "_").ljust(2, "_"), "input" if option else "field")
        names = row_names(data, self.metas, self.search.names())
        base = decoration(self.root, names) or "text"
        x = 5
        editor = self.editor if self.editor and row is self.editor.row else None
        if current and not editor:
            term.fill(y, x, sum(s + 1 for _, s in sizes) - 1, "cursor")
        for index, size in sizes:
            column = fields[index]
            here = editor is not None and index == editor.column
            if here and editor.typing:
                room = max(size, min(24, columns - x - 1)) if index == sizes[-1][0] else size
                editor.typing.draw(term, y, x, room)
                x += size + 1
                continue
            style = "cursor" if here or current and not editor else "field" if editor and editor.editable(column) else decoration(column.node, names) or base
            text = cells[id(row)][index]
            term.put(y, x, pad(("  " * row.level if index == 0 else "") + text, size, right=column.numeric), style)
            x += size + 1

    @property
    def current(self) -> Row | None:
        return self.rows[self.index] if 0 <= self.index < len(self.rows) else None

    def handle(self, key):
        if self.on_panel and self._handle_panel(key):
            return
        if self.editor and self.editor.handle(key):
            return
        row = self.current
        if self.heading is not None and self._handle_heading(key):
            return
        if key == "DOWN":
            if self.index + 1 < len(self.rows):
                self.index += 1
            elif not self.search.group_by and self.offset + len(self.rows) < self.total:
                self._page(1)
                self.index = 0
        elif key == "UP":
            if self.index:
                self.index -= 1
            elif self.offset:
                self._page(-1)
                self.index = len(self.rows) - 1
        elif key in ("PGDN", "PGUP"):
            self._page(1 if key == "PGDN" else -1)
        elif key == "HOME":
            self.index = 0
            if self.offset:
                self.offset = 0
                self.reload()
        elif key == "END":
            if not self.search.group_by and self.page and self.offset + len(self.rows) < self.total:
                self.offset = (self.total - 1) // self.page * self.page
                self.reload()
            self.index = len(self.rows) - 1
        elif key in ("LEFT", "RIGHT"):
            self.left = max(0, self.left + (1 if key == "RIGHT" else -1))
        elif key == "F5":
            self.refresh()
        elif key in ("F7", "/"):
            self._changed(self.search.ask())
        elif key == "F8":
            if self.search.ask_group():
                self.expanded.clear()
                self._changed(True)
        elif key.lower() == "s" or key in ("<", ">"):
            self._to_headings()
        elif key.lower() == "r" and not self.select:
            self.choose_refresh()
        elif key == "F2" and not self.select:
            self.edit_marked()
        elif key.lower() == "p" and self.panel:
            self.on_panel, self.heading = True, None
        elif key in ("^P", "^V") and not self.select:
            self._move_line(-1 if key == "^P" else 1)
        elif key.lower() == "e" and not self.select:
            self.start_editing()
        elif key.lower() == "k":
            self._choose_columns()
        elif key == "ENTER":
            self._enter(row)
        elif key in ("+", "-") and row and row.kind == "group":
            if row.open != (key == "+"):
                self._toggle(row)
        elif key == " " or key.upper() == "X":
            self._mark(row)
        elif key.lower() == "a":
            ids = [r.data["id"] for r in self.rows if r.kind == "record"]
            if all(i in self.marked for i in ids):
                self.marked = {}
            else:
                self.marked.update(dict.fromkeys(ids))
        elif self.select:
            return
        elif key in OPTIONS and row and row.kind == "record":
            self.options[row.data["id"]] = key
            self.index = min(self.index + 1, len(self.rows) - 1)
        elif key in ("BACK", "DEL", "_") and row and row.kind == "record":
            self.options.pop(row.data["id"], None)
            self.marked.pop(row.data["id"], None)
        elif key in ("F6", "^N"):
            self.new()
        elif key == "F9":
            self.show_actions()
        elif key == "F11":
            self._switch()
        elif key == "^E":
            self.export()
        elif len(key) == 1:
            self.app.say(tr("'{key}' is geen keuzecode. F1 geeft uitleg.", key=key), "warn")

    def start_editing(self) -> None:
        """Change the cells of the list itself."""
        from .rowedit import start
        if not self.can_edit_cells:
            self.app.say(tr("In deze lijst kunt u niet direct wijzigen; Enter opent de regel."), "warn")
            return
        self.options, self.heading = {}, None
        self.editor = start(self)

    def stop_editing(self) -> None:
        editor, self.editor = self.editor, None
        editor.drop()
        if editor.saved:  # the totals and the order may be different now
            self.fetch()

    def idle(self) -> None:
        if not self.editor:
            super().idle()

    def can_close(self) -> bool:
        return self.editor is None or self.editor.may_leave()

    def _handle_panel(self, key: str) -> bool:
        """Keys in the search panel; ``False`` if the key is meant for the list."""
        answer = self.panel.handle(key, self.page)
        if answer is None:
            return True
        self.on_panel = False
        if answer == "apply":
            self._changed(self.panel.apply())
        return answer != "other"

    def _changed(self, changed: bool) -> None:
        if changed:
            self.offset = self.index = self.top = 0
            self.marked, self.options = {}, {}
            self.heading = None
            self.reload()

    def _move_line(self, step: int) -> None:
        """Move the record one place up or down."""
        row, to = self.current, self.index + step
        if not self.can_order:
            self.app.say(tr("U kunt de volgorde hier niet wijzigen."), "warn")
            return
        other = self.rows[to] if 0 <= to < len(self.rows) else None
        if not row or row.kind != "record" or not other or other.kind != "record" or other.path != row.path:
            return
        field = self.handle_field
        places = [i for i, one in enumerate(self.rows) if one.kind == "record" and one.path == row.path]
        numbers = [self.rows[i].data.get(field) or 0 for i in places]
        down = (field, True) in self.orders
        ordered = sorted(set(numbers), reverse=down) == numbers
        self.rows[self.index], self.rows[to] = other, row
        # only number everything again when records have the same number
        ids = [self.rows[i].data["id"] for i in (sorted((self.index, to)) if ordered else places)]
        first = min(row.data.get(field) or 0, other.data.get(field) or 0) if ordered else min(numbers)
        self.index = to
        try:
            self.session.resequence(self.model, ids[::-1] if down else ids, field, first, self.call_context)
        finally:
            self.fetch()
        if self.index != to:
            self.app.say(tr("Deze lijst is eerst op iets anders gesorteerd; daarom blijft de volgorde hier gelijk."), "warn")

    def _page(self, step: int) -> None:
        if self.search.group_by:
            self.index = max(0, min(len(self.rows) - 1, self.index + step * self.page))
            return
        offset = self.offset + step * self.page
        if 0 <= offset < max(1, self.total):
            self.offset = offset
            self.reload()
        else:
            self.app.say(tr("Einde van de lijst.") if step > 0 else tr("Begin van de lijst."))

    def _mark(self, row: Row | None) -> None:
        if row is None or row.kind != "record" or (self.select and not self.multi):
            return
        if row.data["id"] in self.marked:
            del self.marked[row.data["id"]]
        else:
            self.marked[row.data["id"]] = None
            self.options.pop(row.data["id"], None)
        self.index = min(self.index + 1, len(self.rows) - 1)

    def _to_headings(self) -> None:
        """Move the cursor to the headings, on the column the list is sorted by."""
        fields = self.visible_columns()
        sortable = [i for i, c in enumerate(fields) if c.meta.get("sortable")]
        if not sortable:
            self.app.say(tr("Deze lijst kunt u niet sorteren."), "warn")
            return
        arrows = self._arrows(fields)
        self.heading = next((i for i in sortable if arrows[i]), sortable[0])

    def _handle_heading(self, key: str) -> bool:
        """Keys on the headings; any other key goes back to the lines and does its usual work."""
        if key in ("LEFT", "RIGHT", "<", ">"):
            fields = self.visible_columns()
            sortable = [i for i, c in enumerate(fields) if c.meta.get("sortable")]
            ahead = [i for i in sortable if i > self.heading] if key in ("RIGHT", ">") else \
                [i for i in reversed(sortable) if i < self.heading]
            self.heading = ahead[0] if ahead else self.heading
        elif key == "ENTER" or key.lower() == "s":
            self._sort(self.visible_columns()[self.heading].name)
        else:
            self.heading = None
            return key in ("ESC", "F12", "UP", "DOWN")
        return True

    def _sort(self, name: str) -> None:
        """Sort by a field, or turn the order around; like in the browser the earlier order comes second."""
        orders = self.orders
        down = not orders[0][1] if orders and orders[0][0] == name else False
        orders = [(name, down), *(order for order in orders if order[0] != name)]
        self.search.order = ", ".join(f"{field} {'desc' if down else 'asc'}" for field, down in orders)
        self.offset = self.index = 0
        self.reload()

    def edit_marked(self) -> None:
        """Change one field of all marked lines."""
        if not self.can_multi_edit:
            self.app.say(tr("Odoo staat in deze lijst niet toe dat u meer regels tegelijk wijzigt."), "warn")
        elif not self.marked:
            self.app.say(tr("Markeer eerst regels met de spatiebalk."), "warn")
        else:
            from .multiedit import MultiEdit
            ids = MultiEdit(self).run()
            if ids:
                # what no longer matches the search must not stay marked out of sight
                left = self.session.call(self.model, "search", expr.join(self.search.domain(), [["id", "in", list(self.marked)]]),
                                         context=self.call_context)
                self.marked = {i: None for i in self.marked if i in left}
                self.app.say(tr("{number} regel(s) gewijzigd.", number=len(ids)), "good")
                self.reload()

    def _choose_columns(self) -> None:
        items = [(c.name + str(i), clean(c.label)) for i, c in enumerate(self.columns)]
        chosen = self.app.dialog(Choice(tr("Velden op de kaarten") if self.board else tr("Kolommen"), items, multi=True, marked=set(self.shown)))
        if chosen:
            self.heading = None
            self.shown = chosen
            self.reload()

    def _enter(self, row: Row | None) -> None:
        if self.select:
            if self.multi and self.marked:
                self._pick(list(self.marked))
            elif row and row.kind == "record":
                self._pick([row.data["id"]])
            elif row:
                self._open_row(row)
            return
        if self.options:
            self._run_options()
        elif row:
            self._open_row(row)

    def _pick(self, ids: list[int]) -> None:
        self.result = [{"id": r["id"], "display_name": r["display_name"]}
                       for r in self.session.call(self.model, "read", ids, ["display_name"])]
        self.app.pop(force=True)

    def _open_row(self, row: Row) -> None:
        if row.kind == "group":
            self._toggle(row)
        elif row.kind == "more":
            position = self.rows.index(row)
            parent = Row("group", level=row.level - 1, domain=row.domain, path=row.path)
            self.rows[position:position + 1] = self._children(parent, row.offset)
        else:
            self.open_record(row.data["id"])

    def open_record(self, record_id: int, readonly: bool = False) -> None:
        target = self.root.get("action")
        if target and self.root.get("type") and not readonly:
            node = arch.parse('<button/>')
            node.attrs = {"name": target, "type": self.root.get("type")}
            self.app.actions.button(node, self.model, [record_id], self.context)
            return
        if self.mode == "kanban" and not self.root.flag("can_open", True) and self.card_buttons:
            self.show_actions()
            return
        from .form import FormScreen
        ids = [r.data["id"] for r in self.rows if r.kind == "record"]
        self.app.push(FormScreen(self.app, self.model, record_id, action=self._form_action(), ids=ids,
                                 readonly=readonly or not self.can_edit, list_root=self._editable_root()))

    def _editable_root(self) -> arch.Node | None:
        """For an editable list without a form of its own, the list serves as the form."""
        return self.root if self.root.get("editable") and "form" not in self.views else None

    def _form_action(self) -> dict:
        context = {k: v for k, v in self.context.items() if not k.startswith("search_default_")}
        return {**self.action, "context": context}

    def _new_context(self) -> dict:
        """Extra default values for a new record."""
        return {}

    def new(self) -> None:
        if not self.can_create:
            self.app.say(tr("In deze lijst kunt u geen nieuwe gegevens toevoegen."), "warn")
            return
        from .form import FormScreen
        action = self._form_action()
        action["context"] = {**action["context"], **self._new_context()}
        self.app.push(FormScreen(self.app, self.model, None, action=action, list_root=self._editable_root()))

    def _run_options(self) -> None:
        options, self.options = self.options, {}
        delete = [i for i, o in options.items() if o == "4"]
        copy = [i for i, o in options.items() if o == "3"]
        if copy and not (self.can_create and self.root.flag("duplicate", True)):
            self.app.say(tr("In deze lijst kunt u niets kopiëren."), "warn")
            copy = []
        view = [(i, o) for i, o in options.items() if o in "25"]
        if delete:
            self._delete(delete)
        for record_id in copy:
            self._copy(record_id)
        if copy or delete:
            self.reload()
        from .form import FormScreen
        for record_id, option in view:
            screen = FormScreen(self.app, self.model, record_id, action=self._form_action(),
                                readonly=option == "5" or not self.can_edit, list_root=self._editable_root())
            self.app.open(screen)
            if self not in self.app.stack:
                return

    def _copy(self, record_id: int) -> None:
        self.session.call(self.model, "copy", [record_id], context=self.call_context)
        self.app.say(tr("Gekopieerd."), "good")

    def _listing(self, ids: list[int]) -> str:
        """The names of records, also of those on another page."""
        rows = self.session.call(self.model, "read", ids[:8], ["display_name"], context=self.call_context)
        names = [clip(clean(row["display_name"]), 60) for row in rows]
        if len(ids) > len(names):
            names.append(tr("en nog {number}", number=len(ids) - len(names)))
        return "\n".join(names)

    def _delete(self, ids: list[int]) -> None:
        if not self.can_delete:
            self.app.say(tr("In deze lijst kunt u niets verwijderen."), "warn")
        elif ids and self.app.confirm(tr("{number} record(s) definitief verwijderen?", number=len(ids)) + "\n\n" + self._listing(ids),
                                      tr("Verwijderen"), tr("Behouden")):
            self.session.call(self.model, "unlink", ids, context=self.call_context)
            self.marked = {i: None for i in self.marked if i not in ids}
            self.app.say(tr("{number} verwijderd.", number=len(ids)), "good")

    def show_actions(self) -> None:
        row = self.current if self.current and self.current.kind == "record" else None
        ids = list(self.marked) or ([row.data["id"]] if row else [])
        names = row_names(row.data, self.metas, self.search.names()) if row else self.search.names()
        items: list[tuple[Any, str]] = []

        def section(title: str, entries: list) -> None:
            if entries:
                items.append((None, title))
                items.extend(entries)
        header = [n for n in self.root.children if n.tag == "header"]
        buttons = [(("button", n), arch.button_label(n)) for h in header for n in h.iter() if n.tag == "button"
                   and n.get("name") and not arch.always(n.get("invisible"))
                   and (ids or n.get("display") == "always")]
        section(tr("Opdrachten"), buttons)
        if row and not len(self.marked) > 1:
            own = [(("button", n), arch.button_label(n)) for n in self.root.children if n.tag == "button" and n.get("name")
                   and not expr.test(n.get("invisible"), names) and not arch.always(n.get("column_invisible"))]
            own += [(("button", item.node), clean(arch.card_label(item.node, names) or item.label)) for item in self.card_buttons
                    if not any(expr.test(h, names) for h in item.hidden)]
            section(tr("Voor deze regel"), own)
        if ids:
            section(tr("Afdrukken"), [(("print", a), clean(a["name"])) for a in self.toolbar.get("print") or []])
            section(tr("Acties"), [(("action", a), clean(a["name"])) for a in self.toolbar.get("action") or []])
        general: list = []
        if ids:
            if "active" in self.metas or "x_active" in self.metas:
                general += [(("archive",), tr("Archiveren")), (("unarchive",), tr("Uit het archief halen"))]
            if self.can_delete:
                general.append((("delete",), tr("Verwijderen")))
        general += [(("export",), tr("Exporteren")), (("import",), tr("Importeren")),
                    (("refresh",), tr("Automatisch verversen"))]
        general += [(("move",), tr("Verplaatsen naar")), (("columns",), tr("Velden op de kaarten"))] if self.board else \
            [(("sort",), tr("Sorteren")), (("columns",), tr("Kolommen kiezen"))]
        if self.marked and self.can_multi_edit:
            general.insert(0, (("multi",), tr("Gemarkeerde regels wijzigen")))
        section(tr("Algemeen"), general)
        number = len(ids)
        count = tr("{number} gemarkeerd", number=number) if self.marked else tr("huidige regel") if ids else tr("lijst")
        choice = self.app.choose(tr("Acties ({count})", count=count), items)
        if choice:
            self.run_action(choice, ids, names)

    def run_action(self, choice: tuple, ids: list[int], names: dict) -> None:
        kind = choice[0]
        if kind == "button":
            self.app.actions.button(choice[1], self.model, ids, self.context, names)
        elif kind in ("print", "action"):
            context = {**self.context, "active_model": self.model, "active_id": ids[0], "active_ids": ids}
            self.app.actions.run(choice[1]["id"], context)
        elif kind in ("archive", "unarchive"):
            result = self.session.button(self.model, f"action_{kind}", [ids], self.call_context)
            self.marked = {}
            if result:
                self.app.actions.run(result, self.context)
            self.reload()
        elif kind == "delete":
            self._delete(ids)
            self.reload()
        elif kind == "export":
            self.export()
        elif kind == "import":
            self.import_file()
        elif kind == "multi":
            self.edit_marked()
        elif kind == "refresh":
            self.choose_refresh()
        elif kind == "move":
            self.move()
        elif kind == "sort":
            self._to_headings()
        elif kind == "columns":
            self._choose_columns()

    def _other_modes(self) -> list[tuple[str, str]]:
        return self.app.actions.other_views(self, "list") if not self.select and not self.dialog else []

    def _switch(self) -> None:
        modes = self._other_modes()
        if not modes:
            self.app.say(tr("Er is geen andere weergave."))
            return
        mode = self.app.choose(tr("Weergave"), modes)
        if mode:
            self.app.actions.switch(self, mode)

    def export(self) -> None:
        """All (marked) records to a file, starting with the visible columns."""
        ids = list(self.marked)
        if not ids and self.search.order and not self.search.group_by:  # Odoo has its own order for a search
            ids = self.session.call(self.model, "search", self.search.domain(), order=self.order, context=self.call_context)
        name = clean(self.title).replace(" ", "_").lower() or "export"
        context = {key: value for key, value in self.call_context.items() if key != "bin_size"}
        export(self.app, self.model, self.search.domain(), [c.name for c in self.visible_columns()], ids=ids, context=context,
               group_by=[self.search.group_spec(group) for group in self.search.group_by], name=name)

    def copies(self):
        row, columns, result = self.current, self.visible_columns(), []
        if self.editor:
            column = columns[min(self.editor.column, len(columns) - 1)]
            text = self.editor.texts([column])[0]
            result.append((f"{clean(column.label)}: {clip(clean(text), 40)}", text))
        if row and row.kind == "record":
            cells = self._cells(row, columns)
            name = next((cell for cell in cells if cell), "")
            result += [(tr("Naam: {name}", name=clip(clean(name), 40)), name), (tr("Deze regel"), table([cells]))]
        rows = [r for r in self.rows if r.kind == "record"]
        if marked := [r for r in rows if r.data["id"] in self.marked]:
            rows = marked
        if rows:
            label = tr("{number} gemarkeerde regels", number=len(rows)) if marked else tr("Tabel met {number} regels", number=len(rows))
            result.append((label, table([[c.label for c in columns], *(self._cells(r, columns) for r in rows)])))
        if row and row.kind == "record":
            result.append((tr("Link naar dit record"), record_link(self.app, self.model, row.data["id"])))
        return result

    def import_file(self) -> None:
        from .dialogs import existing_file
        from .importer import ImportScreen
        path = self.app.ask(tr("Importeren"), tr("Excel- of CSV-bestand:"), check=existing_file)
        if path:
            context = {key: value for key, value in self.call_context.items() if key != "bin_size"}  # Odoo has to read the file
            self.app.push(ImportScreen(self.app, self.model, clean(self.title), path, context))


def select_records(app, model: str, domain: list, context: dict, title: str, *, multi: bool = False,
                   text: str = "") -> list[dict] | None:
    """Let the user choose records from a full list."""
    action = {"res_model": model, "name": title, "domain": domain, "context": context, "views": [(False, "list")]}
    screen = ListScreen(app, action, select=True, multi=multi)
    if text and screen.search.search.fields:
        screen.search.facets.append(screen.search.field_facet(screen.search.search.fields[0], text))
    return app.open(screen)


def lookup(app, model: str, domain: list, context: dict, title: str, *, text: str = "", create: bool = True,
           rows: list | None = None) -> dict | None | bool:
    """Search dialog for one record: a dict, ``False`` (clear) or ``None`` (back)."""
    def search(query: str) -> list:
        found = app.session.call(model, "name_search", query, domain, "ilike", 80, context=context)
        return [(row[0], (row[1] or "").split("\n")[0]) for row in found]
    answer = app.dialog(Lookup(title, search, text, create=create, rows=rows))
    if not answer:
        return None
    if answer[0] == "pick":
        return {"id": answer[1], "display_name": answer[2]}
    if answer[0] == "clear":
        return False
    if answer[0] == "more":
        chosen = select_records(app, model, domain, context, title, text=answer[1])
        return chosen[0] if chosen else None
    from .form import edit_record
    return edit_record(app, model, None, {**context, **({"default_name": answer[1]} if answer[1] else {})}, title)
