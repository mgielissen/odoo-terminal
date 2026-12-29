"""Calendar: a month or a week drawn as a grid, or as a list per day."""

from __future__ import annotations

import calendar
import datetime as dt
from dataclasses import dataclass

from .. import arch, expr
from ..i18n import month as month_name, Text, tr, weekday
from ..values import SERVER_DATE, clean, display, pad, width, wrap
from .dialogs import Calendar, Choice
from .screen import LiveScreen
from .search import SearchState


WHOLE = -1  #: cursor position above the hours, on the events without a time
DAY = 24 * 60
LIMIT = 1000  #: events to fetch at most


@dataclass
class Entry:
    """An event in local time."""

    event: dict
    begin: dt.datetime
    end: dt.datetime
    whole: bool  #: without a time of day
    ends: bool  #: the end is known, not assumed

    @property
    def first(self) -> dt.date:
        return self.begin.date()

    @property
    def last(self) -> dt.date:
        """The last day; an event until midnight does not touch the next day."""
        return (self.end if self.whole or self.end == self.begin else self.end - dt.timedelta(minutes=1)).date()

    @property
    def above(self) -> bool:
        """Belongs above the hours of a week."""
        return self.whole or self.end - self.begin >= dt.timedelta(days=1)

    def on(self, day: dt.date) -> bool:
        return self.first <= day <= self.last

    def minutes(self, day: dt.date) -> tuple[int, int]:
        """Begin and end on ``day``, in minutes since midnight."""
        midnight = dt.datetime.combine(day, dt.time())
        begin = max(0, int((self.begin - midnight).total_seconds() // 60))
        end = min(DAY, int((self.end - midnight).total_seconds() // 60))
        return begin, max(begin + 1, end)


def lanes(spans: list[tuple[int, int]]) -> list[int]:
    """The first free lane for every span (begin, end), sorted by begin; the end is not included."""
    free: list[int] = []
    result = []
    for begin, end in spans:
        lane = next((i for i, until in enumerate(free) if until <= begin), len(free))
        free[lane:lane + 1] = [end]
        result.append(lane)
    return result


class AgendaScreen(LiveScreen):
    help = Text("Pijlen kiezen een dag of tijd, Tab springt naar de volgende afspraak, PgUp/PgDn bladert een "
                "periode, V gaat naar vandaag, D kiest een datum, W wisselt tussen week en maand, L tussen "
                "kalender en lijst. P kiest van wie u de afspraken ziet. R ververst vanzelf.")

    def __init__(self, app, action: dict, *, search: SearchState | None = None) -> None:
        super().__init__(app)
        self.action, self.model = action, action["res_model"]
        self.context = action.get("context") or {}
        self.search = search or SearchState(app, action)
        self.views = dict((mode, view_id) for view_id, mode in reversed(action["views"]))
        loaded = self.session.get_views(self.model, [[self.views.get("calendar") or False, "calendar"]], self.context,
                                        action.get("id") or None)
        root = arch.parse(loaded["views"]["calendar"]["arch"])
        self.metas = {**self.search.metas, **loaded["models"][self.model]["fields"]}
        self.start = root.get("date_start") or "create_date"
        self.stop = root.get("date_stop") if root.get("date_stop") in self.metas else None
        self.all_day = root.get("all_day") if root.get("all_day") in self.metas else None
        self.fields = [n.get("name") for n in root.children if n.tag == "field" and n.get("name") in self.metas
                       and not arch.always(n.get("invisible")) and self.metas[n.get("name")]["type"] in
                       ("many2one", "char", "selection", "monetary", "float", "integer")][:3]
        self.delay = root.get("date_delay") if root.get("date_delay") in self.metas else None
        #: whose events to show: the field and the model in which Odoo keeps the choice of this user
        self.people = next((n for n in root.children if n.tag == "field" and n.get("write_model")
                            and self.metas.get(n.get("name"), {}).get("relation") in ("res.partner", "res.users")), None)
        self.own, self.everyone = True, False
        self.others: list[dict] = []  #: colleagues and calendars that were added, ticked or not
        #: Odoo 20 has calendars, of which the first one holds the user's own events
        self.calendars = next((n for n in root.children if n.tag == "field" and n.get("write_model") == "calendar.user"), None)
        self.primary: dict | None = None
        self.hidden_calendars: list[int] = []
        if self.people is not None and self.calendars is not None:  # there every visit starts without colleagues
            self.session.call(self.people.get("write_model"), "init_partner_filters", context=self.context)
        self.can_create = root.flag("create", True)
        self.week = root.get("mode") in ("week", "day", None)
        self.day = app.locale.today()
        initial = self.context.get("initial_date") or self.context.get("default_start_date")
        if isinstance(initial, str):
            self.day = dt.datetime.strptime(initial[:10], SERVER_DATE).date()
        self.grid = True  #: a drawn calendar instead of a list
        self.minute = 9 * 60  #: the time under the cursor in a week, or WHOLE
        self.step = 60  #: minutes per line in a week
        self.hour_top: int | None = None  #: first line shown in a week
        self.height = 24
        self.entries: list[Entry] = []
        self.missing = 0  #: events in this period that were not fetched
        self.lines: list[tuple[str, Entry | None, dt.date]] = []
        self.index = self.top = 0
        self.reload()

    @property
    def title(self):
        return self.action.get("name") or self.model

    def period(self) -> tuple[dt.date, dt.date]:
        if self.week:
            first = self.day - dt.timedelta(days=self.day.weekday())
            return first, first + dt.timedelta(days=7)
        first = self.day.replace(day=1)
        return first, first + dt.timedelta(days=calendar.monthrange(first.year, first.month)[1])

    def visible(self) -> tuple[dt.date, dt.date]:
        """The period to load; a month is drawn in whole weeks."""
        first, last = self.period()
        return first - dt.timedelta(days=first.weekday()), last + dt.timedelta(days=-last.weekday() % 7)

    @property
    def drawn(self) -> bool:
        """Draw the grid; a very small window always gets the list."""
        return self.grid and self.app.term.size[1] >= 60 and self.height >= 14

    @property
    def subtitle(self):
        first, last = self.period()
        year, number, _ = first.isocalendar()
        name = tr("Week {number}, {year}", number=number, year=year) if self.week else f"{month_name(first.month).capitalize()} {first.year}"
        if self.missing:
            name += "   " + tr("LET OP: {number} niet getoond, gebruik F7", number=self.missing)
        summary = self.search.summary()
        if self.people is not None:
            names = [self._me()[1]] if self.own else []
            names += [other["name"] for other in self.others if other["checked"]]
            name += "   " + (tr("Van iedereen") if self.everyone else tr("Van: {names}", names="; ".join(names) or tr("niemand")))
        return name + ("   " + tr("Filter: {summary}", summary=summary) if summary else "")

    def keys(self):
        return [("Enter", tr("Openen")), *([("F6", tr("Nieuw"))] if self.can_create else []), ("F7", tr("Zoeken")),
                ("PgUp/PgDn", tr("Periode")), ("V", tr("Vandaag")), ("D", tr("Datum")), ("W", tr("Maand") if self.week else tr("Week")),
                *([("P", tr("Personen"))] if self.people is not None else []), ("L", tr("Lijst") if self.grid else tr("Kalender")),
                ("F11", tr("Weergave")), ("F3", tr("Menu")), ("F12", tr("Terug"))]

    def _local(self, value: str) -> dt.datetime:
        if len(value) > 10:
            return self.app.locale.to_local(value).replace(tzinfo=None)
        return dt.datetime.strptime(value, SERVER_DATE)

    def _me(self) -> tuple[int, str]:
        info = self.session.info
        partner = self.metas[self.people.get("name")]["relation"] == "res.partner"
        return info["partner_id"] if partner else info["uid"], clean(info.get("name") or info.get("username") or "")

    def _load_filters(self, node: arch.Node, extra: tuple = ()) -> list[dict]:
        """The choices of this user for one field, made here or in the browser."""
        name, checked = node.get("write_field"), node.get("filter_field")
        rows = self.session.call(node.get("write_model"), "search_read", [["user_id", "=", self.session.uid]],
                                 [name, *([checked] if checked else []), *extra], context={"active_test": False})
        return [{**row, "key": (node.get("name"), row["id"]), "node": node, "value": row[name][0], "name": clean(row[name][1]),
                 "checked": bool(row.get(checked, True))} for row in rows if row[name]]

    def _load_others(self) -> None:
        self.others = [other for other in self._load_filters(self.people) if other["value"] != self._me()[0]]
        if self.calendars is None:
            return
        rows = self._load_filters(self.calendars, ("is_primary", "is_filter_active"))
        self.primary = next((row for row in rows if row["is_primary"]), None)
        self.own = self.primary["checked"] if self.primary else self.own
        self.others += [row for row in rows if row["is_filter_active"] and row is not self.primary]
        self.hidden_calendars = [row["value"] for row in rows if not row["checked"] or not row["is_filter_active"]]

    def _people_domain(self) -> list:
        """Like the browser: your own events and those of the colleagues you ticked."""
        if self.people is None:
            return []
        self._load_others()
        if self.everyone:
            return []
        field = self.people.get("name")
        ticked = [other for other in self.others if other["checked"]]
        chosen = [other["value"] for other in ticked if other["node"] is self.people]
        if self.calendars is None:
            return [[field, "in", [*([self._me()[0]] if self.own else []), *chosen]]]
        calendar_field = self.calendars.get("name")
        calendars = [other["value"] for other in ticked if other["node"] is self.calendars]
        domain = expr.join([[field, "in", chosen]], [[calendar_field, "in", [
            *([self.primary["value"]] if self.own and self.primary else []), *calendars]]], operator="|")
        if self.own:  # invitations, except in a calendar that is switched off
            mine = expr.join([[field, "in", [self._me()[0]]]], [[calendar_field, "not in", self.hidden_calendars]])
            domain = expr.join(domain, mine, operator="|")
        return domain

    def _tick(self, row: dict, checked: bool) -> None:
        node = row["node"]
        if row["checked"] is not checked and node.get("filter_field"):
            self.session.call(node.get("write_model"), "write", [row["id"]], {node.get("filter_field"): checked})

    def _choose_people(self) -> None:
        items = [("own", self._me()[1]), *((other["key"], other["name"]) for other in self.others), ("all", tr("Iedereen")),
                 ("add", tr("Collega toevoegen..."))]
        marked = {other["key"] for other in self.others if other["checked"]}
        marked |= ({"own"} if self.own else set()) | ({"all"} if self.everyone else set())
        answer = self.app.dialog(Choice(tr("Afspraken tonen van"), items, marked=marked,
                                        switches={value for value, _ in items} - {"add"}))
        if answer == "add":
            self._add_person()
        elif isinstance(answer, list):
            self.own, self.everyone = "own" in answer, "all" in answer
            if self.primary:
                self._tick(self.primary, self.own)
            for other in self.others:
                self._tick(other, other["key"] in answer)
        else:
            return
        self.reload()

    def _add_person(self) -> None:
        from .list import lookup
        node = self.people
        person = lookup(self.app, self.metas[node.get("name")]["relation"], [], {}, tr("Collega toevoegen"), create=False)
        if not person or person["id"] == self._me()[0]:
            return
        known = next((other for other in self.others if other["node"] is node and other["value"] == person["id"]), None)
        if known:
            self._tick(known, True)
        else:
            checked = {node.get("filter_field"): True} if node.get("filter_field") else {}
            self.session.call(node.get("write_model"), "create", {node.get("write_field"): person["id"], **checked})

    def reload(self) -> None:
        first, last = self.visible()
        window = self.search.range_domain(self.start, None, last)
        if self.stop:
            begin = self.search.range_domain(self.stop, first, None)
            window = expr.join(window, expr.join(begin, self.search.range_domain(self.start, first, None), operator="|"))
        else:
            window = expr.join(window, self.search.range_domain(self.start, first, None))
        names = list(dict.fromkeys(["display_name", self.start, *([self.stop] if self.stop else []),
                                    *([self.all_day] if self.all_day else []),
                                    *([self.delay] if self.delay else []), *self.fields]))
        spec = {n: {"fields": {"display_name": {}}} if self.metas.get(n, {}).get("type") == "many2one" else {} for n in names}
        context = {k: v for k, v in self.context.items() if not k.startswith(("search_default_", "default_"))}
        order = self.start if self.metas[self.start].get("sortable", True) else None
        found = self.session.call(self.model, "web_search_read", expr.join(expr.join(self.search.domain(), self._people_domain()), window), spec,
                                  limit=LIMIT, order=order, context=context)
        records = found["records"]
        self.missing = max(0, found["length"] - len(records))
        self.entries = sorted((self._entry(event) for event in records if event[self.start]),
                              key=lambda e: (e.begin.date(), not e.above, e.begin))
        self._list()

    def _entry(self, event: dict) -> Entry:
        begin = self._local(event[self.start])
        dates = len(event[self.start]) <= 10
        whole = bool(dates or self.all_day and event.get(self.all_day))
        ends = True
        if self.stop and event.get(self.stop):
            end = self._local(event[self.stop])
        elif self.delay and event.get(self.delay):
            end = begin + dt.timedelta(hours=event[self.delay])
        else:
            end, ends = begin if whole else begin + dt.timedelta(hours=1), False
        return Entry(event, begin, max(begin, end), whole, ends)

    def _list(self) -> None:
        """The lines of the list: a heading per day with its events."""
        self.lines = []
        day, last = self.period()
        today = self.app.locale.today()
        while day < last:
            mine = self._on(day)
            if mine or self.week or day == today:
                mark = "  <- " + tr("vandaag") if day == today else ""
                self.lines.append((f"{weekday(day.weekday())} {day.day} {month_name(day.month)}{mark}", None, day))
                self.lines += [(self._describe(entry, day), entry, day) for entry in mine]
            day += dt.timedelta(days=1)
        self.index = next((i for i, line in enumerate(self.lines) if line[1]), 0)

    def _on(self, day: dt.date) -> list[Entry]:
        return [entry for entry in self.entries if entry.on(day)]

    def _selected(self) -> list[Entry]:
        """The events under the cursor of the grid."""
        mine = self._on(self.day)
        if not self.week:
            return mine
        if self.minute == WHOLE:
            return [entry for entry in mine if entry.above]
        found = []
        for entry in mine:
            begin, end = entry.minutes(self.day)
            if not entry.above and begin < self.minute + self.step and end > self.minute:
                found.append(entry)
        return found

    def _describe(self, entry: Entry, day: dt.date) -> str:
        clock = pad(tr("hele dag"), 11) if entry.whole else entry.begin.strftime("%H:%M") if entry.first == day else "..."
        if not entry.whole and entry.ends:
            clock += "-" + (entry.end.strftime("%H:%M") if entry.last == day else "...")
        extra = [display(entry.event.get(n), self.metas[n], self.app.locale) for n in self.fields
                 if not arch.is_secret(n, self.metas[n]["type"])]
        name = clean(entry.event["display_name"])
        return f"{clock:<11} {name}  " + "  ".join(t for t in extra if t and t not in name)

    def fetch(self):
        index = self.index
        self.reload()
        self.index = min(index, max(0, len(self.lines) - 1))

    resume = fetch

    def prepare(self, height):
        self.height = height

    def draw(self, term, top, height):
        columns = term.size[1]
        if self.drawn:
            return self._draw_week(term, top, height) if self.week else self._draw_month(term, top, height)
        self.top = max(0, min(max(self.index - height + 1, self.top), max(0, self.index - 1)))
        for row, (text, entry, _) in enumerate(self.lines[self.top:self.top + height]):
            current = self.top + row == self.index
            if entry is None:
                term.put(top + row, 1, text, "cursor" if current else "bright")
            else:
                term.put(top + row, 3, pad(text, columns - 5), "cursor" if current else "text")

    def _rule(self, term, y: int, x: int, gutter: int, cell: int, cross: str, last: bool = False) -> None:
        term.put(y, x, "─" * gutter + (cross + "─" * (cell - 1)) * 7 + ("┘" if last else "┤"), "box")

    def _bars(self, first: dt.date, entries: list[Entry]) -> list[tuple[int, int, int, Entry]]:
        """Events of the week from ``first`` as (lane, first column, last column, event)."""
        spans = [(max(0, (e.first - first).days), min(6, ((e.last if e.above else e.first) - first).days))
                 for e in entries]
        return [(lane, *span, entry) for lane, span, entry in
                zip(lanes([(begin, end + 1) for begin, end in spans]), spans, entries)]

    def _bar(self, term, y: int, x: int, cell: int, first: dt.date, begin: int, end: int, entry: Entry) -> None:
        """A bar over one or more days; arrows show that it continues in another week."""
        size = (end - begin + 1) * cell - 1
        before, after = entry.first < first, entry.last > first + dt.timedelta(days=6)
        text = ("◄" if before else "") + clean(entry.event["display_name"])
        term.put(y, x + begin * cell + 1, pad(text, size - after) + ("►" if after else ""), "bar")

    def _details(self, term, y: int, height: int) -> None:
        """What is under the cursor, in full: the grid has little room for names."""
        columns = term.size[1]
        day, today = self.day, self.app.locale.today()
        head = f"{weekday(day.weekday())} {day.day} {month_name(day.month)}"
        if day == today:
            head += f" ({tr('vandaag')})"
        if self.week:
            head += "  " + (tr("hele dag") if self.minute == WHOLE else f"{self.minute // 60:02}:{self.minute % 60:02}")
        lines = [self._describe(entry, day) for entry in self._selected()]
        x = term.put(y, 1, head, "bright") + 2
        for row, text in enumerate(lines[:height]):
            hidden = len(lines) - height if row == height - 1 else 0
            more = f"  +{hidden}" if hidden > 0 else ""
            term.put(y + row, x, pad(text.rstrip(), max(0, columns - x - 1 - len(more))) + more, "text")

    def _draw_month(self, term, top: int, height: int) -> None:
        columns, today = term.size[1], self.app.locale.today()
        weeks = calendar.Calendar().monthdatescalendar(self.day.year, self.day.month)
        below = 1 if height < 20 else height // 6
        size = (height - 2 - below) // len(weeks)
        gutter, cell = 3, (columns - 4) // 7
        x = (columns - gutter - 7 * cell - 1) // 2
        inner, wide = cell - 1, cell > 14
        for column in range(7):
            name = weekday(column) if wide else tr("wk ma di wo do vr za zo").split()[column + 1]
            term.put(top, x + gutter + column * cell + 1, name.center(inner), "title")
        for row, week in enumerate(weeks):
            y = top + 1 + row * size
            self._rule(term, y, x, gutter, cell, "┼" if row else "┬")
            term.put(y, x, f"{week[0].isocalendar()[1]:>2}", "dim")
            # an event past midnight is drawn on its first day only
            entries = [e for e in self.entries if e.first <= week[6] and (e.last if e.above else e.first) >= week[0]]
            bars = self._bars(week[0], entries)
            for column, day in enumerate(week):
                left = x + gutter + column * cell
                current, inside = day == self.day, day.month == self.day.month
                for line in range(1, size):
                    term.put(y + line, left, "│", "box")
                    if current:
                        term.fill(y + line, left + 1, inner, "cursor")
                number = f"►{day.day}◄" if current else f"[{day.day}]" if day == today else f" {day.day} "
                term.put(y, left + 1, number, "cursor" if current else "title" if day == today else
                         "text" if inside else "dim")
                hidden = sum(lane >= size - 1 and begin <= column <= end for lane, begin, end, _ in bars)
                if hidden:
                    term.put(y, left + cell - len(f"+{hidden}"), f"+{hidden}", "warn")
            for line in range(1, size):
                term.put(y + line, x + gutter + 7 * cell, "│", "box")
            for lane, begin, end, entry in bars:
                if lane >= size - 1:
                    continue
                if entry.above:
                    self._bar(term, y + 1 + lane, x + gutter, cell, week[0], begin, end, entry)
                    continue
                clock = entry.begin.strftime("%H:%M ") if wide else ""
                style = "cursor" if entry.first == self.day else "text" if entry.first.month == self.day.month else "dim"
                term.put(y + 1 + lane, x + gutter + begin * cell + 1,
                         pad(clock + clean(entry.event["display_name"]), inner), style)
        bottom = top + 1 + len(weeks) * size
        self._rule(term, bottom, x, gutter, cell, "┴", last=True)
        self._details(term, bottom + 1, top + height - bottom - 1)

    def _draw_week(self, term, top: int, height: int) -> None:
        columns, today = term.size[1], self.app.locale.today()
        first, _ = self.period()
        days = [first + dt.timedelta(days=i) for i in range(7)]
        gutter, cell = 6, (columns - 7) // 7
        x = (columns - gutter - 7 * cell - 1) // 2
        inner, wide = cell - 1, cell > 14
        bars = self._bars(first, [e for e in self.entries if e.above])
        above = min(max([lane + 1 for lane, *_ in bars] + [int(self.minute == WHOLE)]), max(2, height // 6))
        below = 1 if height < 20 else height // 6
        rows = height - 3 - above - below
        self._scale(rows, days)
        rows = min(rows, DAY // self.step)

        for column, day in enumerate(days):
            left = x + gutter + column * cell
            name = weekday(column) if wide else tr("wk ma di wo do vr za zo").split()[column + 1]
            label = f"{name} [{day.day}]" if day == today else f"{name} {day.day}"
            term.put(top, left + 1, label.center(inner), "title" if day in (today, self.day) else "text")
            hidden = sum(lane >= above and begin <= column <= end for lane, begin, end, _ in bars)
            if hidden:
                term.put(top, left + cell - len(f"+{hidden}"), f"+{hidden}", "warn")
            for line in range(above):
                term.put(top + 1 + line, left, "│", "box")
                if day == self.day and self.minute == WHOLE:
                    term.fill(top + 1 + line, left + 1, inner, "cursor")
        for line in range(above):
            term.put(top + 1 + line, x + gutter + 7 * cell, "│", "box")
        for lane, begin, end, entry in bars:
            if lane < above:
                self._bar(term, top + 1 + lane, x + gutter, cell, first, begin, end, entry)
        if self.minute == WHOLE:
            self._mark(term, top + 1, x + gutter + (self.day - first).days * cell, cell)

        y = top + 1 + above
        self._rule(term, y, x, gutter, cell, "┼" if above else "┬")
        bottom = y + 1 + rows
        for row in range(rows):
            minute = (self.hour_top + row) * self.step
            if minute % 60 == 0:
                term.put(y + 1 + row, x, f"{minute // 60:02}:00", "dim")
            for column in range(8):
                term.put(y + 1 + row, x + gutter + column * cell, "│", "box")
        self._rule(term, bottom, x, gutter, cell, "┴", last=True)
        for column, day in enumerate(days):
            left = x + gutter + column * cell
            line = self.minute // self.step - self.hour_top if day == self.day and self.minute != WHOLE else None
            if line is not None:
                term.fill(y + 1 + line, left + 1, inner, "cursor")
            early, late = self._draw_day(term, y + 1, left + 1, rows, inner, day, line)
            if early:
                term.put(y, left + 2, f"▲{early}", "warn")
            if late:
                term.put(bottom, left + 2, f"▼{late}", "warn")
            if line is not None:
                self._mark(term, y + 1 + line, left, cell)
        self._details(term, bottom + 1, top + height - bottom - 1)

    def _mark(self, term, y: int, x: int, cell: int) -> None:
        """Arrows at the cursor; without colours an event looks the same as the cursor."""
        term.put(y, x, "►", "bright")
        term.put(y, x + cell, "◄", "bright")

    def _scale(self, rows: int, days: list[dt.date]) -> None:
        """Choose the minutes per line and scroll to the cursor; start at eight, or from six for early events."""
        step = 30 if rows >= 22 else 60
        if step != self.step:
            self.step, self.hour_top = step, None
        if self.minute != WHOLE:
            self.minute -= self.minute % step
        last = max(0, DAY // step - rows)
        if self.hour_top is None:
            begins = [e.minutes(day)[0] for day in days for e in self._on(day) if not e.above]
            self.hour_top = min([8 * 60, *(begin for begin in begins if begin >= 6 * 60)]) // step
        if self.minute != WHOLE:
            line = self.minute // step
            self.hour_top = max(line - rows + 1, min(line, self.hour_top))
        self.hour_top = max(0, min(last, self.hour_top))

    def _draw_day(self, term, y: int, x: int, rows: int, size: int, day: dt.date, line: int | None) -> tuple[int, int]:
        """The events of one day as blocks; returns how many are earlier and later than the visible hours."""
        entries = [e for e in self._on(day) if not e.above]
        spans = []
        for entry in entries:
            begin, end = entry.minutes(day)
            spans.append((begin // self.step - self.hour_top, -(-end // self.step) - self.hour_top))
        order = sorted(range(len(spans)), key=lambda i: (spans[i][0], -spans[i][1]))
        spans, entries = [spans[i] for i in order], [entries[i] for i in order]
        groups: list[list[int]] = []  # events that overlap share the width
        until = None
        for i, (begin, end) in enumerate(spans):
            if until is None or begin >= until:
                groups.append([])
                until = end
            groups[-1].append(i)
            until = max(until, end)
        for group in groups:
            places = lanes([spans[i] for i in group])
            count = max(places) + 1
            shown = min(count, max(1, (size + 1) // 5))
            part = (size + 1) // shown
            hidden = [spans[i][0] for i, lane in zip(group, places) if lane >= shown - (count > shown)]
            for i, lane in zip(group, places):
                if count > shown > 1 and lane >= shown - 1 or lane >= shown:
                    continue
                begin, end = spans[i]
                room = part - 1 if lane < shown - 1 else size - lane * part
                clock = entries[i].begin.strftime("%H:%M ") if room >= 14 and entries[i].first == day else ""
                text = wrap(clock + clean(entries[i].event["display_name"]), room)
                visible = max(begin, 0)
                for row in range(visible, min(end, rows)):
                    # a single line is cut off with a mark, a taller block continues on the next line
                    words = text[row - visible] if row - visible < len(text) else ""
                    if end - visible == 1:
                        words = clock + clean(entries[i].event["display_name"])
                    term.put(y + row, x + lane * part, pad(words, room),
                             "cursor" if row == line else "barkey" if row == visible else "bar")
            if count > shown:
                label = f"+{len(hidden) if shown > 1 else count - 1}"
                row = max(0, min(hidden) if hidden else spans[group[0]][0])
                if row < rows:
                    term.put(y + row, x + size - width(label), label, "warn")
        return sum(end <= 0 for _, end in spans), sum(begin >= rows for begin, _ in spans)

    def _go(self, day: dt.date) -> None:
        """Move the cursor to a day, and load when that is in another period."""
        first, last = self.period()
        self.day = day
        if not first <= day < last:
            self.hour_top = None
            self.reload()

    def _next(self, step: int) -> None:
        """Jump to the next or previous event in this period."""
        first, last = self.period()
        places = set()
        for entry in self.entries:
            day = max(first, entry.first)
            if day < last and entry.last >= first:
                minute = 0 if not self.week else WHOLE if entry.above else entry.minutes(day)[0]
                places.add((day, minute - minute % self.step if minute > 0 else minute))
        here = (self.day, self.minute if self.week else 0)
        if not places:
            return self.app.say(tr("Geen afspraken in deze periode."), "warn")
        ordered = sorted(places, reverse=step < 0)
        self.day, minute = next((p for p in ordered if (p > here if step > 0 else p < here)), ordered[0])
        if self.week:
            self.minute = minute

    def _handle_grid(self, key: str) -> bool:
        """Keys that only work in the grid."""
        if key in ("LEFT", "RIGHT"):
            self._go(self.day + dt.timedelta(days=1 if key == "RIGHT" else -1))
        elif key in ("UP", "DOWN") and not self.week:
            self._go(self.day + dt.timedelta(days=7 if key == "DOWN" else -7))
        elif key == "UP":
            self.minute = self.minute - self.step if self.minute > 0 else WHOLE
        elif key == "DOWN":
            self.minute = 0 if self.minute == WHOLE else min(DAY - self.step, self.minute + self.step)
        elif key in ("TAB", "BTAB"):
            self._next(1 if key == "TAB" else -1)
        elif key == "ENTER":
            found = self._selected()
            if not found:
                self.app.say(tr("Hier staat geen afspraak."), "warn")
                return True
            number = 0 if len(found) == 1 else self.app.choose(
                f"{weekday(self.day.weekday())} {self.day.day} {month_name(self.day.month)}",
                [(i, self._describe(entry, self.day).rstrip()) for i, entry in enumerate(found)])
            if number is not None:
                self._open(found[number].event["id"], {})
        else:
            return False
        return True

    def handle(self, key):
        if self.drawn and self._handle_grid(key):
            return
        if key in ("UP", "DOWN"):
            self.index = max(0, min(len(self.lines) - 1, self.index + (1 if key == "DOWN" else -1)))
        elif key in ("PGUP", "PGDN"):
            step = 1 if key == "PGDN" else -1
            if self.week:
                return self._go(self.day + dt.timedelta(days=7 * step))
            year, number = divmod(self.day.year * 12 + self.day.month - 1 + step, 12)
            self._go(dt.date(year, number + 1, min(self.day.day, calendar.monthrange(year, number + 1)[1])))
        elif key.lower() == "v":
            self._go(self.app.locale.today())
        elif key.lower() == "r":
            self.choose_refresh()
        elif key.lower() == "w":
            self.day, self.week, self.hour_top = self._current_day(), not self.week, None
            self.reload()
        elif key.lower() == "p" and self.people is not None:
            self._choose_people()
        elif key.lower() == "l":
            self.day, self.grid = self._current_day(), not self.grid
            self.index = next((i for i, line in enumerate(self.lines) if line[2] == self.day), self.index)
        elif key.lower() == "d":
            day = self.app.dialog(Calendar(self.day.strftime(SERVER_DATE), self.app.locale.today()))
            if day:
                self._go(dt.datetime.strptime(day, SERVER_DATE).date())
        elif key == "F5":
            self.refresh()
        elif key in ("F7", "/"):
            if self.search.ask(groups=False):
                self.reload()
        elif key == "F6" and self.can_create:
            self._new()
        elif key == "F11":
            mode = self.app.choose(tr("Weergave"), self.app.actions.other_views(self, "calendar"))
            if mode:
                self.app.actions.switch(self, mode)
        elif key == "ENTER" and self.lines and self.lines[self.index][1]:
            self._open(self.lines[self.index][1].event["id"], {})

    def _current_day(self) -> dt.date:
        return self.lines[self.index][2] if self.lines and not self.drawn else self.day

    def _new(self) -> None:
        day = self._current_day()
        value = day.strftime(SERVER_DATE)
        defaults = {f"default_{self.start}": value}
        if self.metas[self.start]["type"] == "datetime":
            timed = self.drawn and self.week and self.minute != WHOLE
            begin = dt.datetime.combine(day, dt.time(*divmod(self.minute, 60)) if timed else dt.time(9))
            if self.drawn and self.week and not timed and self.all_day:
                defaults[f"default_{self.all_day}"] = True
            defaults[f"default_{self.start}"] = self.app.locale.to_server(begin)
            if self.stop:
                defaults[f"default_{self.stop}"] = self.app.locale.to_server(begin + dt.timedelta(hours=1))
        elif self.stop:
            defaults[f"default_{self.stop}"] = value
        self._open(None, defaults)

    def _open(self, record_id: int | None, defaults: dict) -> None:
        from .form import FormScreen
        context = {k: v for k, v in self.context.items() if not k.startswith("search_default_")}
        self.app.push(FormScreen(self.app, self.model, record_id, action={**self.action, "context": {**context, **defaults}}))
