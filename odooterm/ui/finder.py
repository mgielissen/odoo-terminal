"""One search box for menus and records (Ctrl+G)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..i18n import Text, tr
from ..rpc import ServerError
from ..values import clean, pad
from .dialogs import Dialog, matches
from .terminal import LineEdit

if TYPE_CHECKING:
    from .app import App

#: where to look, and in which fields besides the name; only what this Odoo has and this user may see
MODELS: dict[str, tuple[str, ...]] = {
    "res.partner": ("phone",), "sale.order": ("partner_id", "client_order_ref"), "account.move": ("partner_id",),
    "purchase.order": ("partner_id", "partner_ref"), "product.template": ("default_code", "barcode"),
    "stock.picking": ("partner_id", "origin"), "crm.lead": ("partner_id", "partner_name", "contact_name", "email_from"),
    "project.task": ("partner_id",), "project.project": ("partner_id",), "stock.lot": (), "mrp.production": ("product_id", "origin"),
    "repair.order": ("partner_id",), "hr.employee": (), "event.event": (), "fleet.vehicle": (), "maintenance.equipment": ()}
SHOWN = 5  #: records of a kind, and menus
SHORTEST = 2  #: characters to start looking for records


def search_domain(model: str, text: str) -> list:
    fields = ("display_name", *MODELS.get(model, ()))
    return ["|"] * (len(fields) - 1) + [[field, "ilike", text] for field in fields]


class Finder(Dialog):
    """Shows menus while typing, and records after a short pause, one kind at a time to keep the keyboard free.

    The result is ``("menu", id)``, ``("record", model, id)``, ``("list", model, text)`` or ``None``.
    """

    title = Text("Zoeken")
    hint = Text("Typ=Zoeken  ↑↓=Bewegen  Enter=Openen  Esc=Terug")

    def __init__(self, app: "App", text: str = "") -> None:
        super().__init__()
        self.app = app
        self.edit = LineEdit(text)
        self.menus = [(("menu", menu["id"]), label) for menu, label in app.menu_items()]
        self.kinds: dict[str, str] | None = None  #: the models to search, with their name
        self.found: dict[str, list[tuple[tuple, str]]] = {}
        self.waiting: list[str] = []  #: the models that still have to be searched
        self.searched = ""
        self.poll = 300
        self.index = self.top = 0
        self.room = 10

    def _rows(self) -> list[tuple[Any, str]]:
        """(result, text) of every line; a heading has no result."""
        text = self.edit.text.strip()
        rows: list[tuple[Any, str]] = [row for row in self.menus if matches(text, row[1])]
        if self.found:
            rows = rows[:SHOWN]
        if rows and text:
            rows.insert(0, (None, tr("Menu's")))
        for model, records in self.found.items():
            rows += [(None, self.kinds[model]), *records]
        return rows

    def idle(self) -> None:
        text = self.edit.text.strip()
        if text != self.searched:
            self.searched, self.found = text, {}
            self.index = self.top = 0
            self.waiting = self._models() if len(text) >= SHORTEST else []
        elif self.waiting:
            model = self.waiting.pop(0)
            rows = self._search(model, text)
            if rows:
                self.found[model] = rows
        self.poll = 1 if self.waiting else 300

    def _models(self) -> list[str]:
        if self.kinds is None:
            wanted = dict.fromkeys([*MODELS, *(row[0] for row in self.app.recent)])  # also the user's own kinds of records
            names = {row["model"]: clean(row["display_name"]) for row in self.app.session.call("ir.model", "display_name_for", list(wanted))}
            self.kinds = {model: names[model] for model in wanted if names.get(model, model) != model}
        return list(self.kinds)

    def _search(self, model: str, text: str) -> list[tuple[tuple, str]]:
        fields, domain = MODELS.get(model, ()), search_domain(model, text)
        partner = [field for field in fields if field == "partner_id"]
        found: list[dict] = []

        def ask() -> None:
            try:
                found.extend(self.app.session.call(model, "search_read", domain, ["display_name", *partner], limit=SHOWN + 1))
            except ServerError:  # a field that this Odoo does not have
                found.extend(self.app.session.call(model, "search_read", [["display_name", "ilike", text]], ["display_name"], limit=SHOWN + 1))
        self.app.quietly(ask)
        rows: list[tuple[tuple, str]] = []
        for row in found[:SHOWN]:
            name, who = clean(row["display_name"] or ""), clean((row.get("partner_id") or (0, ""))[1])
            rows.append((("record", model, row["id"]), f"{name}  ({who})" if who and who not in name else name))
        if len(found) > SHOWN:
            rows.append((("list", model, text), tr("Alles tonen...")))
        return rows

    def draw(self, term) -> None:
        rows, columns = term.size
        y, x, height, size = self.frame(term, min(20, rows - 3), min(76, columns - 4))
        self.room = height - 2
        items = self._rows()
        self.index = max(0, min(self.index, len(items) - 1))
        self._skip(items, 1)
        self.top = max(0, min(max(self.index - self.room + 1, self.top), self.index))
        if self.index == 1 and self.top == 1:
            self.top = 0
        for row, (value, text) in enumerate(items[self.top:self.top + self.room]):
            style = "head" if value is None else "cursor" if self.top + row == self.index else "text"
            term.put(y + 2 + row, x, text if value is None else pad(" " + text, size), style, size)
        busy = self.waiting or self.edit.text.strip() != self.searched
        if not items:
            term.put(y + 2, x, tr("Zoeken...") if busy else tr("Niets gevonden."), "dim" if busy else "warn", size)
        start = term.put(y, x, tr("Zoek:"), "text") + 1
        self.edit.draw(term, y, start, x + size - start)

    def _skip(self, items: list, step: int) -> None:
        """Headings cannot be chosen."""
        if items and items[self.index][0] is None:
            self.index = (self.index + step) % len(items)

    def handle(self, key: str) -> None:
        items = self._rows()
        steps = {"UP": -1, "BTAB": -1, "DOWN": 1, "TAB": 1}
        if key in steps and items:
            self.index = (self.index + steps[key]) % len(items)
            self._skip(items, steps[key])
        elif key in ("PGUP", "PGDN") and items:
            self.index = max(0, min(len(items) - 1, self.index + (self.room if key == "PGDN" else -self.room)))
            self._skip(items, 1)
        elif key == "ENTER":
            if not items:  # faster than the search: finish that first
                self.idle()
                while self.waiting:
                    self.idle()
                items = [row for row in self._rows() if row[0] is not None]
                if len(items) != 1:
                    return
                self.index = 0
            if items:
                self.finish(items[self.index][0])
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)
        elif self.edit.handle(key):
            self.index = self.top = 0
