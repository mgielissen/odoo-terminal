"""Searching, filtering and grouping; shared by list, analysis and calendar."""

from __future__ import annotations

import copy
import datetime as dt
import json
from dataclasses import dataclass, field
from typing import Any

from .. import arch, expr
from ..i18n import month as month_name, tr
from ..values import SERVER_DATE, X2MANY, InputError, clean
from .dialogs import Choice
from .filters import FAVORITES, SearchDialog
from .panel import Panel

GRANULARITY = [("day", "dag"), ("week", "week"), ("month", "maand"), ("quarter", "kwartaal"), ("year", "jaar")]
QUARTERS = {"first_quarter": 1, "second_quarter": 2, "third_quarter": 3, "fourth_quarter": 4}


@dataclass
class Facet:
    label: str
    domain: list
    group: str  #: facets in the same group are combined with OR
    name: str = ""
    periods: list[str] = field(default_factory=list)  #: the choices of a date filter, named as in Odoo
    values: list = field(default_factory=list)  #: the choices in the search panel
    source: str = ""  #: the domain as a formula, if it depends on the user or the day


def _text(domain: Any) -> str:
    """A domain of a view as text."""
    return domain.strip() or "[]" if isinstance(domain, str) else repr(domain or [])


class SearchState:
    """The active filters, grouping and sorting on a model."""

    def __init__(self, app, action: dict) -> None:
        self.app = app
        self.model = action["res_model"]
        self.action = action
        self.context = action.get("context") or {}
        self.base = action.get("domain") or []
        view = action.get("search_view_id") or False
        view_id = view[0] if isinstance(view, (list, tuple)) else view
        loaded = app.session.get_views(self.model, [[view_id, "search"]], self.context, action.get("id") or None)
        self.metas: dict = loaded["models"][self.model]["fields"]
        search = loaded["views"]["search"]
        self.search = arch.build_search(arch.parse(search["arch"]), self.metas)
        self.favorites: list[dict] = search.get("filters") or []
        self.facets: list[Facet] = []
        self.group_by: list[str] = []
        self.order = ""
        self.extra_context: dict = {}
        self.view_context: dict = {}  #: settings of a pivot table or graph, saved with a favourite
        self._defaults()
        chosen = {part.name: self.context.get(f"searchpanel_default_{part.name}") for part in self.search.panel}
        if any(chosen.values()):
            Panel(self).choose(chosen)

    def names(self) -> dict:
        context = {**self.app.session.context, **self.context}
        return {**context, "context": context, "uid": self.app.session.uid,
                "allowed_company_ids": self.app.session.company_ids}

    def _defaults(self) -> None:
        favorite = next((f for f in self.favorites if f.get("is_default")), None)
        given = {key[len("search_default_"):]: value for key, value in self.context.items()
                 if key.startswith("search_default_") and value}
        if favorite:  # goes before the filters of the action, like in the browser
            self.use_favorite(favorite)
            return
        for item in self.search.filters:
            if item.name in given:
                if item.date:
                    period = given[item.name] if isinstance(given[item.name], str) else item.default_period
                    for key in (period or "").split(","):
                        self.toggle_period(item, key if self._known_period(item, key) else _offset("month", _clamp(0, item.months)))
                else:
                    self.toggle(item)
        grouped = [(given[item.name], item.group_by) for item in self.search.groups if item.name in given]
        self.group_by = [g for _, item in sorted(grouped, key=lambda pair: int(pair[0]) if str(pair[0]).isdigit() else 0)
                         for g in item.split(",")]
        for field in self.search.fields:
            if field.name in given:
                self._default_field(field, given[field.name])
        if not self.group_by and self.context.get("group_by"):
            value = self.context["group_by"]
            self.group_by = [value] if isinstance(value, str) else list(value)

    def _default_field(self, field: arch.SearchField, value: Any) -> None:
        if isinstance(value, (list, tuple)):
            value = value[0] if value else False
        if field.meta["type"] in ("many2one", *X2MANY) and isinstance(value, int) and not isinstance(value, bool):
            rows = self.app.session.call(field.meta["relation"], "read", [value], ["display_name"])
            label = rows[0]["display_name"] if rows else str(value)
            if field.filter_domain:
                domain = expr.domain(field.filter_domain, {**self.names(), "self": label, "raw_value": value})
            else:
                domain = [[field.name, field.operator or "=", value]]
            self.facets.append(Facet(f"{field.label}: {clean(label)}", domain, f"field:{field.name}"))
        else:
            self.facets.append(self.field_facet(field, str(value), raw=value))

    def domain(self, *, panel: bool = True) -> list:
        """What is searched for; ``panel=False`` leaves out the choices in the search panel."""
        groups: dict[str, list] = {}
        for facet in self.facets:
            if not panel and facet.group.startswith("panel:"):
                continue
            groups.setdefault(facet.group, []).append(facet.domain)
        return expr.join(self.base, *(expr.join(*domains, operator="|") if all(domains) else []
                                      for domains in groups.values()))

    def active(self, item: arch.Filter) -> bool:
        return any(f.name == item.name for f in self.facets)

    def toggle(self, item: arch.Filter) -> None:
        if self.active(item):
            self.facets = [f for f in self.facets if f.name != item.name]
        else:
            self.facets.append(Facet(item.label, expr.domain(item.domain, self.names()), f"filter:{item.group}", item.name,
                                     source=_text(item.domain)))

    def shown(self, item: arch.Filter) -> bool:
        """Some filters only exist to be switched on by an action."""
        return not (item.invisible and expr.test(item.invisible, self.names()))

    # Periods of a date filter: month, month-1, first_quarter, year-1 and custom_<name> as in Odoo,
    # and also today, week and range:<first day>:<last day>.

    def periods(self, item: arch.Filter) -> list[tuple[str, str]]:
        """What a date filter offers; an empty name separates the groups."""
        today = self.app.locale.today()
        (first_year, last_year), (first_month, last_month) = item.years, item.months
        result = [(_offset("month", back), month_name(self._month(item, back)[1])) for back in range(last_month, first_month - 1, -1)]
        result += [(name, tr("Kwartaal {quarter}", quarter=number)) for name, number in reversed(QUARTERS.items())]
        result += [("", ""), *((_offset("year", back), str(today.year + back)) for back in range(last_year, first_year - 1, -1)), ("", "")]
        if item.options:
            return result + [(f"custom_{option.name}", option.label) for option in item.options]
        return [*result, ("today", tr("Vandaag")), ("week", tr("Deze week"))]

    def _known_period(self, item: arch.Filter, key: str) -> bool:
        return bool(key) and key in dict(self.periods(item))

    def _month(self, item: arch.Filter, back: int) -> tuple[int, int]:
        """Year and month of ``month+back``."""
        today = self.app.locale.today()
        year, month = divmod((today.year + _clamp(0, item.years)) * 12 + today.month - 1 + back, 12)
        return year, month + 1

    def _facet_of(self, item: arch.Filter) -> Facet | None:
        return next((facet for facet in self.facets if facet.name == item.name), None)

    def chosen_periods(self, item: arch.Filter) -> list[str]:
        facet = self._facet_of(item)
        return facet.periods if facet else []

    def own_periods(self, item: arch.Filter) -> list[tuple[str, str]]:
        """A range that the user typed."""
        return [(key, self._between(key)[2]) for key in self.chosen_periods(item) if key.startswith("range:")]

    def toggle_period(self, item: arch.Filter, key: str) -> None:
        """Months and quarters go with one or more years; all other periods stand alone."""
        chosen = list(self.chosen_periods(item))
        if key in chosen:
            chosen.remove(key)
            if not any(name.startswith("year") for name in chosen):
                chosen = []
        elif not key.startswith(("month", "year")) and key not in QUARTERS:
            chosen = [key]
        else:
            chosen = [name for name in chosen if name.startswith(("month", "year")) or name in QUARTERS] + [key]
            if not any(name.startswith("year") for name in chosen):
                year = self._month(item, _number(key))[0] if key.startswith("month") else \
                    self.app.locale.today().year + _clamp(0, item.years)
                chosen.append(_offset("year", _clamp(year - self.app.locale.today().year, item.years)))
        self.facets = [facet for facet in self.facets if facet.name != item.name]
        if chosen:
            self.facets.append(self._period_facet(item, chosen))

    def _period_facet(self, item: arch.Filter, chosen: list[str]) -> Facet:
        names = self.names()
        option = next((o for o in item.options if f"custom_{o.name}" == chosen[0]), None)
        if option:
            domains, labels = [expr.domain(option.domain, names)], [option.label]
            sources = [_text(option.domain)]
        else:
            ranges = [self._between(chosen[0])] if chosen[0] in ("today", "week") or chosen[0].startswith("range:") else \
                self._ranges(item, chosen)
            domains, labels = [self.range_domain(item.date, start, end) for start, end, _ in ranges], [label for *_, label in ranges]
            sources = [self._period_source(item.date, chosen[0])] if chosen[0] in ("today", "week") else [repr(domain) for domain in domains]
        domain = expr.join(expr.join(*domains, operator="|"), expr.domain(item.domain, names))
        try:
            source = expr.join_text(expr.join_text(*sources, operator="|"), _text(item.domain))
        except expr.ExprError:
            source = ""
        return Facet(f"{item.label}: {' / '.join(labels)}", domain, f"date:{item.name}", item.name, chosen, source=source)

    def _period_source(self, field: str, period: str) -> str:
        """Today or this week as a formula that Odoo understands too."""
        start = "context_today()" if period == "today" else "(context_today() + relativedelta(days=-6, weekday=0))"
        end = f"({start} + relativedelta(days={1 if period == 'today' else 7}))"
        if self.metas[field]["type"] == "datetime":
            bounds = [f"datetime.datetime.combine({day}, datetime.time(0, 0, 0)).to_utc().strftime('%Y-%m-%d %H:%M:%S')" for day in (start, end)]
        else:
            bounds = [f"{day}.strftime('%Y-%m-%d')" for day in (start, end)]
        return f"[({field!r}, '>=', {bounds[0]}), ({field!r}, '<', {bounds[1]})]"

    def _ranges(self, item: arch.Filter, chosen: list[str]) -> list[tuple[dt.date, dt.date, str]]:
        """Every month and quarter in every chosen year, or the whole years."""
        months = sorted(self._month(item, _number(key))[1] for key in chosen if key.startswith("month"))
        quarters = sorted(QUARTERS[key] for key in chosen if key in QUARTERS)
        result = []
        for year in sorted(self.app.locale.today().year + _number(key) for key in chosen if key.startswith("year")):
            if not months and not quarters:
                result.append((dt.date(year, 1, 1), dt.date(year + 1, 1, 1), str(year)))
            result += [(dt.date(year, month, 1), dt.date(year + month // 12, month % 12 + 1, 1), f"{month_name(month)} {year}")
                       for month in months]
            result += [(dt.date(year, quarter * 3 - 2, 1), dt.date(year + quarter // 4, quarter * 3 % 12 + 1, 1),
                        tr("kwartaal {quarter} {year}", quarter=quarter, year=year)) for quarter in quarters]
        return result

    def _between(self, key: str) -> tuple[dt.date, dt.date, str]:
        """Start, end (exclusive) and description of a period that stands alone."""
        today = self.app.locale.today()
        if key == "today":
            return today, today + dt.timedelta(days=1), tr("vandaag")
        if key == "week":
            start = today - dt.timedelta(days=today.weekday())
            return start, start + dt.timedelta(days=7), tr("deze week")
        first, last = (dt.date.fromisoformat(part) for part in key.split(":")[1:])
        return first, last + dt.timedelta(days=1), f"{self.app.locale.date(first)} - {self.app.locale.date(last)}"

    def range_domain(self, field: str, start: dt.date | None, end: dt.date | None) -> list:
        def bound(day: dt.date) -> str:
            if self.metas[field]["type"] == "datetime":
                return self.app.locale.to_server(dt.datetime.combine(day, dt.time()))
            return day.strftime(SERVER_DATE)
        domain = []
        if start:
            domain.append([field, ">=", bound(start)])
        if end:
            domain.append([field, "<", bound(end)])
        return domain

    def field_facet(self, field: arch.SearchField, text: str, raw: Any = None) -> Facet:
        kind, locale = field.meta["type"], self.app.locale
        value: Any = text
        operator = field.operator or "ilike"
        if kind in ("integer", "float", "monetary"):
            value, operator = locale.parse_number(text), field.operator or "="
        elif kind == "boolean":
            value, operator = text.lower() in ("ja", "j", "1", "true", "yes", "y", "x", "oui", "o", tr("ja")), "="
        elif kind == "selection":
            match = [key for key, label in field.meta.get("selection") or []
                     if text.lower() in str(label).lower() or key == text]
            if not match:
                raise InputError(tr("'{text}' komt niet voor bij {label}", text=text, label=field.label))
            value, operator = match, "in"
        elif kind in ("date", "datetime") and not field.filter_domain:
            day = dt.datetime.strptime(locale.parse_date(text), SERVER_DATE).date()
            return Facet(f"{field.label}: {locale.date(day)}",
                         self.range_domain(field.name, day, day + dt.timedelta(days=1)), f"field:{field.name}")
        elif kind in ("many2one", *X2MANY):
            operator = "child_of" if field.operator == "child_of" else "ilike"
        if field.filter_domain:
            domain = expr.domain(field.filter_domain, {**self.names(), "self": value, "raw_value": raw or value})
        else:
            domain = [[field.name, operator, value]]
        return Facet(f"{field.label}: {text}", domain, f"field:{field.name}")

    def labels(self) -> list[str]:
        """What is being filtered and grouped on, one text for each part."""
        parts = [facet.label for facet in self.facets]
        if self.group_by:
            groups = " > ".join(self.group_label(g) for g in self.group_by)
            parts.append(tr("per {groups}", groups=groups))
        return parts

    def summary(self) -> str:
        return "; ".join(self.labels())

    def group_label(self, group: str) -> str:
        name, _, size = group.partition(":")
        label = clean(self.metas.get(name.split(".")[0], {}).get("string") or name)
        return f"{label} ({tr(dict(GRANULARITY)[size])})" if size in dict(GRANULARITY) else label

    def group_spec(self, group: str) -> str:
        """Group dates by month if nothing is specified."""
        if ":" not in group and self.metas.get(group, {}).get("type") in ("date", "datetime"):
            return f"{group}:month"
        return group

    def is_date(self, group: str) -> bool:
        return self.metas.get(_base(group), {}).get("type") in ("date", "datetime")

    def intervals(self) -> list[tuple[str, str]]:
        return [(size, tr(name).capitalize()) for size, name in reversed(GRANULARITY)]

    def split_group(self, group: str) -> tuple[str, str]:
        name, _, size = self.group_spec(group).partition(":")
        return name, size

    def has_group(self, names: str, size: str = "") -> bool:
        """Whether the search is grouped by these fields; ``size`` is the interval of a date."""
        present = [self.split_group(group) for group in self.group_by]
        return all((_base(name), size) in present for name in names.split(","))

    def toggle_group(self, names: str, size: str = "") -> None:
        wanted = [(_base(name), size) for name in names.split(",")]
        if self.has_group(names, size):
            self.group_by = [group for group in self.group_by if self.split_group(group) not in wanted]
            return
        for name, interval in wanted:
            if self.has_group(name, interval):
                continue
            group, place = f"{name}:{interval}" if interval else name, len(self.group_by)
            if interval:  # a year before its months, a month before its days
                order = [key for key, _ in self.intervals()]
                place = next((i for i, other in enumerate(self.group_by) if self.split_group(other)[0] == name
                              and order.index(self.split_group(other)[1]) > order.index(interval)), place)
            self.group_by.insert(place, group)

    def uses(self, favorite: dict) -> bool:
        return any(facet.name == f"favorite:{favorite['id']}" for facet in self.facets)

    def toggle_favorite(self, favorite: dict) -> None:
        if self.uses(favorite):
            self.clear()
        else:
            self.use_favorite(favorite)

    def clear(self) -> None:
        self.facets, self.group_by, self.order, self.extra_context = [], [], "", {}

    def use_favorite(self, favorite: dict) -> None:
        """A favourite replaces the whole search: filters, grouping, order and the settings of a report."""
        context = expr.context(favorite.get("context"), self.names())
        self.facets = [Facet(clean(favorite["name"]), expr.domain(favorite.get("domain"), self.names()), "favorite",
                             f"favorite:{favorite['id']}", source=_text(favorite.get("domain")))]
        group = context.pop("group_by", []) or []
        self.group_by = [group] if isinstance(group, str) else list(group)
        self.extra_context = context
        sort = favorite.get("sort")
        if isinstance(sort, str) and sort.startswith("["):
            try:
                sort = ", ".join(json.loads(sort))
            except ValueError:
                sort = ""
        self.order = sort or ""

    def save_favorite(self) -> None:
        name = (self.app.ask(tr("Filter bewaren"), tr("Naam voor deze zoekopdracht:")) or "").strip()
        if not name:
            return
        same = next((f for f in self.favorites if f["name"] == name), None)
        if same and not self.app.confirm(tr("'{name}' bestaat al. Vervangen?", name=name)):
            return
        scope = self.app.choose(tr("Voor wie?"), [("me", tr("Alleen voor mij")), ("default", tr("Voor mij, en altijd als eerste tonen")),
                                              ("all", tr("Voor alle gebruikers"))])
        if not scope:
            return
        call, uid = self.app.session.call, self.app.session.uid
        owner = {"user_ids": [[6, 0, [] if scope == "all" else [uid]]]} if self.app.session.major >= 19 else \
            {"user_id": False if scope == "all" else uid}
        sort = [part.strip() for part in self.order.split(",") if part.strip()]
        context = {**self.extra_context, **self.view_context, "group_by": self.group_by}
        values = {"name": name, "model_id": self.model, "domain": self._own_domain(), "context": repr(context),
                  "sort": json.dumps(sort), "is_default": scope == "default", "action_id": self.action.get("id") or False, **owner}
        if scope == "default":  # only one search can come first
            others = [f["id"] for f in self.favorites if f.get("is_default") and not _shared(f) and f is not same]
            if others:
                call("ir.filters", "write", others, {"is_default": False})
        if same:
            call("ir.filters", "write", [same["id"]], values)
            key = same["id"]
        else:
            key = call("ir.filters", "create", values)
        self.app.session.forget_views()
        mine = [uid] if scope != "all" else []
        saved = {**values, "id": key, "user_ids": mine, "user_id": mine[0] if mine else False}
        self.favorites = sorted([*(f for f in self.favorites if f is not same), saved], key=lambda f: f["name"].lower())
        self.app.say(tr("Zoekopdracht '{name}' is bewaard.", name=name), "good")

    def delete_favorite(self, favorite: dict) -> None:
        text = tr("Zoekopdracht '{name}' verwijderen?", name=clean(favorite["name"]))
        if _shared(favorite):
            text += "\n\n" + tr("Deze is voor alle gebruikers; ook anderen raken hem kwijt.")
        if not self.app.confirm(text):
            return
        self.app.session.call("ir.filters", "unlink", [favorite["id"]])
        self.app.session.forget_views()
        self.favorites = [other for other in self.favorites if other is not favorite]

    def _own_domain(self) -> str:
        """The search without what the action adds, as text for a favourite. Formulas stay formulas, as in the browser."""
        groups: dict[str, list[str]] = {}
        for facet in self.facets:
            try:
                source = expr.join_text(facet.source or repr(facet.domain))
            except expr.ExprError:  # no plain list, so only what it comes down to now
                source = repr(facet.domain)
            groups.setdefault(facet.group, []).append(source)
        return expr.join_text(*(expr.join_text(*sources, operator="|") for sources in groups.values() if "[]" not in sources))

    def draft(self) -> "SearchState":
        """A copy to make choices in."""
        other = copy.copy(self)
        other.facets, other.group_by = list(self.facets), list(self.group_by)
        return other

    def _take(self, draft: "SearchState") -> bool:
        """Take over the choices; ``True`` if they are different."""
        def choices(state):
            return [(f.label, f.domain) for f in state.facets], state.group_by, state.order, state.extra_context
        changed = choices(self) != choices(draft)
        self.facets, self.group_by, self.order, self.extra_context = (
            draft.facets, draft.group_by, draft.order, draft.extra_context)
        return changed

    def ask(self, *, groups: bool = True) -> bool:
        """The search window; ``True`` if something has changed."""
        dialog = SearchDialog(self.draft(), groups=groups)
        while True:
            answer = self.app.dialog(dialog)
            if not answer:
                return False
            if answer[0] != "delete":
                break
            self.delete_favorite(answer[1])
            draft = dialog.state
            draft.favorites = self.favorites
            if draft.uses(answer[1]):
                draft.clear()
            dialog = SearchDialog(draft, FAVORITES, groups)
        kind, item = answer[0], answer[1] if len(answer) > 1 else None
        if kind == "field":
            facet = self.field_facet(item, answer[2])
            self._take(dialog.state)
            self.facets.append(facet)
            return True
        changed = self._take(dialog.state)
        if kind == "clear":
            self.clear()
            return True
        if kind == "custom":
            return self.ask_custom() or changed
        if kind == "range":
            return self._ask_range(item) or changed
        if kind == "other_group":
            name = self._ask_field()
            if name and not self.has_group(*self.split_group(name)):
                self.toggle_group(*self.split_group(name))
                return True
        if kind == "save":
            self.save_favorite()
        return changed

    def _ask_range(self, item: arch.Filter) -> bool:
        locale = self.app.locale
        start = self.app.ask(item.label, tr("Vanaf datum:"), check=locale.parse_date)
        end = self.app.ask(item.label, tr("Tot en met datum:"), check=locale.parse_date) if start else None
        if not end:
            return False
        self.toggle_period(item, "range:" + ":".join(sorted((start, end))))
        return True

    def ask_custom(self) -> bool:
        """Custom condition: field, comparison and value."""
        fields = sorted(((name, clean(meta["string"])) for name, meta in self.metas.items()
                         if meta.get("searchable", True) and meta["type"] not in ("binary", "properties", "json")),
                        key=lambda pair: pair[1].lower())
        name = self.app.dialog(Choice(tr("Eigen filter: welk veld?"), fields, numbered=False))
        if not name:
            return False
        meta = self.metas[name]
        kind, label, locale = meta["type"], clean(meta["string"]), self.app.locale
        if kind == "boolean":
            value = self.app.choose(label, [(1, tr("Ja")), (2, tr("Nee"))])
            if not value:
                return False
            self.facets.append(Facet(f"{label}: {tr('ja') if value == 1 else tr('nee')}", [[name, "=", value == 1]], f"custom:{len(self.facets)}"))
            return True
        numeric = kind in ("integer", "float", "monetary")
        if numeric or kind in ("date", "datetime"):
            operators = [("=", tr("is gelijk aan")), (">", tr("is groter dan / later dan")), (">=", tr("is minstens / vanaf")),
                         ("<", tr("is kleiner dan / eerder dan")), ("<=", tr("is hoogstens / tot en met")), ("!=", tr("is niet gelijk aan"))]
        elif kind == "selection":
            operators = [("in", tr("is een van")), ("not in", tr("is geen van"))]
        else:
            operators = [("ilike", tr("bevat")), ("not ilike", tr("bevat niet")), ("=", tr("is precies")), ("=ilike", tr("begint met"))]
        operators += [("set", tr("is ingevuld")), ("unset", tr("is leeg"))]
        operator = self.app.choose(label, operators)
        if not operator:
            return False
        text = dict(operators)[operator]
        if operator in ("set", "unset"):
            domain, shown = [[name, "!=" if operator == "set" else "=", False]], ""
        elif kind == "selection":
            options = [(key, clean(value)) for key, value in meta.get("selection") or []]
            chosen = self.app.dialog(Choice(label, options, multi=True))
            if not chosen:
                return False
            domain, shown = [[name, operator, chosen]], ", ".join(dict(options)[c] for c in chosen)
        else:
            check = locale.parse_number if numeric else locale.parse_date if kind in ("date", "datetime") else None
            value = self.app.ask(label, f"{label} {text}:", check=check)
            if value in (None, ""):
                return False
            shown = locale.date(value) if kind in ("date", "datetime") else locale.number(value) if numeric else str(value)
            if kind == "datetime":
                domain = self._day_domain(name, operator, value)
            else:
                domain = [[name, operator, f"{value}%" if operator == "=ilike" else value]]
        self.facets.append(Facet(f"{label} {text} {shown}".strip(), domain, f"custom:{len(self.facets)}"))
        return True

    def _day_domain(self, name: str, operator: str, value: str) -> list:
        """Compare a moment by whole days in the time zone of the user."""
        day = dt.datetime.strptime(value, SERVER_DATE).date()
        after = day + dt.timedelta(days=1)
        both = self.range_domain(name, day, after)
        return {"=": both, "!=": ["!", "&", *both], ">": [[name, ">=", both[1][2]]], ">=": [both[0]],
                "<": [[name, "<", both[0][2]]], "<=": [both[1]]}[operator]

    def ask_group(self) -> bool:
        items: list[tuple[Any, str]] = []
        if self.group_by:
            items.append(("clear", tr("Groepering opheffen")))
        choices = {f"f:{g.group_by}": g.label for g in self.search.groups if self.shown(g)}
        present = {_base(g) for g in self.group_by}
        active = {key for key in choices if all(_base(n) in present for n in key[2:].split(","))}
        items += [*choices.items(), ("other", tr("Ander veld..."))]
        choice = self.app.dialog(Choice(tr("Groeperen"), items, numbered=False, marked=active, switches=set(choices)))
        if not choice and choice != []:
            return False
        if isinstance(choice, list):
            gone = {_base(n) for key in active - set(choice) for n in key[2:].split(",")}
            wanted = [n for key in choice if key not in active for n in key[2:].split(",")]
            self.group_by = [g for g in self.group_by if _base(g) not in gone]
            for name in wanted:
                name = self._with_period(name)
                if name and _base(name) not in map(_base, self.group_by):
                    self.group_by.append(name)
            return True
        if choice == "clear":
            self.group_by = []
            return True
        if choice == "other":
            name = self._ask_field()
        else:
            name = self._with_period(choice[2:])
        if not name:
            return False
        names = name.split(",")
        if self.group_by and self.app.choose(tr("Er is al een groepering"), [
                ("add", tr("Toevoegen als volgend niveau")), ("new", tr("Vervangen"))]) == "add":
            self.group_by += [n for n in names if n not in self.group_by]
        else:
            self.group_by = names
        return True

    def _ask_field(self) -> str | None:
        """Any field to group by."""
        fields = sorted(((n, clean(m["string"])) for n, m in self.metas.items() if m.get("groupable")),
                        key=lambda pair: pair[1].lower())
        name = self.app.dialog(Choice(tr("Groeperen op"), fields, numbered=False))
        return self._with_period(name) if name else None

    def _with_period(self, name: str) -> str | None:
        """Ask for month, week and so on if ``name`` is a date; ``None`` if the user goes back."""
        if self.metas.get(name, {}).get("type") not in ("date", "datetime"):
            return name
        size = self.app.choose(tr("Groeperen per"), [(k, tr(v).capitalize()) for k, v in GRANULARITY], "month")
        return f"{name}:{size}" if size else None


def _base(group: str) -> str:
    return group.split(":")[0]


def _offset(unit: str, number: int) -> str:
    """Odoo's name for a month or year relative to now: month, month-1, year+1."""
    return f"{unit}{number:+d}" if number else unit


def _number(key: str) -> int:
    return int(key.lstrip("abcdefghijklmnopqrstuvwxyz_") or 0)


def _clamp(number: int, limits: tuple[int, int]) -> int:
    return max(limits[0], min(limits[1], number))


def _shared(favorite: dict) -> bool:
    return not (favorite.get("user_ids") or favorite.get("user_id"))
