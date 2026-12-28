"""Scanning barcodes. A scanner types the code and presses Enter, so it works wherever a keyboard does."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..i18n import tr
from ..record import Lines, Record
from ..rpc import OdooError, ServerError
from ..values import clean, clip, pad
from .dialogs import Dialog
from .terminal import LineEdit

if TYPE_CHECKING:
    from .app import App
    from .form import FormScreen

#: what a code can belong to, in this order: model and field
PLACES = (("stock.picking", "name"), ("stock.lot", "name"), ("stock.package", "name"), ("stock.quant.package", "name"),
          ("stock.location", "barcode"), ("stock.picking.type", "barcode"), ("sale.order", "name"), ("purchase.order", "name"),
          ("account.move", "name"), ("mrp.production", "name"), ("res.partner", "barcode"))
SHOWN = 6  #: number of earlier scans on the screen


@dataclass
class Product:
    id: int
    name: str
    quantity: float = 1  #: more than one for the barcode of a box


def variants(code: str) -> list[str]:
    """The ways a code can be stored: with or without a leading zero, or inside a GS1 code."""
    code = code.strip()
    found = re.match(r"^(?:\](?:C1|e0|d2|Q3))?\(?01\)?(\d{14})", code)  # GS1: 01 and 14 digits, then the lot and so on
    codes = [code, code.upper()]
    if found:
        codes.append(found.group(1))
    for number in list(codes):
        if number.isdigit() and len(number) in (12, 13, 14):  # UPC-A, EAN-13 and GTIN-14 only differ in zeros in front
            bare = number.lstrip("0")
            codes += [bare.zfill(size) for size in (12, 13, 14) if len(bare) <= size]
    return list(dict.fromkeys(codes))


class Scanner:
    """Finds what belongs to a code and does something with it."""

    def __init__(self, app: "App") -> None:
        self.app, self.session = app, app.session

    def _search(self, model: str, domain: list, fields: list[str], limit: int = 20) -> list[dict]:
        """Search in a model that may not exist, or not for this user."""
        if model in self.app.unknown_models:
            return []
        try:
            return self.session.call(model, "search_read", domain, fields, limit=limit)
        except ServerError as exc:
            if not exc.name.endswith(("NotFound", "AccessError")):
                raise  # something else went wrong; the next time it may work
            self.app.unknown_models.add(model)
            return []

    def products(self, code: str) -> list[Product]:
        codes = variants(code)
        rows = self._search("product.product", [["barcode", "in", codes]], ["display_name"])
        if rows:
            return [Product(row["id"], clean(row["display_name"])) for row in rows]
        # the barcode of a box: Odoo 18 has packagings, later versions units with a barcode
        for row in self._search("product.uom", [["barcode", "in", codes]], ["product_id", "uom_id"], 1):
            product = self.session.call("product.product", "read", [row["product_id"][0]], ["display_name", "uom_id"])[0]
            factors = {unit["id"]: unit["factor"] for unit in self.session.call(
                "uom.uom", "read", [row["uom_id"][0], product["uom_id"][0]], ["factor"])}
            number = factors[row["uom_id"][0]] / (factors[product["uom_id"][0]] or 1)
            return [Product(product["id"], clean(product["display_name"]), number)]
        for row in self._search("product.packaging", [["barcode", "in", codes]], ["product_id", "qty"], 1):
            if row["product_id"]:
                return [Product(row["product_id"][0], clean(row["product_id"][1]), row["qty"] or 1)]
        rows = self._search("product.product", [["default_code", "in", codes[:2]]], ["display_name"])
        return [Product(row["id"], clean(row["display_name"])) for row in rows]

    def find(self, code: str) -> tuple[str, int] | None:
        """The record that belongs to a code; asks if there are several."""
        found = [(("product.product", product.id), product.name) for product in self.products(code)]
        for model, field in PLACES:
            if found:
                break
            found = [((model, row["id"]), clean(row["display_name"]))
                     for row in self._search(model, [[field, "in", variants(code)[:2] if field == "name" else variants(code)]], ["display_name"])]
        if len(found) > 1:
            return self.app.choose(tr("Welke bedoelt u?"), found)
        return found[0][0] if found else None

    def open(self, model: str, record_id: int) -> None:
        """Show what was scanned; for a place in the warehouse that is what is there."""
        name = clean(self.session.call(model, "read", [record_id], ["display_name"])[0]["display_name"])
        action: dict[str, Any] = {"type": "ir.actions.act_window", "res_model": model, "name": name, "views": [(False, "form")],
                                  "res_id": record_id}
        if model == "stock.location":
            action = {**action, "res_model": "stock.quant", "views": [(False, "list"), (False, "form")], "res_id": False,
                      "domain": [["location_id", "child_of", record_id]]}
        elif model == "stock.picking.type":
            action = {**action, "res_model": "stock.picking", "views": [(False, "list"), (False, "form")], "res_id": False,
                      "domain": [["picking_type_id", "=", record_id], ["state", "=", "assigned"]]}
        self.app.actions.run(action)


class Counter:
    """Adds scanned products to the lines of a form, such as an order or a receipt."""

    def __init__(self, form: "FormScreen", name: str) -> None:
        self.form, self.name = form, name
        self.scanner = Scanner(form.app)

    @classmethod
    def of(cls, screen: Any) -> "Counter | None":
        """For the screen, if it has lines with products that may be changed."""
        from .form import FormScreen
        if not isinstance(screen, FormScreen) or screen.editing or screen.locked:
            return None
        shown = [cell.item.info.name for cell in screen.cells if cell.kind == "grid"]  # these before the ones on other tabs
        for name in dict.fromkeys([*shown, *screen.record.data]):
            value, info = screen.record.data.get(name), screen.record.fields[name]
            if isinstance(value, Lines) and info.sub is not None and "product_id" in info.sub.fields and info.type == "one2many" \
                    and cls._amount(screen, value.model, info.sub.fields) and not screen.is_readonly(screen.record, info):
                return cls(screen, name)
        return None

    @staticmethod
    def _amount(screen: "FormScreen", model: str, fields: dict) -> str:
        """The field that holds the number."""
        names = ("product_uom_qty", "product_qty", "quantity")
        if model in ("stock.move", "stock.move.line") and screen.record.data.get("state") != "draft":
            names = ("quantity",)  # what was really moved, instead of what was asked for
        return next((name for name in names if name in fields), "")

    @property
    def title(self) -> str:
        return self.form.record.label(self.name)

    def scan(self, code: str) -> str | None:
        """Count a product; returns what happened, or ``None`` if the code is not a product."""
        found = self.scanner.products(code)
        if not found:
            return None
        product = found[0]
        if len(found) > 1:
            picked = self.form.app.choose(tr("Welke bedoelt u?"), [(p, p.name) for p in found])
            if picked is None:
                return tr("Niets gedaan.")
            product = picked
        lines: Lines = self.form.record.data[self.name]
        lines.ensure()
        amount = self._amount(self.form, lines.model, lines.info.sub.fields)
        moves = lines.model == "stock.move" and amount == "quantity"
        same = [line for line in lines.records if (line.data.get("product_id") or {}).get("id") == product.id]
        # fill a line that still needs some before one that is complete
        line = next((l for l in same if moves and self._counted(l, amount) < (l.data.get("product_uom_qty") or 0)), same[0] if same else None)
        if line is None:
            if moves and not self.form.app.confirm(tr("{name} staat niet op deze lijst. Toch toevoegen?", name=product.name)):
                return tr("Niets gedaan.")
            before = self.form.record.snapshot()
            try:
                line = lines.new({})
                line.set("product_id", {"id": product.id, "display_name": product.name})
                line.set(amount, product.quantity)
            except OdooError:
                self.form.record.restore(before)  # do not leave half a line behind
                raise
        else:
            if line.data.get("has_tracking") not in (None, False, "none"):
                raise OdooError(tr("{name} heeft partij- of serienummers; vul die in met ^O op de regel.", name=product.name))
            if line.readonly(amount):
                raise OdooError(tr("Het aantal van {name} kan hier niet worden gewijzigd.", name=product.name))
            line.set(amount, self._counted(line, amount) + product.quantity)
        if moves and "picked" in line.fields and not line.data.get("picked"):
            line.set("picked", True)
        self._show(line)
        text = self._short(line.data.get(amount))
        if moves and line.data.get("product_uom_qty"):
            text = tr("{number} van {total}", number=text, total=self._short(line.data["product_uom_qty"]))
        return f"{product.name}: {text}"

    def _short(self, number: float | None) -> str:
        locale = self.form.app.locale
        return locale.number(number or 0, 2).rstrip("0").rstrip(locale.decimal)

    @staticmethod
    def _counted(line: Record, amount: str) -> float:
        """The number so far. Odoo fills in what it expects; that only counts once the line has been picked."""
        if "picked" in line.fields and amount == "quantity" and not line.data.get("picked"):
            return 0
        return line.data.get(amount) or 0

    def _show(self, line: Record) -> None:
        """Put the cursor on the line."""
        for cell in self.form.cells:
            if cell.kind == "grid" and cell.item.info.name == self.name:
                self.form.focus = cell.item
                self.form.grid_state(cell.item)["row"] = self.form.grid_lines(cell.item).records.index(line)


class ScanDialog(Dialog):
    """Stays open for the next code until Esc; ``result`` is what was found."""

    def __init__(self, app: "App", counter: Counter | None) -> None:
        super().__init__()
        self.app, self.counter = app, counter
        self.edit = LineEdit()
        self.lines: list[tuple[str, str]] = []
        self.title = tr("Scannen: {name}", name=counter.title) if counter else tr("Scannen")
        self.hint = tr("Enter=Zoeken  Esc=Klaar")

    def draw(self, term) -> None:
        y, x, height, size = self.frame(term, SHOWN + 3, 64)
        term.put(y, x, tr("Scan een code, of typ die in:"), "text", size)
        self.edit.draw(term, y + 1, x, size)
        for number, (text, style) in enumerate(self.lines[-SHOWN:]):
            term.put(y + 3 + number, x, pad(clip(text, size), size), style)

    def handle(self, key: str) -> None:
        if key in ("ENTER", "TAB"):  # some scanners end with a tab
            code, self.edit = self.edit.text.strip(), LineEdit()
            if code:
                self._scanned(code)
        elif key in ("ESC", "F12", "F3"):
            self.finish(None)
        elif key != "^X":
            self.edit.handle(key)

    def _scanned(self, code: str) -> None:
        try:
            text = self.counter.scan(code) if self.counter else None
            if text is not None:
                self.lines.append((text, "good"))
                return
            found = Scanner(self.app).find(code)
        except ServerError as exc:
            self.lines.append((f"{code}: {clean(str(exc))}", "error"))
        except OdooError as exc:
            self.lines.append((str(exc), "error"))
        else:
            if found:
                self.finish(found)
                return
            self.lines.append((tr("{code}: niet gevonden", code=code), "error"))
        self.app.term.bell()


def scan(app: "App") -> None:
    """Scan products into the current form, or open what belongs to a code."""
    found = app.dialog(ScanDialog(app, Counter.of(app.screen)))
    if found:
        Scanner(app).open(*found)
