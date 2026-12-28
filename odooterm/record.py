"""Edit records the way the web client does: onchange, lines, saving.

A :class:`Record` remembers the values of the server and the changes of the user.
A :class:`Lines` is the content of an x2many field: the lines themselves plus the
commands (add, change, delete, link) for the server.
"""

from __future__ import annotations

import itertools
from typing import Any, Callable

from . import expr
from .arch import FieldInfo, spec
from .i18n import tr
from .rpc import OdooError, ServerError, Session
from .values import X2MANY, clean, html_to_text

CREATE, UPDATE, DELETE, UNLINK, LINK, CLEAR, SET = range(7)
_ids = itertools.count(1)


class Invalid(OdooError):
    """Required fields are empty."""

    def __init__(self, labels: list[str]) -> None:
        super().__init__(tr("Verplicht:") + " " + ", ".join(labels))
        self.labels = labels


def _strip_context(context: dict) -> dict:
    return {key: value for key, value in context.items()
            if not key.startswith(("default_", "search_default_")) and not key.endswith("_view_ref")}


class Record:
    def __init__(self, session: Session, model: str, fields: dict[str, FieldInfo], *, id: int | None = None,
                 context: dict | None = None, parent: "Record | None" = None, lines: "Lines | None" = None,
                 warn: Callable[[str], None] | None = None) -> None:
        self.session = session
        self.model = model
        self.fields = fields
        self.id = id
        self.virtual = f"virtual_{next(_ids)}"
        self.context = dict(context or {})
        self.parent = parent
        self.lines = lines
        self.warn = warn or (parent.warn if parent else lambda message: None)
        self.data: dict[str, Any] = {}
        self.changed: dict[str, None] = {}
        self.dirty = False
        self.loaded = id is None
        self._names: dict | None = None

    @property
    def key(self) -> int | str:
        return self.id or self.virtual

    def base_names(self) -> dict:
        context = {**self.session.context, **self.context}
        return {"context": context, "uid": self.session.uid,
                "allowed_company_ids": self.session.company_ids,
                "companies": {"active_id": (self.session.company_ids or [False])[0],
                              "allowed_ids": self.session.company_ids, "has": False},
                "current_company_id": (self.session.company_ids or [False])[0],
                **{key: context.get(key, False) for key in ("active_id", "active_ids", "active_model")}}

    def spec(self, invisible: bool = False) -> dict:
        return spec(self.fields, self.base_names(), invisible=invisible)

    def load(self) -> "Record":
        rows = self.session.call(self.model, "web_read", [self.id], self.spec(),
                                 context={**self.context, "bin_size": True})
        if not rows:
            raise ServerError(tr("Dit record bestaat niet (meer) of is niet toegankelijk."))
        self.reset(rows[0])
        return self

    def load_new(self, parent_changes: dict | None = None) -> "Record":
        """Fill a new record with the default values of Odoo."""
        response = self.session.call(self.model, "onchange", [], parent_changes or {}, [], self.spec(True),
                                     context=self.context)
        self._show_warning(response)
        values = response.get("value") or {}
        for name, info in self.fields.items():
            values.setdefault(name, [] if info.type in X2MANY else False)
        self.reset(values)
        return self

    def reset(self, values: dict) -> None:
        self.data = {}
        self.changed = {}
        self.dirty = False
        self.loaded = True
        self.apply(values)

    def apply(self, values: dict) -> list[str]:
        """Process values from the server; returns the names of the changed fields."""
        names = []
        for name, value in values.items():
            info = self.fields.get(name)
            if info is None:
                continue
            names.append(name)
            if info.type in X2MANY:
                value = value or []
                commands = bool(value) and isinstance(value[0], (list, tuple))
                lines = self.data.get(name)
                if not isinstance(lines, Lines):
                    lines = self.data[name] = Lines(self, info)
                    if not commands:
                        lines.fill(value)
                if commands:
                    lines.apply(value)
            else:
                self.data[name] = value
        self.touch()
        return names

    def touch(self) -> None:
        self._names = None

    def _show_warning(self, response: dict) -> None:
        warning = response.get("warning")
        if warning:
            self.warn("\n".join(p for p in (warning.get("title"), html_to_text(warning.get("message"))) if p))

    def names(self) -> dict:
        """Names against which ``invisible``/``readonly``/``domain`` are evaluated."""
        if self._names is None:
            names = self.base_names()
            for name, info in self.fields.items():
                value = self.data.get(name, False)
                if isinstance(value, Lines):
                    names[name] = [line.key for line in value.records]
                elif isinstance(value, dict) and info.type == "many2one":
                    names[name] = value.get("id") or False
                elif isinstance(value, dict) and info.type == "reference":
                    ref = value.get("id")
                    names[name] = f"{ref['model']},{ref['id']}" if isinstance(ref, dict) else ref or False
                else:
                    names[name] = value
            names["id"] = self.id or False
            self._names = names
        if self.parent is not None:
            self._names["parent"] = self.parent.names()
        return self._names

    def readonly(self, name: str) -> bool:
        return expr.test(self.fields[name].readonly, self.names())

    def required(self, name: str) -> bool:
        return expr.test(self.fields[name].required, self.names())

    def field_context(self, name: str) -> dict:
        base = _strip_context(self.context)
        return {**base, **expr.context(self.fields[name].context, self.names())}

    def field_domain(self, name: str) -> list:
        info = self.fields[name]
        domain = info.node.get("domain") if info.node is not None else None
        names = self.names()
        # Virtual lines do not exist on the server yet
        names = {key: [i for i in value if isinstance(i, int)]
                 if isinstance(value, list) and isinstance(self.data.get(key), Lines) else value
                 for key, value in names.items()}
        return expr.domain(domain if domain else info.meta.get("domain"), names)

    def set(self, name: str, value: Any, *, onchange: bool = True) -> None:
        """Change a field and let Odoo recompute the fields that depend on it."""
        self.set_many({name: value}, onchange=onchange)

    def set_many(self, values: dict[str, Any], *, onchange: bool = True) -> None:
        before = self.snapshot()
        self.dirty = True
        try:
            for name, value in values.items():
                self.data[name] = value
                self.changed[name] = None
            self.touch()
            if onchange:
                self._onchange([name for name in values if self.fields[name].onchange])
            if self.parent is not None and self.lines is not None:
                self.lines.notify()
        except Exception:
            self.restore(before)
            raise

    def _onchange(self, names: list[str]) -> None:
        if not names:
            return
        values = self.changes(readonly=True)
        self._add_parent(values, readonly=True)
        context = dict(self.context)
        if len(names) == 1:
            context.update(expr.context(self.fields[names[0]].context, self.names()))
        response = self.session.call(self.model, "onchange", [self.id] if self.id else [], values, names,
                                     self.spec(True), context=context)
        self._show_warning(response)
        for name in self.apply(response.get("value") or {}):
            self.changed[name] = None

    def _add_parent(self, values: dict, readonly: bool = False) -> None:
        inverse = self.lines.info.meta.get("relation_field") if self.lines is not None else None
        if inverse and self.parent is not None:
            values[inverse] = self.parent.changes(readonly=readonly)
            if self.parent.id:
                values[inverse]["id"] = self.parent.id

    def changes(self, readonly: bool = False) -> dict:
        """Changes in the shape ``web_save`` and ``onchange`` expect."""
        names = self.changed if self.id else dict.fromkeys(list(self.data) + list(self.changed))
        result = {}
        for name in names:
            info = self.fields.get(name)
            if info is None or name == "id":
                continue
            if not readonly and not info.force_save and self.readonly(name):
                continue
            value = self.data.get(name, False)
            if isinstance(value, Lines):
                commands = value.commands(readonly)
                if commands or not self.id or readonly:
                    result[name] = commands
            else:
                result[name] = server_value(info, value)
        return result

    def missing(self) -> list[str]:
        """Names of required fields that are still empty."""
        result = []
        for name, info in self.fields.items():
            if info.type in ("boolean", "integer", "float", "monetary"):
                continue
            value = self.data.get(name)
            if isinstance(value, Lines):
                bad = any(line.dirty and line.missing() for line in value.records)
                if not bad and value.records:
                    continue
                if not bad and not self.required(name):
                    continue
            elif value or not self.required(name):
                continue
            if expr.test(info.invisible, self.names()):
                continue
            result.append(name)
        return result

    def label(self, name: str) -> str:
        info = self.fields[name]
        return clean((info.node.get("string") if info.node is not None else None) or info.meta.get("string") or name)

    def missing_labels(self) -> list[str]:
        labels = []
        for name in self.missing():
            value = self.data.get(name)
            detail = []
            if isinstance(value, Lines):
                for number, line in enumerate(value.records, 1):
                    for missing in line.missing() if line.dirty else []:
                        table, field = self.label(name), line.label(missing)
                        detail.append(tr("{table} regel {number}: {field}", table=table, number=number, field=field))
            labels += detail or [self.label(name)]
        return labels

    @property
    def has_changes(self) -> bool:
        return self.dirty

    def save(self) -> bool:
        """Save. Returns ``False`` if there was nothing to save."""
        for value in self.data.values():
            if isinstance(value, Lines):
                value.abandon()
        labels = self.missing_labels()
        if labels:
            raise Invalid(labels)
        values = self.changes()
        if self.id and not values:
            self.dirty = False
            return False
        rows = self.session.call(self.model, "web_save", [self.id] if self.id else [], values, self.spec(),
                                 context=self.context)
        if not rows:
            raise ServerError(tr("Het record is opgeslagen maar kon niet worden teruggelezen."))
        self.id = rows[0]["id"]
        self.reset(rows[0])
        return True

    def snapshot(self) -> tuple:
        data = {name: value.snapshot() if isinstance(value, Lines) else value for name, value in self.data.items()}
        return data, dict(self.changed), self.dirty

    def restore(self, state: tuple) -> None:
        data, changed, self.dirty = state
        restored = {}
        for name, value in data.items():
            if isinstance(value, _LinesState):
                value.lines.restore(value)
                value = value.lines
            restored[name] = value
        self.data, self.changed = restored, dict(changed)
        self.touch()


