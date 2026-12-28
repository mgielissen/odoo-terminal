"""Lines (x2many) inside a form: showing, entering, adding, deleting."""

from __future__ import annotations

from typing import Any

from .. import arch, expr
from ..arch import Column, FieldInfo, FieldItem
from ..i18n import tr
from ..record import Lines, Record
from ..values import clean, clip, display, pad
from .list import decoration, fit_columns, select_records

SECTIONS = ("line_section", "line_subsection", "line_note")


class GridMixin:
    def grid_state(self, item: FieldItem) -> dict:
        return self.grids.setdefault(id(item), {"row": 0, "col": 0, "top": 0, "left": 0})

    def grid_lines(self, item: FieldItem) -> Lines:
        lines = self.record.data.get(item.info.name)
        if not isinstance(lines, Lines):
            lines = self.record.data[item.info.name] = Lines(self.record, item.info)
        return lines

    def grid_columns(self, item: FieldItem, names: dict) -> list[Column]:
        """Visible columns; in a narrow window the description next to the product is dropped."""
        columns = self._all_columns(item, names)
        present = {column.name for column in columns}
        if self.app.term.size[1] < 120 and {"product_id", "name"} <= present:
            columns = [column for column in columns if column.name not in ("name", "label")]
        elif {"name", "label"} <= present:  # Odoo 20 shows one of the two, depending on the kind of line
            columns = [column for column in columns if column.name != "label"]
        if not any(self._section(line) for line in self.grid_lines(item).records):
            columns = [column for column in columns if column.name != "section_qty"]
        return columns

    def _all_columns(self, item: FieldItem, names: dict) -> list[Column]:
        sub = item.info.sub
        if sub.list_node is None:
            meta = {"type": "char", "string": tr("Naam")}
            return [Column("display_name", tr("Naam"), meta, arch.parse('<field name="display_name" readonly="1"/>'))]
        scope = {**names, "parent": names}
        return [c for c in arch.list_columns(sub.list_node, sub.meta, sub.model)
                if not c.optional and not expr.test(c.hidden, scope)] or \
            arch.list_columns(sub.list_node, sub.meta, sub.model)[:3]

    def _editable_list(self, item: FieldItem) -> bool:
        root = item.info.sub.list_node
        return root is not None and bool(root.get("editable")) and not self.grid_readonly(item)

    def grid_readonly(self, item: FieldItem) -> bool:
        return self.is_readonly(self.record, item.info, item.node)

    def _section(self, line: Record) -> bool:
        return line.data.get("display_type") in SECTIONS

    def cell_editable(self, item: FieldItem, line: Record, column: Column) -> bool:
        if not self._editable_list(item) or column.name not in line.fields:
            return False
        if expr.test(column.node.get("invisible"), line.names()):
            return False
        return not self.is_readonly(line, line.fields[column.name], column.node)

    def _cell_text(self, line: Record, column: Column) -> str:
        if column.name not in line.fields:
            return ""
        if expr.test(column.node.get("invisible"), line.names()):
            return ""
        info = line.fields[column.name]
        if column.name == "product_id" and not line.data.get("product_id") and line.data.get("name"):
            return clean(line.data["name"])
        if not column.secret and column.meta.get("type") in ("text", "html", "char") and isinstance(line.data.get(column.name), str):
            return display(line.data[column.name], column.meta, self.app.locale)
        return self.text_value(line, info, column.node)

    def place_grid(self, cells: list, item: FieldItem, y: int, x: int, w: int, names: dict) -> int:
        from .form import Cell
        lines = self.grid_lines(item)
        state = self.grid_state(item)
        room = max(4, self.height - 8)
        shown = max(1, min(len(lines.records), room))
        state["room"] = shown
        state["row"] = max(0, min(state["row"], len(lines.records) - 1))
        state["top"] = max(0, min(max(state["row"] - shown + 1, state["top"]), state["row"]))
        lines.ensure(lines.records[state["top"]:state["top"] + shown])
        columns = state["columns"] = self.grid_columns(item, names)
        state["col"] = max(0, min(state["col"], len(columns) - 1))
        cells.append(Cell("grid", item, y, x, w, shown + 2, clean(item.label(names))))
        return y + shown + 2 + 1

    def focus_span(self, cell) -> tuple[int, int]:
        if cell.kind != "grid":
            return cell.y, cell.y + cell.h - 1
        state = self.grid_state(cell.item)
        row = cell.y + 2 + state["row"] - state["top"]
        return (cell.y if state["row"] == state["top"] else row), min(row + 1, cell.y + cell.h)

    def draw_grid(self, term, cell, shift: int, low: int, high: int) -> None:
        item, state = cell.item, self.grid_state(cell.item)
        lines, columns = self.grid_lines(item), state["columns"]
        focused = cell is self.focused
        shown = lines.records[state["top"]:state["top"] + state["room"]]

        def put(row: int, column: int, text: str, style: str, limit: int | None = None) -> None:
            if low <= row < high:
                term.put(row, column, text, style, limit)
        y, x = cell.y + shift, cell.x
        count = len(lines.records)
        info = f"{cell.label} ({count})"
        if count > len(shown):
            number = state["row"] + 1
            info += "  " + tr("regel {number} van {count}", number=number, count=count)
        put(y, x, info, "title" if focused else "bright", cell.w)
        texts = {line.key: [self._cell_text(line, c) for c in columns] for line in shown if not self._section(line)}
        samples = [[clip(t, 40) for t in row] for row in texts.values()] or [[""] * len(columns)]
        room = cell.w - 4
        state["left"] = max(0, min(state["left"], len(columns) - 1))
        while True:
            sizes, more = fit_columns([clean(c.label) for c in columns], samples, [c.fixed for c in columns], room, state["left"])
            visible = [index for index, _ in sizes]
            if state["col"] in visible or state["left"] >= state["col"]:
                break
            state["left"] += 1
        if state["col"] not in visible:
            state["left"] = max(0, state["col"] - 1)
            sizes, more = fit_columns([clean(c.label) for c in columns], samples, [c.fixed for c in columns], room, state["left"])
        position = x + 3
        for index, size in sizes:
            put(y + 1, position, pad(clean(columns[index].label), size, right=columns[index].numeric), "head")
            position += size + 1
        if more:
            put(y + 1, x + cell.w - 1, "»", "bright")
        if not shown:
            hint = tr("(geen regels)") if self.grid_readonly(item) else tr("(geen regels - F6 voegt toe)")
            put(y + 2, x + 3, hint, "cursor" if focused else "dim")
        for number, line in enumerate(shown):
            self._draw_line(term, put, item, line, y + 2 + number, x, cell.w, state, sizes, columns,
                            texts.get(line.key), focused and state["top"] + number == state["row"], low, high)

    def _draw_line(self, term, put, item, line, y, x, w, state, sizes, columns, texts, current, low, high):
        number = self.grid_lines(item).records.index(line) + 1
        mark = "*" if line.dirty else " "
        put(y, x - 1 if x else x, f"{number:>3}{mark}", "bright" if current else "dim")
        x += 3
        if texts is None:
            kind = line.data.get("display_type")
            text = ("  " if kind == "line_note" else "") + clean(line.data.get("name") or tr("(leeg)"))
            if current and self.editing:
                if low <= y < high:
                    self.editing.draw(term, y, x, w - 5)
                return
            put(y, x, pad(text, w - 4) if current else clip(text, w - 4),
                "cursor" if current else "dim" if kind == "line_note" else "bright")
            return
        names = line.names()
        root = item.info.sub.list_node
        base = (decoration(root, names) if root is not None else "") or "value"
        for index, size in sizes:
            column = columns[index]
            here = current and index == state["col"]
            if here and self.editing:
                room = max(size, min(24, w - (x - 1) - 1)) if index == sizes[-1][0] else size
                if low <= y < high:
                    self.editing.draw(term, y, x, room)
                x += size + 1
                continue
            style = decoration(column.node, names) or base
            if here:
                style = "cursor"
            elif current and self.cell_editable(item, line, column):
                style = "field"
            put(y, x, pad(texts[index], size, right=column.numeric), style)
            x += size + 1

    def _grid_item(self) -> FieldItem | None:
        cell = self.focused
        return cell.item if cell is not None and cell.kind == "grid" else None

    def current_line(self, item: FieldItem) -> Record | None:
        records, row = self.grid_lines(item).records, self.grid_state(item)["row"]
        return records[row] if 0 <= row < len(records) else None

    def enter_grid(self, item: FieldItem, step: int) -> None:
        state, records = self.grid_state(item), self.grid_lines(item).records
        state["row"] = 0 if step > 0 else max(0, len(records) - 1)
        state["col"] = 0
        line = self.current_line(item)
        if line is not None:
            state["col"] = next((i for i, c in enumerate(state.get("columns") or [])
                                 if self.cell_editable(item, line, c)), 0)

    def _next_cell(self, item: FieldItem, step: int) -> bool:
        """Next input cell, on another line if needed. ``False`` at the end."""
        state, records = self.grid_state(item), self.grid_lines(item).records
        columns = state["columns"]
        row, col = state["row"], state["col"] + step
        while 0 <= row < len(records):
            while 0 <= col < len(columns):
                if self._section(records[row]) or self.cell_editable(item, records[row], columns[col]):
                    state["row"], state["col"] = row, col
                    return True
                col += step
            row += step
            col = 0 if step > 0 else len(columns) - 1
            if 0 <= row < len(records) and self._section(records[row]):
                col = 0
        return False

    def handle_grid(self, cell, key: str) -> bool:
        """Process a key in the lines; ``False`` leaves it to the form."""
        item, state = cell.item, self.grid_state(cell.item)
        lines = self.grid_lines(item)
        line = self.current_line(item)
        if key == "DOWN" and state["row"] + 1 < len(lines.records):
            state["row"] += 1
        elif key == "UP" and state["row"] > 0:
            state["row"] -= 1
        elif key in ("LEFT", "RIGHT"):
            state["col"] = max(0, min(len(state["columns"]) - 1, state["col"] + (1 if key == "RIGHT" else -1)))
            state["left"] = min(state["left"], max(0, state["col"] - 1))
        elif key == "HOME":
            state["row"] = state["left"] = 0
        elif key == "END":
            state["row"] = max(0, len(lines.records) - 1)
        elif key in ("TAB", "BTAB"):
            if not (self._editable_list(item) and self._next_cell(item, 1 if key == "TAB" else -1)):
                return False
        elif key == "F6":
            self.add_line(item)
        elif key == "INS":
            self.choose_line(item)
        elif line is None:
            if key == "ENTER":
                self.add_line(item)
            else:
                return False
        elif key == "DEL":
            self.remove_line(item, line)
        elif key == "^O":
            self.open_line(item, line)
        elif key in ("^P", "^V"):
            step = -1 if key == "^P" else 1
            if self.grid_readonly(item) or not lines.move(line, step):
                self.app.say(tr("Deze regel kan niet worden verplaatst."), "warn")
            else:
                state["row"] += step
        elif key in ("ENTER", "F4", " ", "BACK") or len(key) == 1:
            self._cell_key(item, line, key)
        else:
            return False
        return True

    def _cell_key(self, item: FieldItem, line: Record, key: str) -> None:
        state = self.grid_state(item)
        if self._section(line):
            if not self._editable_list(item):
                self.app.say(tr("Deze regel is alleen-lezen."), "warn")
            elif key in ("ENTER", "BACK"):
                self.start_edit(line, line.fields["name"])
            elif len(key) == 1:
                self.start_edit(line, line.fields["name"], key)
            return
        column = state["columns"][state["col"]]
        if not self.cell_editable(item, line, column):
            if key in ("ENTER", "F4"):
                self.open_line(item, line)
            else:
                self.app.say(tr("Dit vak is alleen-lezen."), "warn")
            return
        info: FieldInfo = line.fields[column.name]
        self.change_cell(line, info, key)

    def after_cell(self, cell, key: str) -> None:
        """Continue after a cell has been confirmed."""
        item, state = cell.item, self.grid_state(cell.item)
        state["columns"] = self.grid_columns(item, self.record.names())
        if key in ("ENTER", "TAB"):
            if not self._next_cell(item, 1):
                if key == "ENTER" and self._can_add(item):
                    self.add_line(item)
                else:
                    self._step(1)
        elif key == "BTAB":
            if not self._next_cell(item, -1):
                self._step(-1)
        else:
            self.handle(key)

    def _can_add(self, item: FieldItem) -> bool:
        root = item.info.sub.list_node
        return not self.grid_readonly(item) and (root is None or root.flag("create", True))

    def _creators(self, item: FieldItem) -> list[arch.Node]:
        root = item.info.sub.list_node
        names = {**self.record.names(), "parent": self.record.names()}
        return [node for control in (root.children if root is not None else []) if control.tag == "control"
                for node in control.children if node.tag == "create" and not expr.test(node.get("invisible"), names)]

    def choose_line(self, item: FieldItem) -> None:
        """Ask what kind of line it will be: ordinary, section, note."""
        creators = self._creators(item) if self._can_add(item) else []
        if len(creators) < 2:
            self.add_line(item)
            return
        index = self.app.choose(tr("Toevoegen"), [(i + 1, clean(n.get("string") or tr("Regel"))) for i, n in enumerate(creators)])
        if index:
            self.add_line(item, creators[index - 1])

    def add_line(self, item: FieldItem, creator: arch.Node | None = None) -> None:
        lines, state = self.grid_lines(item), self.grid_state(item)
        if not self._can_add(item):
            self.app.say(tr("Hier kunnen geen regels worden toegevoegd."), "warn")
            return
        if item.info.type == "many2many":
            rows = select_records(self.app, lines.model, self._pick_domain(item), lines.context(),
                                  clean(item.label(self.record.names())), multi=True)
            if rows:
                lines.link(rows)
                state["row"] = len(lines.records) - 1
            return
        context: dict = {}
        chosen = creator or next(iter(self._creators(item)), None)
        if chosen is not None:
            context = expr.context(chosen.get("context"), {**self.record.names(), "parent": self.record.names()})
        sub = item.info.sub
        if not self._editable_list(item) and sub.form_node is None:
            self._add_standalone(item, context)
            return
        before = self.record.snapshot()
        line = lines.new(context)
        state["row"] = len(lines.records) - 1
        state["left"] = 0
        if self._editable_list(item):
            state["columns"] = self.grid_columns(item, self.record.names())
            state["col"] = next((i for i, c in enumerate(state["columns"]) if self.cell_editable(item, line, c)), 0)
            self.record.dirty = True
        else:
            from .form import LineScreen
            screen = LineScreen(self.app, self, line, before)
            self.app.open(screen)
            if screen.accepted and line in lines.records:
                if not line.dirty:
                    line.dirty = True
                    lines.notify()

    def _pick_domain(self, item: FieldItem) -> list:
        known = [line.id for line in self.grid_lines(item).records if line.id]
        return expr.join(self.record.field_domain(item.info.name), [["id", "not in", known]] if known else [])

    def _add_standalone(self, item: FieldItem, context: dict) -> None:
        """Lines without an input screen of their own are added as a separate record."""
        from .form import edit_record
        if (self.record.dirty or not self.record.id) and not self.save():
            return
        inverse = item.info.meta.get("relation_field")
        lines = self.grid_lines(item)
        defaults = {**self.record.field_context(item.info.name), **context}
        if inverse:
            defaults[f"default_{inverse}"] = self.record.id
        if edit_record(self.app, lines.model, None, defaults, clean(item.label(self.record.names()))):
            self.reload()
            self.grid_state(item)["row"] = len(self.grid_lines(item).records) - 1

    def remove_line(self, item: FieldItem, line: Record) -> None:
        root = item.info.sub.list_node
        if self.grid_readonly(item) or (root is not None and not root.flag("delete", True)):
            self.app.say(tr("Deze regel kan niet worden verwijderd."), "warn")
            return
        if line.id or line.dirty:
            number = self.grid_state(item)["row"] + 1
            if not self.app.confirm(tr("Regel {number} ontkoppelen?", number=number) if item.info.type == "many2many" else
                                    tr("Regel {number} verwijderen?", number=number)):
                return
        self.grid_lines(item).remove(line)

    def open_line(self, item: FieldItem, line: Record) -> None:
        from .form import LineScreen, edit_record
        sub, lines = item.info.sub, self.grid_lines(item)
        if item.info.type == "many2many" or (sub.form_node is None and not (sub.list_node is not None and sub.list_node.get("editable"))):
            if not line.id:
                self.app.say(tr("Sla het record eerst op."), "warn")
                return
            if (self.record.dirty and not self.save()):
                return
            edit_record(self.app, lines.model, line.id, lines.context(), clean(item.label(self.record.names())))
            self.reload()
            return
        before = self.record.snapshot()
        self.app.open(LineScreen(self.app, self, line, before))

    def line_actions(self) -> list[tuple[Any, str]]:
        item = self._grid_item()
        line = self.current_line(item) if item else None
        target = item or self._line_target()
        creators = self._creators(target) if target is not None and self._can_add(target) else []
        extra: list[tuple[Any, str]] = [(("add", target, node), clean(node.get("string") or tr("Regel toevoegen")))
                                        for node in creators] if len(creators) > 1 else []
        if line is None or item.info.sub.list_node is None:
            return extra
        names = line.names()
        return extra + [(("line", node, item.info.name, self.grid_state(item)["row"]), clean(arch.button_label(node)))
                for node in item.info.sub.list_node.children
                if node.tag == "button" and node.get("name") and not expr.test(node.get("invisible"), names)
                and not expr.test(node.get("column_invisible"), names)]

    def run_line_action(self, choice: tuple) -> None:
        _, node, name, row = choice
        if (self.record.dirty or not self.record.id) and not self.save():
            return
        records = self.record.data[name].records
        if row < len(records):
            self._execute(node, records[row].model, [records[row].id], records[row].names())
