"""Turn Odoo view definitions (XML) into something a terminal can draw."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import expr
from .i18n import tr
from .values import X2MANY

TRUE = ("1", "True", "true")
TAG_WIDGETS = {"many2many_tags", "many2many_checkboxes", "many2many_tags_avatar", "many2many_tax_tags",
               "x2many_buttons", "many2many_tags_banks", "many2many_avatar_user", "list_activity",
               "many2many_tags_avatar_user", "many2many_tags_email", "autosave_many2many_tax_tags",
               "field_selector", "mail_activity", "kanban_activity", "analytic_distribution"}
SKIP_WIDGETS = {"image", "contact_image", "handle", "mail_thread", "kanban_color_picker", "color",
                "color_picker", "web_ribbon", "dashboard_graph", "picking_type_dashboard_graph", "gauge",
                "journal_dashboard_graph", "signature", "background_image", "image_url", "account_onboarding"}
#: widgets that hide what is typed; the user can add those of other modules in the settings
SECRET_WIDGETS = {"password", "password_meter"}
_extra_secret_widgets: set[str] = set()
#: names of text fields that hold a secret, for views that do not say so
SECRET_NAME = re.compile(r"(^|_)(password|passwd|passphrase|pwd|secret|r?token|(api|access|private|secret|hmac)_?key)_?\d*$")
STATUS_WIDGETS = ("statusbar", "statusbar_duration", "rotting_statusbar_duration", "project_task_state_selection")
#: fields for which Odoo has its own JavaScript step; the plain field always works
REPLACE_COLUMN = {("sale.order.line", "product_template_id"): "product_id",
                  ("purchase.order.line", "product_template_id"): "product_id"}
#: buttons that only open a web page
WEB_BUTTONS = {"action_buy_credits", "action_buy_sms_credits", "action_customer_preview", "action_go_to_website",
               "action_in_attendance_maps", "action_join_video_call", "action_open_courses", "action_open_session_manager",
               "action_out_attendance_maps", "action_preview", "action_preview_sale_order", "action_print_answers",
               "action_print_survey", "action_result_survey", "action_survey_preview_certification_template",
               "action_test_script", "action_test_survey", "action_view_speedscope", "action_visit_page",
               "action_visit_page_statistics", "l10n_in_edi_buy_iap", "open_website_url", "preview_invoice",
               "preview_self_order_app"}


def hide_widgets(names: set[str]) -> None:
    """Also hide the values of fields with these widgets."""
    global _extra_secret_widgets
    _extra_secret_widgets = set(names)


def is_secret(name: str, kind: str, widget: str = "", node: "Node | None" = None) -> bool:
    """Whether a field holds a password or key, which is never shown."""
    if widget in SECRET_WIDGETS or widget in _extra_secret_widgets:
        return True
    if node is not None and node.get("password") is not None:
        return node.flag("password")
    # with a copy button the text is there to be read, such as the key for two-factor authentication
    return kind == "char" and not widget.startswith("CopyClipboard") and bool(SECRET_NAME.search(name))


class Node:
    __slots__ = ("tag", "attrs", "children", "text", "tail")

    def __init__(self, element: ET.Element) -> None:
        self.tag = element.tag if isinstance(element.tag, str) else "#"
        self.attrs = dict(element.attrib)
        self.children = [Node(child) for child in element
                         if not (child.tag == "button" and child.get("name") in WEB_BUTTONS)]
        if self.tag == "footer":
            self._plain_send_buttons()
        if self.tag == "list":
            self.children = [part for child in self.children for part in _column_parts(child)]
        self.text = _squash(element.text)
        self.tail = _squash(element.tail)

    def _plain_send_buttons(self) -> None:
        """Odoo 18 sends a message with a widget of its own; make the hidden buttons next to it do that."""
        if not any(n.tag == "widget" and n.get("name") == "mail_composer_send_dropdown" for n in self.children):
            return
        later = "composition_mode == 'comment' and not composition_batch and scheduled_date"
        for node in self.children:
            if node.tag == "button" and node.get("name") == "action_send_mail":
                log = "not subtype_is_log" in node.get("invisible", "")
                node.attrs["invisible"] = f"{'not ' if log else ''}subtype_is_log or {later}"
        self.children.insert(0, _button(name="action_schedule_message", string=tr("Inplannen"), invisible=f"not ({later})"))

    def get(self, key: str, default: Any = None) -> Any:
        return self.attrs.get(key, default)

    def iter(self) -> Iterator["Node"]:
        yield self
        for child in self.children:
            yield from child.iter()

    def find(self, tag: str) -> "Node | None":
        return next((child for child in self.children if child.tag == tag), None)

    def full_text(self) -> str:
        parts = [self.text]
        for child in self.children:
            if child.tag not in ("field", "button", "widget"):
                parts.append(child.full_text())
            parts.append(child.tail)
        return _squash(" ".join(part for part in parts if part))

    def flag(self, key: str, default: bool = False) -> bool:
        value = self.get(key)
        return default if value is None else value not in ("0", "False", "false", "")


def _button(**attrs: str) -> Node:
    return Node(ET.Element("button", {"type": "object", **attrs}))


def _column_parts(node: Node) -> list[Node]:
    """Odoo 20 can stack fields in one ``<column>``; here each of them gets a column of its own."""
    if node.tag != "column":
        return [node]
    for part in node.children:
        for key in ("column_invisible", "optional"):
            if node.get(key):
                part.attrs.setdefault(key, node.get(key))
    return node.children


def _squash(text: str | None) -> str:
    return re.sub(r"\s+", " ", text).strip() if text else ""


def parse(xml: str) -> Node:
    return Node(ET.fromstring(xml))


def always(value: Any) -> bool:
    return value in TRUE


def _both(first: str, second: str) -> str:
    """A condition that only holds when both hold (the field appears twice)."""
    if not first or not second or first in ("0", "False") or second in ("0", "False"):
        return ""
    if always(first):
        return second
    if always(second):
        return first
    return f"({first}) and ({second})"


def _either(first: str, second: str) -> str:
    if not first or not second:
        return first or second
    return f"({first}) or ({second})"


@dataclass
class SubView:
    """The list and the form of an x2many field."""

    model: str
    fields: dict[str, "FieldInfo"]
    meta: dict[str, dict]
    list_node: Node | None = None
    form_node: Node | None = None


@dataclass
class FieldInfo:
    name: str
    meta: dict
    node: Node | None = None
    onchange: bool = False
    readonly: str = ""
    required: str = ""
    invisible: str = ""
    context: str = ""
    options: dict = field(default_factory=dict)
    widget: str = ""
    force_save: bool = False
    sub: SubView | None = None

    @property
    def type(self) -> str:
        return self.meta.get("type", "char")

    @property
    def always_invisible(self) -> bool:
        return always(self.invisible)

    @property
    def secret(self) -> bool:
        """A password: never show what it is."""
        return is_secret(self.name, self.type, self.widget, self.node)


def field_info(node: Node, meta: dict) -> FieldInfo:
    def modifier(name: str) -> str:
        value = node.get(name)
        if value is None:
            value = "True" if meta.get(name) else ""
        return "" if value in ("0", "False") else value

    invisible = node.get("invisible") or ""
    if always(node.get("column_invisible")):
        invisible = "True"
    return FieldInfo(
        name=node.get("name"), meta=meta, node=node, onchange=node.flag("on_change"),
        readonly=modifier("readonly"), required=modifier("required"), invisible=invisible,
        context=node.get("context") or "", options=expr.context(node.get("options")),
        widget=node.get("widget") or "", force_save=node.flag("force_save"))


def _merge(target: dict[str, FieldInfo], info: FieldInfo) -> None:
    current = target.get(info.name)
    if current is None:
        target[info.name] = info
        return
    if current.always_invisible and not info.always_invisible:
        current.node, current.widget, current.options = info.node, info.widget, info.options
        current.context = info.context
        current.sub = info.sub or current.sub
    current.invisible = _both(current.invisible, info.invisible)
    current.readonly = _both(current.readonly, info.readonly)
    current.required = _either(current.required, info.required)
    current.onchange = current.onchange or info.onchange
    current.force_save = current.force_save or info.force_save
    current.context = current.context or info.context
    current.sub = current.sub or info.sub


def collect_fields(root: Node, model: str, models: dict, load_views=None, depth: int = 0) -> dict[str, FieldInfo]:
    """All fields of a view, including the nested x2many views.

    ``models`` comes from ``get_views``; ``load_views(model, types, context)`` fetches
    views for x2many fields that have none of their own.
    """
    metas = (models.get(model) or {}).get("fields") or {}
    found: dict[str, FieldInfo] = {}

    def visit(node: Node) -> None:
        for child in node.children:
            if child.tag != "field":
                visit(child)
                continue
            name = child.get("name")
            meta = metas.get(name)
            if not meta:
                continue
            info = field_info(child, meta)
            inline = any(child.find(kind) is not None for kind in ("list", "form", "kanban"))
            # a many2many with its own (graphical) widget but without columns is shown as a list of names
            tags = info.widget in TAG_WIDGETS or (meta["type"] == "many2many" and info.widget and not inline)
            if meta["type"] in X2MANY and not info.always_invisible and not tags:
                info.sub = _sub_view(child, meta, models, load_views, depth)
            _merge(found, info)
            if meta["type"] not in X2MANY:
                visit(child)
    visit(root)
    return found


def _sub_view(node: Node, meta: dict, models: dict, load_views, depth: int) -> SubView | None:
    relation = meta["relation"]
    list_node, form_node, kanban = node.find("list"), node.find("form"), node.find("kanban")
    if list_node is None and form_node is None and kanban is None and load_views:
        if depth >= 2:
            return None
        loaded = load_views(relation, ["list", "form"], node.get("context"))
        list_node = parse(loaded["views"]["list"]["arch"])
        form_node = parse(loaded["views"]["form"]["arch"])
        models = loaded["models"]
    fields: dict[str, FieldInfo] = {}
    for root in (list_node, form_node, kanban if list_node is None else None):
        if root is not None:
            for info in collect_fields(root, relation, models, load_views, depth + 1).values():
                _merge(fields, info)
    metas = (models.get(relation) or {}).get("fields") or {}
    if list_node is None and kanban is not None:
        list_node = kanban
    replacement = {old: new for (model, old), new in REPLACE_COLUMN.items() if model == relation}
    for old, new in replacement.items():
        if old in fields and new in fields:
            fields[new].invisible = ""
    return SubView(relation, fields, metas, list_node, form_node)


def spec(fields: dict[str, FieldInfo], names: dict | None = None, *, invisible: bool = False) -> dict:
    """The ``specification`` that makes Odoo return exactly these fields."""
    result: dict[str, dict] = {}
    for name, info in fields.items():
        entry: dict[str, Any] = {}
        if info.type in X2MANY:
            if info.sub and (invisible or not info.always_invisible):
                entry["fields"] = spec(info.sub.fields, names, invisible=invisible)
                order = info.sub.list_node.get("default_order") if info.sub.list_node is not None else None
                if order:
                    entry["order"] = order
            elif not info.always_invisible or info.widget in TAG_WIDGETS:
                entry["fields"] = {"display_name": {}}
        elif info.type in ("many2one", "reference"):
            entry["fields"] = {} if info.always_invisible and not invisible else {"display_name": {}}
        if "fields" in entry and info.context and info.context.strip() != "{}":
            context = partial_context(info.context, names or {})
            if context:
                entry["context"] = context
        result[name] = entry
    return result


def partial_context(expression: str, names: dict) -> dict:
    """The parts of a context that are known without a record."""
    import ast
    try:
        tree = ast.parse(expression.strip(), mode="eval").body
    except (SyntaxError, ValueError):
        return {}
    if not isinstance(tree, ast.Dict):
        return {}
    result = {}
    for key, value in zip(tree.keys, tree.values):
        if not isinstance(key, ast.Constant):
            continue
        try:
            result[key.value] = expr.evaluate(ast.unparse(value), names, lenient=False)
        except expr.ExprError:
            continue
    return result


@dataclass
class Item:
    """Base class: ``hidden`` holds the conditions under which the item disappears."""

    hidden: list[str] = field(default_factory=list)


@dataclass
class FieldItem(Item):
    node: Node = None
    info: FieldInfo = None
    labels: list[tuple[str, list[str]]] = field(default_factory=list)
    suffix: str = ""
    help: str = ""

    def label(self, names: dict) -> str:
        for text, hidden in self.labels:
            if text and not any(expr.test(h, names) for h in hidden):
                return text
        return self.node.get("string") or self.info.meta.get("string") or self.info.name

    @property
    def wide(self) -> bool:
        return self.info.type in ("text", "html") or self.info.name == "tax_totals"

    @property
    def grid(self) -> bool:
        return self.info.type in X2MANY and self.info.sub is not None


@dataclass
class ButtonItem(Item):
    node: Node = None
    label: str = ""
    stat: list[Node] = field(default_factory=list)


@dataclass
class TextItem(Item):
    text: str = ""
    alert: bool = False


@dataclass
class TitleItem(Item):
    text: str = ""


@dataclass
class ColumnsItem(Item):
    columns: list[list[Item]] = field(default_factory=list)


@dataclass
class Page(Item):
    title: str = ""
    items: list[Item] = field(default_factory=list)
    name: str = ""


@dataclass
class NotebookItem(Item):
    pages: list[Page] = field(default_factory=list)


@dataclass
class Form:
    root: Node
    items: list[Item]
    header: list[ButtonItem]
    stats: list[ButtonItem]
    footer: list[ButtonItem]
    status: FieldInfo | None = None
    has_chatter: bool = False


def _own_hidden(node: Node) -> list[str]:
    values = [node.get("invisible")]
    if node.tag == "field":
        values.append(node.get("column_invisible"))
    return [value for value in values if value and value not in ("0", "False")]


def button_label(node: Node) -> str:
    special = {"cancel": tr("Annuleren"), "save": tr("Opslaan")}.get(node.get("special") or "")  # Odoo 20 leaves out the text
    return node.get("string") or node.full_text() or node.get("title") or node.get("help") or special or node.get("name") or "?"


class _FormBuilder:
    def __init__(self, root: Node, fields: dict[str, FieldInfo]) -> None:
        self.fields = fields
        self.form = Form(root, [], [], [], [], has_chatter=any(n.tag == "chatter" for n in root.iter()))
        self.labels: dict[str, list[tuple[str, list[str]]]] = {}
        self.apps: NotebookItem | None = None  #: the settings, with a tab for every app
        self._find_labels(root, [])
        self.form.items = self.block(root, [])

    def _find_labels(self, node: Node, hidden: list[str]) -> None:
        for child in node.children:
            inner = hidden + _own_hidden(child)
            if child.tag == "label" and child.get("for"):
                name = child.get("for")
                meta = self.fields[name].meta if name in self.fields else {}
                self.labels.setdefault(name, []).append(
                    (child.get("string") or child.full_text() or meta.get("string", ""), inner))
            elif child.tag != "field":
                self._find_labels(child, inner)

    def buttons(self, node: Node, hidden: list[str]) -> list[ButtonItem]:
        found = []
        for child in node.children:
            inner = hidden + _own_hidden(child)
            if any(always(h) for h in inner):
                continue
            if child.tag == "button" and (child.get("name") or child.get("special")):
                fields = [n for n in child.iter() if n.tag == "field" and n.get("name") in self.fields]
                if fields and not child.get("string"):
                    label = child.full_text() or fields[0].get("string") or \
                        self.fields[fields[0].get("name")].meta.get("string", "")
                else:
                    label = button_label(child)
                found.append(ButtonItem(inner, child, label, fields))
            elif child.tag not in ("field", "button"):
                found += self.buttons(child, inner)
        return found

    def block(self, parent: Node, hidden: list[str]) -> list[Item]:
        items: list[Item] = []
        groups: list[list[Item]] = []

        def flush() -> None:
            nonlocal groups
            if len(groups) == 1:
                items.extend(groups[0])
            elif groups:
                items.append(ColumnsItem([], groups))
            groups = []

        container = parent.tag in ("form", "sheet", "group", "notebook", "page")
        if parent.text:
            items.append(TextItem(list(hidden), parent.text))
        for node in parent.children:
            inner = hidden + _own_hidden(node)
            gone = any(always(h) for h in inner)
            if not gone and node.tag == "group":
                content = self.block(node, inner)
                if node.get("string"):
                    content.insert(0, TitleItem(list(inner), node.get("string")))
                if content and not all(isinstance(i, TitleItem) for i in content):
                    if any(isinstance(i, (ColumnsItem, NotebookItem)) or getattr(i, "grid", False)
                           or (isinstance(i, FieldItem) and i.wide) for i in content):
                        flush()
                        items.extend(content)
                    else:
                        groups.append(content)
            elif not gone:
                if node.tag not in ("#", "label", "widget"):
                    flush()
                items.extend(self.element(node, inner))
            if node.tail and container:  # text after an element belongs to the parent, even if that element is hidden
                flush()
                items.append(TextItem(list(hidden), node.tail))
            elif node.tail and items and not gone:
                last = items[-1]
                if isinstance(last, FieldItem) and len(node.tail) < 40:
                    last.suffix = _squash(f"{last.suffix} {node.tail}")
                elif isinstance(last, TextItem) and last.hidden == hidden:
                    last.text = _squash(f"{last.text} {node.tail}")
                else:
                    items.append(TextItem(list(hidden), node.tail))
        flush()
        return items

    def element(self, node: Node, hidden: list[str]) -> list[Item]:
        tag = node.tag
        if tag == "header":
            self.form.header += self.buttons(node, hidden[:-1] if _own_hidden(node) else hidden)
            for child in node.iter():
                if child.tag == "field" and child.get("widget") in STATUS_WIDGETS \
                        and child.get("name") in self.fields and not self.form.status:
                    self.form.status = self.fields[child.get("name")]
            return []
        if tag == "footer":
            self.form.footer += self.buttons(node, hidden)
            return []
        if node.get("name") == "button_box" or "oe_button_box" in (node.get("class") or ""):
            self.form.stats += self.buttons(node, hidden)
            return []
        if tag == "field":
            return self.field(node, hidden)
        if tag == "button":
            if not (node.get("name") or node.get("special")):
                return []
            return [ButtonItem(hidden, node, button_label(node))]
        if tag == "notebook":
            pages = []
            for page in node.children:
                inner = hidden + _own_hidden(page)
                if page.tag == "page" and not any(always(h) for h in inner):
                    items = self.block(page, inner)
                    if items:
                        pages.append(Page(inner, page.get("string") or page.get("name") or "?", items,
                                          page.get("name") or ""))
            return [NotebookItem(hidden, pages)] if pages else []
        if tag == "app":
            items = self.block(node, hidden)
            page = Page(hidden, node.get("string") or node.get("name") or "?", items, node.get("name") or "")
            if self.apps is None:
                self.apps = NotebookItem([], [page])
                return [self.apps]
            self.apps.pages.append(page)
            return []
        if tag == "block":
            title = [TitleItem(hidden, node.get("title"))] if node.get("title") else []
            return title + self.block(node, hidden)
        if tag == "setting":
            return self.setting(node, hidden)
        if tag == "separator":
            return [TitleItem(hidden, node.get("string"))] if node.get("string") else []
        if tag in ("chatter", "widget", "label", "templates", "control", "#", "i", "img", "br", "hr", "footer"):
            return []
        if not any(child.tag in ("field", "button", "group", "notebook", "page", "app", "block", "setting",
                                 "separator", "header") for child in node.iter()):
            text = node.full_text()
            return [TextItem(hidden, text, "alert" in (node.get("class") or ""))] if text else []
        items = self.block(node, hidden)
        if "alert" in (node.get("class") or ""):
            for item in items:
                if isinstance(item, TextItem):
                    item.alert = True
        return items

    def setting(self, node: Node, hidden: list[str]) -> list[Item]:
        items = self.block(node, hidden)
        title = node.get("string") or ""
        for item in items:
            if isinstance(item, FieldItem) and not item.help:
                item.help = node.get("help") or ""
        if title and not (items and isinstance(items[0], FieldItem) and items[0].info.type == "boolean"):
            items.insert(0, TextItem(hidden, title))
        elif title:
            items[0].labels = [(title, [])]
        return items

    def field(self, node: Node, hidden: list[str]) -> list[Item]:
        info = self.fields.get(node.get("name"))
        widget = node.get("widget") or ""
        if info is not None and info.name == "qrcode" and "secret" in self.fields:  # setting up two-factor authentication
            return [FieldItem(hidden, node, info, [(tr("QR-code"), [])])]
        if info is None or widget in SKIP_WIDGETS or widget.startswith("statusbar") or \
                (info.type == "json" and info.name not in ("analytic_distribution", "tax_totals")):
            return []
        if info.type == "binary" and (widget == "image" or info.name.startswith("image_") or info.name.startswith("avatar_")):
            return []
        return [FieldItem(hidden, node, info, self.labels.get(info.name, []), help=info.meta.get("help") or "")]


def build_form(root: Node, fields: dict[str, FieldInfo]) -> Form:
    return _FormBuilder(root, fields).form


@dataclass
class Column:
    name: str
    label: str
    meta: dict
    node: Node
    widget: str = ""
    hidden: str = ""  #: column_invisible, possibly depending on the parent record
    optional: bool = False  #: column hidden by default

    @property
    def numeric(self) -> bool:
        return self.meta.get("type") in ("integer", "float", "monetary") and not self.meta.get("selection")

    @property
    def secret(self) -> bool:
        """A password: never show what it is."""
        return is_secret(self.name, self.meta.get("type", "char"), self.widget, self.node)

    @property
    def fixed(self) -> bool:
        """Numbers and dates are never cut off."""
        return self.numeric or self.meta.get("type") in ("date", "datetime")


def list_columns(root: Node, metas: dict, model: str = "") -> list[Column]:
    columns: list[Column] = []
    nodes = [n for n in root.children if n.tag == "field"]
    if root.tag == "kanban":
        nodes = _kanban_fields(root)
    replaced = {old: new for (m, old), new in REPLACE_COLUMN.items() if m == model}
    present = {node.get("name") for node in nodes}
    for node in nodes:
        name = node.get("name")
        label = node.get("string")
        if name in replaced and replaced[name] in present:
            continue
        original = next((old for old, new in replaced.items() if new == name and old in present), None)
        if original:
            node = next(n for n in nodes if n.get("name") == name)
            label = metas.get(name, {}).get("string")
        meta = metas.get(name)
        widget = node.get("widget") or ""
        if not meta or always(node.get("column_invisible")) or always(node.get("invisible")):
            continue
        if widget in SKIP_WIDGETS or "graph" in widget or meta["type"] in (
                "binary", "properties", "properties_definition", "json"):
            if name != "analytic_distribution":
                continue
        if name.startswith("kanban_dashboard"):
            continue
        columns.append(Column(name, label or meta.get("string") or name, meta, node, widget,
                              node.get("column_invisible") or "",
                              node.get("optional") == "hide" and not original))
    if root.tag != "kanban" and len(columns) > 1 and all(c.optional for c in columns):
        columns[0].optional = False
    return columns


def _kanban_fields(root: Node) -> list[Node]:
    """Fields of a kanban card, each of them once, in the order on the card."""
    templates = root.find("templates")
    seen: set[str] = set()
    result = []
    card = [n for n in (templates.iter() if templates is not None else []) if n.tag == "t" and
            n.get("t-name") in ("card", "kanban-box")]
    for part in card or [root]:
        for node in part.iter():
            if node.tag == "field" and node.get("name") not in seen:
                seen.add(node.get("name"))
                result.append(node)
    result.sort(key=lambda n: n.get("name") not in ("name", "display_name", "complete_name"))
    return result


def _js_condition(text: str) -> str:
    text = re.sub(r"record\.(\w+)\??\.(raw_value|value)", r"\1", text)
    text = text.replace("===", "==").replace("!==", "!=").replace("&&", " and ").replace("||", " or ")
    text = text.replace("widget.editable", "True").replace("selection_mode", "False")
    return re.sub(r"!(?!=)", " not ", text).strip()


def kanban_buttons(root: Node) -> list[ButtonItem]:
    """Buttons and links on kanban cards, with their conditions."""
    found: list[ButtonItem] = []

    def visit(node: Node, hidden: list[str]) -> None:
        previous = ""
        for child in node.children:
            inner = hidden + _own_hidden(child)
            if child.get("t-if"):
                previous = _js_condition(child.get("t-if"))
                inner = inner + [f"not ({previous})"]
            elif child.get("t-elif"):
                condition = _js_condition(child.get("t-elif"))
                inner = inner + [f"({previous}) or not ({condition})"]
                previous = f"({previous}) or ({condition})"
            elif "t-else" in child.attrs and previous:
                inner = inner + [previous]
            if child.tag in ("a", "button") and child.get("name") and child.get("type") in ("object", "action"):
                item = ButtonItem(inner, child, button_label(child),
                                  [n for n in child.iter() if n.tag == "field"])
                found.append(item)
            else:
                visit(child, inner)
    templates = root.find("templates")
    if templates is not None:
        visit(templates, [])
    unique, seen = [], set()
    for item in found:
        key = (item.node.get("name"), item.node.get("context"), item.label)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def card_label(node: Node, names: dict) -> str:
    """Button text on a card, taking t-if/t-else inside it into account."""
    parts = [node.text]
    previous = False
    for child in node.children:
        show = True
        if child.get("t-if"):
            show = previous = expr.test(_js_condition(child.get("t-if")), names, True)
        elif child.get("t-elif"):
            show = not previous and expr.test(_js_condition(child.get("t-elif")), names, True)
            previous = previous or show
        elif "t-else" in child.attrs:
            show = not previous
        if show:
            if child.tag == "field":
                value = names.get(child.get("name"))
                parts.append(str(value) if value not in (None, False) and not isinstance(value, (list, dict)) else "")
            else:
                parts.append(card_label(child, names))
        parts.append(child.tail)
    return _squash(" ".join(p for p in parts if p))


@dataclass
class Filter:
    name: str
    label: str
    domain: str = ""
    context: str = ""
    group: int = 0
    group_by: str = ""
    date: str = ""
    default_period: str = ""
    invisible: str = ""
    years: tuple[int, int] = (-2, 0)  #: which periods a date filter offers, relative to today
    months: tuple[int, int] = (-2, 0)
    options: list["Filter"] = field(default_factory=list)  #: extra choices of a date filter


@dataclass
class SearchField:
    name: str
    label: str
    meta: dict
    filter_domain: str = ""
    operator: str = ""


@dataclass
class PanelField:
    """A part of the search panel next to a list."""

    name: str
    label: str
    type: str
    multi: bool  #: several values at once, or one category
    counters: bool
    expand: bool  #: also show values without records
    hierarchize: bool
    limit: int | None
    domain: str
    group_by: str


@dataclass
class Search:
    fields: list[SearchField] = field(default_factory=list)
    panel: list[PanelField] = field(default_factory=list)
    filters: list[Filter] = field(default_factory=list)
    groups: list[Filter] = field(default_factory=list)


def _panel_field(node: Node, metas: dict) -> PanelField:
    meta, limit = metas[node.get("name")], node.get("limit") or "200"
    return PanelField(node.get("name"), node.get("string") or meta["string"], meta["type"], node.get("select") == "multi",
                      node.flag("enable_counters"), node.flag("expand"), node.flag("hierarchize", True),
                      int(limit) if limit.isdigit() else None, node.get("domain") or "[]", node.get("groupby") or "")


def build_search(root: Node, metas: dict) -> Search:
    search = Search()
    group = 0

    def visit(node: Node) -> None:
        nonlocal group
        for child in node.children:
            if child.tag == "searchpanel":
                search.panel = [_panel_field(n, metas) for n in child.children if n.tag == "field"
                                and n.get("name") in metas and not always(n.get("invisible"))]
                if any(part.domain != "[]" for part in search.panel):  # as in the browser: the counts would be wrong
                    for part in search.panel:
                        part.counters = part.counters and part.multi
                continue
            if child.tag in ("separator", "group"):
                group += 1
                visit(child)
                if child.tag == "group":
                    group += 1
            elif child.tag == "field" and child.get("name") in metas:
                if always(child.get("invisible")):
                    continue
                meta = metas[child.get("name")]
                search.fields.append(SearchField(child.get("name"), child.get("string") or meta["string"], meta,
                                                 child.get("filter_domain") or "", child.get("operator") or ""))
            elif child.tag == "filter":
                group_by = expr.context(child.get("context")).get("group_by")
                subject = child.get("date") or (group_by if isinstance(group_by, str) else "")
                label = child.get("string") or (metas.get(subject.split(":")[0]) or {}).get("string") or \
                    child.get("help") or child.get("name") or "?"
                item = Filter(child.get("name") or label, label, child.get("domain") or "",
                              child.get("context") or "", group, date=child.get("date") or "",
                              default_period=child.get("default_period") or "", invisible=child.get("invisible") or "")
                if item.date and item.date not in metas:
                    continue  # a field that this user may not see
                if item.date:
                    item.years = int(child.get("start_year") or -2), int(child.get("end_year") or 0)
                    item.months = int(child.get("start_month") or -2), int(child.get("end_month") or 0)
                    item.options = [Filter(n.get("name") or "", n.get("string") or n.get("name") or "", n.get("domain") or "")
                                    for n in child.children if n.tag == "filter"]
                if group_by and not item.domain.strip("[] "):
                    item.group_by = group_by if isinstance(group_by, str) else ",".join(group_by)
                    if (metas.get(item.group_by) or {}).get("type") == "properties":
                        continue  # these can only be grouped by one property, not as a whole
                    search.groups.append(item)
                else:
                    search.filters.append(item)
    visit(root)
    return search