def server_value(info: FieldInfo, value: Any) -> Any:
    kind = info.type
    if kind == "many2one":
        return (value.get("id") or False) if isinstance(value, dict) else value or False
    if kind == "reference":
        if isinstance(value, dict):
            ref = value.get("id")
            return f"{ref['model']},{ref['id']}" if isinstance(ref, dict) else ref or False
        return value or False
    if kind == "many2one_reference":
        return value.get("id", 0) if isinstance(value, dict) else value or 0
    if kind in ("char", "text", "html"):
        return value if value not in ("", None) else False
    return value


class _LinesState:
    def __init__(self, lines: "Lines") -> None:
        self.lines = lines
        self.records = list(lines.records)
        self.ops = [list(op) for op in lines.ops]
        self.states = [(line, line.snapshot()) for line in lines.records if line.loaded]


class Lines:
    """Content of a one2many or many2many field."""

    def __init__(self, owner: Record, info: FieldInfo) -> None:
        self.owner = owner
        self.info = info
        self.records: list[Record] = []
        self.ops: list[list] = []

    def __len__(self) -> int:
        return len(self.records)

    def __iter__(self):
        """Lines as dicts, so they can be shown like any x2many value."""
        for line in self.records:
            yield {"id": line.id, "display_name": line.data.get("display_name", "")}

    def __bool__(self) -> bool:
        return bool(self.records)

    @property
    def model(self) -> str:
        return self.info.meta["relation"]

    @property
    def fields(self) -> dict[str, FieldInfo]:
        if self.info.sub:
            return self.info.sub.fields
        return {"display_name": FieldInfo("display_name", {"type": "char", "string": tr("Naam"), "readonly": True},
                                          readonly="True")}

    def context(self) -> dict:
        return self.owner.field_context(self.info.name)

    def _record(self, id: int | None = None, values: dict | None = None) -> Record:
        line = Record(self.owner.session, self.model, self.fields, id=id, parent=self.owner, lines=self)
        line.context = _strip_context(self.owner.context)
        if values is not None:
            for name, info in self.fields.items():
                if id is None:
                    values.setdefault(name, [] if info.type in X2MANY else False)
            line.reset(values)
        return line

    def fill(self, values: list) -> None:
        self.records = []
        for value in values:
            if isinstance(value, dict):
                complete = len(value) > 1 or set(self.fields) <= set(value)
                self.records.append(self._record(value["id"], value if complete else None))
            else:
                self.records.append(self._record(int(value)))

    def ensure(self, records: list[Record] | None = None) -> None:
        """Fetch lines of which only the id is known."""
        todo = [line for line in (self.records if records is None else records) if not line.loaded and line.id]
        if not todo:
            return
        rows = self.owner.session.call(self.model, "web_read", [line.id for line in todo],
                                       spec(self.fields, self.owner.base_names()), context=self.context())
        found = {row["id"]: row for row in rows}
        for line in todo:
            line.reset(found.get(line.id, {"id": line.id}))
        self.owner.touch()

    def _find(self, key) -> Record | None:
        return next((line for line in self.records if key in (line.id, line.virtual)), None)

    def _has(self, key, *kinds: int) -> bool:
        return any(op[1] == key and op[0] in kinds for op in self.ops)

    def _forget(self, key) -> None:
        self.ops = [op for op in self.ops if op[1] != key]

    def apply(self, commands: list) -> None:
        """Carry out commands from the server (default values, onchange)."""
        for command in commands:
            kind = command[0]
            values = command[2] if len(command) > 2 else None
            if kind == CREATE:
                line = self._record(None, dict(values or {}))
                self.records.append(line)
                self.ops.append([CREATE, line.virtual])
            elif kind == UPDATE:
                line = self._find(command[1])
                if line is None:
                    continue
                if not line.loaded:
                    self.ensure([line])
                for name in line.apply(values or {}):
                    line.changed[name] = None
                self.mark(line)
            elif kind in (DELETE, UNLINK):
                line = self._find(command[1])
                if line is not None:
                    self._drop(line, kind)
            elif kind == LINK:
                if self._find(command[1]) is None:
                    self._link(command[1], values)
            elif kind == CLEAR:
                for line in list(self.records):
                    self._drop(line, UNLINK if self.info.type == "many2many" else DELETE)
            elif kind == SET:
                wanted = list(command[2] or [])
                for line in list(self.records):
                    if line.id not in wanted:
                        self._drop(line, UNLINK if self.info.type == "many2many" else DELETE)
                for id_ in wanted:
                    if self._find(id_) is None:
                        self._link(id_, None)
        self.owner.touch()

    def mark(self, line: Record) -> None:
        if not self._has(line.key, CREATE, UPDATE):
            self.ops.append([UPDATE, line.key])

    def _link(self, id_: int, values: dict | None) -> Record:
        line = self._record(id_, {**values, "id": id_} if values else None)
        self.records.append(line)
        if self._has(id_, UNLINK, DELETE):
            self._forget(id_)
        else:
            self.ops.append([LINK, id_])
        return line

    def _drop(self, line: Record, kind: int) -> None:
        known = not self._has(line.key, CREATE, LINK)
        self._forget(line.key)
        self.records.remove(line)
        if known and line.id:
            self.ops.append([kind, line.id])

    def commands(self, readonly: bool = False) -> list:
        result = []
        for op in self.ops:
            if op[0] in (CREATE, UPDATE):
                line = self._find(op[1])
                if line is None:
                    continue
                if op[0] == CREATE and line.id:
                    result.append([LINK, line.id])
                    continue
                values = line.changes(readonly)
                if op[0] == CREATE or values:
                    result.append([op[0], op[1], values])
            else:
                result.append(list(op))
        return result

    def new(self, context: dict | None = None) -> Record:
        """Add a line with the default values of Odoo."""
        line = Record(self.owner.session, self.model, self.fields, parent=self.owner, lines=self,
                      context={**self.context(), **(context or {})})
        parent: dict = {}
        line._add_parent(parent)
        line.load_new(parent)
        line.context = _strip_context(line.context)
        sequence = next((n for n, i in self.fields.items() if i.widget == "handle"), None)
        if sequence and self.records:
            line.data[sequence] = (self.records[-1].data.get(sequence) or 0) + 1
        self.records.append(line)
        self.ops.append([CREATE, line.virtual])
        self.owner.touch()
        return line

    def notify(self) -> None:
        """A line has changed: let the parent record recompute."""
        for line in self.records:
            if line.dirty:
                self.mark(line)
        self.owner.touch()
        self.owner.set(self.info.name, self)

    def remove(self, line: Record) -> None:
        self._drop(line, UNLINK if self.info.type == "many2many" else DELETE)
        self.owner.set(self.info.name, self)

    def link(self, rows: list[dict]) -> None:
        """Link existing records (``id`` and ``display_name``)."""
        for row in rows:
            if self._find(row["id"]) is None:
                self._link(row["id"], row if not self.info.sub else None)
        self.ensure()
        self.owner.set(self.info.name, self)

    def replace(self, rows: list[dict]) -> None:
        wanted = {row["id"] for row in rows}
        for line in list(self.records):
            if line.id not in wanted:
                self._drop(line, UNLINK)
        self.link(rows)

    def move(self, line: Record, step: int) -> bool:
        """Move a line if the list has a sequence field."""
        sequence = next((n for n, i in self.fields.items() if i.widget == "handle"), None)
        index = self.records.index(line)
        if not sequence or not 0 <= index + step < len(self.records):
            return False
        self.records.insert(index + step, self.records.pop(index))
        start = min((r.data.get(sequence) or 0) for r in self.records)
        for number, item in enumerate(self.records):
            if item.data.get(sequence) != start + number:
                item.data[sequence] = start + number
                item.changed[sequence] = None
                item.dirty = True
                item.touch()
        self.notify()
        return True

    def abandon(self) -> None:
        """Forget new lines in which nothing was filled in."""
        for line in [r for r in self.records if not r.id and not r.dirty and r.missing()]:
            self._forget(line.key)
            self.records.remove(line)

    def snapshot(self) -> _LinesState:
        return _LinesState(self)

    def restore(self, state: _LinesState) -> None:
        self.records = list(state.records)
        self.ops = [list(op) for op in state.ops]
        for line, saved in state.states:
            line.restore(saved)
