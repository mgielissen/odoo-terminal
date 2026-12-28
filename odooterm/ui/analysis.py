"""Pivot table and charts in text."""

from __future__ import annotations

import csv
import io
from typing import Any, Callable

from .. import arch, expr
from ..i18n import Text, tr
from ..values import clean, clip, pad, width
from . import charts
from .clipboard import table
from .dialogs import Choice
from .screen import LiveScreen
from .search import SearchState

COUNT = "__count"
TOTAL = "__total"  #: key of the total column


def plain_cell(text: str) -> str:
    """Text that a spreadsheet does not take for a formula."""
    return f"'{text}" if text.lstrip().startswith(("=", "+", "-", "@")) else text


class AnalysisScreen(LiveScreen):
    help = (Text("F8 kiest de rijen, C de kolommen, M de getallen die worden opgeteld. Enter op een rij "
                 "toont de records erachter. G wisselt tussen tabel en grafiek, T kiest de soort grafiek, "
                 "^E exporteert naar CSV. R ververst vanzelf."))

    def __init__(self, app, action: dict, *, search: SearchState | None = None) -> None:
        super().__init__(app)
        self.action, self.model = action, action["res_model"]
        self.context = action.get("context") or {}
        self.search = search or SearchState(app, action)
        self.views = dict((mode, view_id) for view_id, mode in reversed(action["views"]))
        modes = [mode for _, mode in action["views"]]
        self.mode = next((m for m in modes if m in ("pivot", "graph")), "pivot")
        self.metas = dict(self.search.metas)
        self.rows_by: list[str] = []
        self.cols_by: list[str] = []
        self.measures = [COUNT]  #: figures next to each other; a chart shows the first one
        self.kind = ""  #: bars, columns, lines or pie; empty to choose by the data
        for mode in ("graph", "pivot"):
            if mode in self.views:
                self._read_view(mode)
        self._use_settings(self.context)
        if not self.rows_by:
            self.rows_by = [next((n for n in ("company_id", "user_id", "partner_id", "state", "create_date")
                                  if n in self.metas and self.metas[n].get("groupable")), "id")]
        self.default_rows, self.default_cols = self.rows_by, self.cols_by
        if self.search.group_by:
            self.rows_by = list(self.search.group_by)
        if self.search.extra_context:
            self._use_favorite()
        self.table: list[tuple[tuple, str, dict]] = []
        self.headers: list[Any] = []  #: the columns as (value, name) and TOTAL; each has a figure for every measure
        self.index = self.top = self.left = 0
        self.loaded = False

    def _read_view(self, mode: str) -> None:
        loaded = self.session.get_views(self.model, [[self.views[mode] or False, mode]], self.context, self.action.get("id") or None)
        self.metas.update(loaded["models"][self.model]["fields"])
        root = arch.parse(loaded["views"][mode]["arch"])
        rows, cols, measures = [], [], []
        for node in root.children:
            name = node.get("name")
            if node.tag != "field" or name not in self.metas or arch.always(node.get("invisible")):
                continue
            kind = node.get("type")
            group = f"{name}:{node.get('interval')}" if node.get("interval") else name
            if kind == "measure" or (mode == "graph" and kind is None and self._measurable(name)):
                measures.append(name)
            elif kind == "col":
                cols.append(group)
            elif kind == "row" or mode == "graph":
                rows.append(group)
        if mode == "graph":
            self.kind = {"line": "lines", "pie": "pie"}.get(root.get("type") or "", "")
            self.rows_by, self.cols_by = rows[:1], rows[1:2]
        elif rows or cols:
            self.rows_by, self.cols_by = rows or cols, cols if rows else []
        if measures:
            self.measures = list(dict.fromkeys(measures))

    def _use_settings(self, context: dict) -> None:
        """Settings of a report in a context, as Odoo saves them in a favourite."""
        graph = self.mode == "graph"
        chart, table = context.get("graph_measure"), list(context.get("pivot_measures") or [])
        wanted = [name for name in ([chart, *table] if graph else table or [chart]) if name]
        wanted = [name for name in wanted if name == COUNT or name in self.metas]
        if wanted and graph:
            self._first(wanted[0])
        elif wanted:
            self.measures = list(dict.fromkeys(wanted))
        if context.get("graph_mode"):
            self.kind = {"line": "lines", "pie": "pie"}.get(context["graph_mode"], "")
        if graph and context.get("graph_groupbys"):
            self.rows_by, self.cols_by = context["graph_groupbys"][:1], context["graph_groupbys"][1:2]
        elif not graph:
            self.rows_by = list(context.get("pivot_row_groupby") or self.rows_by)
            self.cols_by = list(context.get("pivot_column_groupby") or self.cols_by)

    @property
    def measure(self) -> str:
        """The figure in a chart."""
        return self.measures[0]

    def _first(self, measure: str) -> None:
        """Put a figure in the chart; the others in the table stay."""
        self.measures = [measure, *(name for name in self.measures[1:] if name != measure)]

    def _use_favorite(self) -> None:
        """Rows, columns, figure and chart of the favourite that was just chosen."""
        groups = self.search.group_by
        if self.mode == "graph" and groups:  # the first grouping on the axis, the second one splits it up
            self.rows_by, self.cols_by = groups[:1], groups[1:2]
        elif groups:
            self.rows_by, self.cols_by = list(groups), []
        else:
            self.rows_by, self.cols_by = self.default_rows, self.default_cols
        self._use_settings(self.search.extra_context)

    def _settings(self) -> dict:
        if self.mode == "graph":
            mode = {"lines": "line", "pie": "pie"}.get(self._kind(), "bar")
            return {"graph_measure": self.measure, "graph_mode": mode, "graph_groupbys": [*self.rows_by[:1], *self.cols_by[:1]]}
        return {"pivot_measures": self.measures, "pivot_row_groupby": self.rows_by, "pivot_column_groupby": self.cols_by}

    def _search(self) -> None:
        """The search window; its groupings are the rows of the table."""
        search = self.search
        before, used = search.group_by, {facet.name for facet in search.facets if facet.group == "favorite"}
        search.group_by, search.view_context = list(self.rows_by), self._settings()
        if not search.ask():
            search.group_by = before
            return
        favorites = {facet.name for facet in search.facets if facet.group == "favorite"}
        if favorites - used:
            self._use_favorite()
        elif used - favorites and not search.group_by:
            self.rows_by, self.cols_by = self.default_rows, self.default_cols
        elif search.group_by != self.rows_by:
            self.rows_by = list(search.group_by) or self.default_rows
        else:
            search.group_by = before
        self.index = self.top = self.left = 0
        self.reload()

    def _measurable(self, name: str) -> bool:
        meta = self.metas.get(name) or {}
        return meta.get("type") in ("integer", "float", "monetary") and bool(meta.get("aggregator")) and name != "id"

    @property
    def title(self):
        return self.action.get("name") or self.model

    @property
    def subtitle(self):
        rows = " > ".join(self.search.group_label(g) for g in self.rows_by)
        text = tr("{measure_label} per {rows}", measure_label=", ".join(map(self._measure_label, self.measures if self.mode == "pivot" else self.measures[:1])), rows=rows)
        if self.cols_by:
            column = self.search.group_label(self.cols_by[0])
            text += ", " + tr("kolommen: {column}", column=column)
        filters = "; ".join(f.label for f in self.search.facets)
        return text + ("   " + tr("Filter: {summary}", summary=filters) if filters else "")

    def keys(self):
        keys = [("Enter", tr("Records")), ("F7", tr("Filter")), ("F8", tr("Rijen")), ("C", tr("Kolommen")), ("M", tr("Meetwaarden") if self.mode == "pivot" else tr("Meetwaarde")),
                ("G", tr("Tabel") if self.mode == "graph" else tr("Grafiek")),
                *([("T", tr("Soort"))] if self.mode == "graph" else []), ("^E", tr("Export"))]
        if any(m in self.views for m in ("list", "kanban", "calendar")):
            keys.append(("F11", tr("Lijst")))
        return [*keys, ("F3", tr("Menu")), ("F12", tr("Terug"))]

    def _measure_label(self, measure: str) -> str:
        return tr("Aantal") if measure == COUNT else clean(self.metas[measure]["string"])

    def _aggregates(self) -> dict[str, str]:
        """For every figure what to ask from Odoo."""
        return {name: COUNT if name == COUNT else f"{name}:{self.metas[name].get('aggregator') or 'sum'}" for name in self.measures}

    def _groups(self, by: list[str], context: dict | None = None) -> list[dict]:
        kept = {k: v for k, v in self.context.items() if not k.startswith("search_default_")}
        return self.session.group(self.model, self.search.domain(), by, list(self._aggregates().values()), context={**(context or {}), **kept})

    @staticmethod
    def _label(value: Any, meta: dict) -> str:
        if value is False or value is None:
            return tr("Nee") if meta.get("type") == "boolean" else tr("Geen")
        if value is True:
            return tr("Ja")
        if isinstance(value, (list, tuple)):
            return clean(value[-1])
        if meta.get("selection"):
            return clean(dict(map(tuple, meta["selection"])).get(value, value))
        return clean(value)

    def _group_key(self, group: dict, by: str) -> tuple[Any, str]:
        """What a group stands for and its name; two customers can have the same name."""
        value = group[by]
        key = value[0] if isinstance(value, (list, tuple)) and value else value
        return key, self._label(value, self.metas.get(by.split(":")[0], {}))

    def reload(self) -> None:
        self.loaded = True
        rows = [self.search.group_spec(g) for g in self.rows_by]
        cols = [self.search.group_spec(g) for g in self.cols_by[:1]]
        aggregates = self._aggregates()
        headers: dict[tuple, None] = {}
        table: dict[tuple, dict] = {}

        def store(entry: dict, name: Any, group: dict) -> None:
            for measure, aggregate in aggregates.items():
                entry["values"][name, measure] = group.get(aggregate) or 0

        def add(by: list[str], column: str | None) -> None:
            # a chart also shows the months without records
            fill = {"fill_temporal": True} if self.mode == "graph" and len(by) == 1 and not column else None
            for group in self._groups([*by, *([column] if column else [])], fill):
                path = tuple(self._group_key(group, g) for g in by)
                entry = table.setdefault(path, {"values": {}, "domain": None})
                if column:
                    name = self._group_key(group, column)
                    headers.setdefault(name)
                    store(entry, name, group)
                else:
                    store(entry, TOTAL, group)
                    entry["domain"] = group.get("__extra_domain") or []
        for depth in range(1, len(rows) + 1):
            add(rows[:depth], None)
            if cols:
                add(rows[:depth], cols[0])
        total = {"values": {}, "domain": []}
        if cols:
            for group in self._groups(cols):
                name = self._group_key(group, cols[0])
                headers.setdefault(name)
                store(total, name, group)
            self._order_headers(headers, cols[0])
        everything = self._groups([])
        store(total, TOTAL, everything[0] if everything else {})
        self.headers = [*headers, TOTAL]
        ordered: list[tuple[tuple, str, dict]] = []

        def walk(prefix: tuple) -> None:
            for path, entry in table.items():
                if len(path) == len(prefix) + 1 and path[: len(prefix)] == prefix:
                    ordered.append((path, "  " * len(prefix) + path[-1][1], entry))
                    walk(path)
        walk(())
        self.table = [*ordered, ((), tr("Totaal"), total)]

    def _order_headers(self, headers: dict, column: str) -> None:
        """Put columns in the order in which Odoo returns them."""
        order = [self._group_key(group, column) for group in self._groups([column])]
        for name in sorted(headers, key=lambda n: order.index(n) if n in order else len(order)):
            headers[name] = headers.pop(name)

    def resume(self):
        self.reload()

    @staticmethod
    def _header(name: Any) -> str:
        return tr("Totaal") if name == TOTAL else name[1]

    def _format(self, value: Any, measure: str = "") -> str:
        if value is None:
            return ""
        measure = measure or self.measure
        meta = self.metas.get(measure, {"type": "integer"})
        if measure == COUNT or meta["type"] == "integer":
            return self.app.locale.number(value, 0)
        return self.app.locale.number(value, 2)

    def prepare(self, height):
        if not self.loaded:
            self.reload()

    def draw(self, term, top, height):
        columns = term.size[1]
        double = self.mode == "pivot" and len(self.measures) > 1 and bool(self.cols_by)
        room = height - 2 - double
        self.room = room
        self.index = max(0, min(self.index, len(self.table) - 1))
        self.top = max(0, min(max(self.index - room + 1, self.top), self.index))
        if self.mode == "graph":
            self._draw_graph(term, top, room, columns)
            return
        first = min(max([width(label) for _, label, _ in self.table] + [12]), columns // 2)
        figures = self._figures()
        labels = self._figure_labels()
        sizes = [max(width(labels[i]), max([width(self._format(e["values"].get(figure), figure[1])) for _, _, e in self.table] + [0]))
                 for i, figure in enumerate(figures)]
        sizes = [min(s, 18) for s in sizes]
        self.left = max(0, min(self.left, len(figures) - 1))
        if double:
            term.put(top, 1, pad("", first), "bright")
            top += 1
        term.put(top, 1, pad("", first), "head")
        shown, x = [], first + 2
        for index in range(self.left, len(figures)):
            if x + sizes[index] > columns - 1 and shown:
                term.put(top, columns - 1, "»", "bright")
                break
            term.put(top, x, pad(labels[index], sizes[index], right=True), "head")
            shown.append((index, x))
            x += sizes[index] + 2
        if double:  # the name of a column above its figures
            for header in self.headers:
                own = [(start, start + sizes[index]) for index, start in shown if figures[index][0] == header]
                if own:
                    term.put(top - 1, own[0][0], pad(clip(self._header(header), own[-1][1] - own[0][0]), own[-1][1] - own[0][0]), "bright")
        for number, (path, label, entry) in enumerate(self.table[self.top:self.top + room]):
            y = top + 1 + number
            current = self.top + number == self.index
            style = "cursor" if current else "bright" if len(path) <= 1 else "text"
            if current:
                term.fill(y, 1, x - 3, "cursor")
            term.put(y, 1, pad(label, first), style)
            for index, start in shown:
                figure = figures[index]
                term.put(y, start, pad(self._format(entry["values"].get(figure), figure[1]), sizes[index], right=True), style)
        if len(self.table) == 1:
            term.put(top + 3, 2, tr("Geen gegevens gevonden."), "warn")

    def _figures(self) -> list[tuple[Any, str]]:
        """The columns with numbers: a heading and a measure."""
        return [(header, measure) for header in self.headers for measure in self.measures]

    def _figure_labels(self) -> list[str]:
        """What is right above the numbers: the measures if there are several, otherwise the heading."""
        several = len(self.measures) > 1
        return [self._measure_label(measure) if several else self._header(header) for header, measure in self._figures()]

    def _kind(self) -> str:
        """The kind of chart; by default columns for a period and bars, with room for names, for the rest."""
        name = self.rows_by[0].split(":")[0]
        return self.kind or ("columns" if self.metas.get(name, {}).get("type") in ("date", "datetime") else "bars")

    def _points(self) -> list[int]:
        """The lines of the table in the chart; only bars have room for the subdivision."""
        return [i for i, (path, _, _) in enumerate(self.table[:-1]) if len(path) == 1 or self._kind() == "bars"]

    def _tick(self, value: float, step: float) -> str:
        return self.app.locale.number(value, 0 if step >= 1 else 2)

    def _draw_graph(self, term, top, room, columns):
        points = self._points()
        if not points:
            term.put(top + 3, 2, tr("Geen gegevens gevonden."), "warn")
            return
        place = max([i for i, point in enumerate(points) if point <= self.index] + [0])
        self.index = points[place]
        rows = [self.table[i] for i in points]
        series = [(self._header(h), [e["values"].get((h, self.measure)) or 0 for _, _, e in rows]) for h in self.headers if h != TOTAL]
        chart = charts.Chart([label for _, label, _ in rows], [e["values"].get((TOTAL, self.measure)) or 0 for _, _, e in rows],
                             self._format, self._tick, place, charts.merge(series, tr("Overige")))
        kind, note = self._kind(), ""
        if kind == "pie" and min(chart.values) < 0:
            kind, note = "bars", tr("Een taart kan geen negatieve waarden tonen.")
        if chart.series and (kind in ("lines", "columns") or kind == "bars" and chart.stacked):
            charts.legend(term, top, chart, charts.POINTS if kind == "lines" else charts.FILLS)
        if kind == "bars":
            self.top = max(0, min(max(place - room + 1, self.top), place))
            charts.bars(term, top + 1, room, chart, self.top, [len(path) == 1 for path, _, _ in rows])
        else:
            {"columns": charts.columns, "lines": charts.lines, "pie": charts.pie}[kind](term, top + 1, room, chart)
        x = term.put(top + room + 1, 1, f"{chart.labels[place].strip()}: {self._format(chart.values[place])}", "value") + 3
        term.put(top + room + 1, x, tr("Totaal: {total}", total=self._format(self.table[-1][2]["values"].get((TOTAL, self.measure)))), "bright")
        if note:
            term.put(top, 1, note, "warn")

    def _ask_kind(self) -> None:
        kind = self.app.choose(tr("Soort grafiek"), [("bars", tr("Staven")), ("columns", tr("Kolommen")),
                                                     ("lines", tr("Lijn")), ("pie", tr("Taart"))], self._kind())
        if kind:
            self.kind = kind

    def handle(self, key):
        if self.mode == "graph" and key in ("LEFT", "RIGHT"):
            key = "UP" if key == "LEFT" else "DOWN"
        if key in ("UP", "DOWN", "PGUP", "PGDN", "HOME", "END"):
            steps = {"UP": -1, "DOWN": 1, "PGUP": -self.room, "PGDN": self.room, "HOME": -10**6, "END": 10**6}
            lines = self._points() if self.mode == "graph" else list(range(len(self.table)))
            if lines:
                place = max([i for i, line in enumerate(lines) if line <= self.index] + [0])
                self.index = lines[max(0, min(len(lines) - 1, place + steps[key]))]
        elif key in ("LEFT", "RIGHT"):
            self.left = max(0, self.left + (1 if key == "RIGHT" else -1))
        elif key == "F5":
            self.refresh()
        elif key in ("F7", "/"):
            self._search()
        elif key == "F8":
            before, self.search.group_by = self.search.group_by, self.rows_by
            if self.search.ask_group():
                self.rows_by = self.search.group_by or self.rows_by[:1]
                self.reload()
            self.search.group_by = before
        elif key.lower() == "c":
            before, self.search.group_by = self.search.group_by, []
            if self.cols_by and self.app.choose(tr("Kolommen"), [("off", tr("Geen kolommen")), ("new", tr("Ander veld"))]) == "off":
                self.cols_by = []
                self.reload()
            elif self.search.ask_group():
                self.cols_by = self.search.group_by[:1]
                self.reload()
            self.search.group_by = before
        elif key.lower() == "r":
            self.choose_refresh()
        elif key.lower() == "m":
            options = [(COUNT, tr("Aantal")), *sorted(((n, clean(m["string"])) for n, m in self.metas.items() if self._measurable(n)),
                                                  key=lambda pair: pair[1].lower())]
            self._ask_measures(options)
        elif key.lower() == "g":
            self.mode = "pivot" if self.mode == "graph" else "graph"
            self.reload()
        elif key.lower() == "t" and self.mode == "graph":
            self._ask_kind()
        elif key == "^E":
            self.export()
        elif key == "F11":
            self._switch()
        elif key == "ENTER" and self.table:
            self.drill()

    def _ask_measures(self, options: list[tuple[str, str]]) -> None:
        """One figure for a chart, any number of them for the table."""
        if self.mode == "graph":
            choice = self.app.choose(tr("Meetwaarde"), options, self.measure)
            if choice:
                self._first(choice)
                self.reload()
            return
        marked = self.app.dialog(Choice(tr("Meetwaarden"), options, multi=True, marked=set(self.measures)))
        if marked:  # the order stays; new ones come after it
            self.measures = [name for name in self.measures if name in marked] + [name for name in marked if name not in self.measures]
            self.reload()

    def _switch(self) -> None:
        modes = [m for m in self.app.actions.other_views(self, self.mode) if m[0] not in ("pivot", "graph")]
        mode = modes[0][0] if len(modes) == 1 else self.app.choose(tr("Weergave"), modes)
        if mode:
            self.app.actions.switch(self, mode)

    def drill(self) -> None:
        from .list import ListScreen
        path, _, entry = self.table[self.index]
        action = {**self.action, "domain": expr.join(self.search.domain(), entry["domain"] or []),
                  "name": f"{self.title}: {path[-1][1] if path else tr('alles')}", "views": [
                      (self.views.get("list") or False, "list"), (self.views.get("form") or False, "form")],
                  "context": {k: v for k, v in self.context.items() if not k.startswith("search_default_") and k != "group_by"}}
        self.app.push(ListScreen(self.app, action))

    def _rows(self, text: Callable[[Any, str], str]) -> list[list[str]]:
        """The whole table with one line of headings, for a spreadsheet."""
        heads = [self._header(header) if len(self.measures) == 1 else self._measure_label(measure) if not self.cols_by else
                 f"{self._header(header)} / {self._measure_label(measure)}" for header, measure in self._figures()]
        return [["", *heads], *([label, *(text(entry["values"].get(figure), figure[1]) for figure in self._figures())]
                                for _, label, entry in self.table)]

    def copies(self):
        path, label, entry = self.table[self.index] if self.table else ((), "", {"values": {}})
        value = self._format(entry["values"].get((TOTAL, self.measure)))
        return [(tr("Tabel met {number} regels", number=len(self.table)), table(self._rows(self._format))),
                (f"{label.strip()}: {value}", value)] if self.table else []

    def export(self) -> None:
        buffer = io.StringIO()
        locale = self.app.locale
        writer = csv.writer(buffer, delimiter=";" if locale.decimal == "," else ",")
        heads, *rows = self._rows(lambda value, _: "" if value is None else locale.number(value, 2, group=False))
        writer.writerow([plain_cell(head) for head in heads])
        for label, *numbers in rows:
            writer.writerow([plain_cell(label), *numbers])
        self.app.actions.save_file(buffer.getvalue().encode("utf-8-sig"), f"{clean(self.title).lower().replace(' ', '_')}.csv")
