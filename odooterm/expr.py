"""Safe evaluation of the Python expressions in Odoo views, domains and contexts.

``eval`` is never used: the syntax tree is walked here and only a fixed list of
functions and methods can be called.
"""

from __future__ import annotations

import ast
import calendar
import datetime as dt
import functools
import operator
import re
from typing import Any


class ExprError(Exception):
    """The expression is invalid or uses something that is not allowed."""


class relativedelta:
    """The part of dateutil.relativedelta that Odoo views use."""

    PLURAL = ("years", "months", "weeks", "days", "hours", "minutes", "seconds")
    SINGULAR = ("year", "month", "day", "hour", "minute", "second")

    def __init__(self, **kwargs) -> None:
        unknown = set(kwargs) - set(self.PLURAL) - set(self.SINGULAR) - {"weekday"}
        if unknown:
            raise ExprError(f"relativedelta: {', '.join(sorted(unknown))}")
        self.values = kwargs
        self.sign = 1

    def __neg__(self):
        result = relativedelta(**self.values)
        result.sign = -self.sign
        return result

    def apply(self, value, sign: int = 1):
        get, sign = self.values.get, sign * self.sign
        months = value.year * 12 + value.month - 1 + sign * (get("years", 0) * 12 + get("months", 0))
        year, month = divmod(months, 12)
        year, month = get("year", year), get("month", month + 1)
        day = min(get("day", value.day), calendar.monthrange(year, month)[1])
        value = value.replace(year=year, month=month, day=day)
        if isinstance(value, dt.datetime):
            value = value.replace(**{k: get(k) for k in ("hour", "minute", "second") if k in self.values})
        value += sign * dt.timedelta(**{k: get(k, 0) for k in self.PLURAL[2:]})
        weekday = get("weekday")
        if weekday is not None:
            value += dt.timedelta(days=(int(weekday) - value.weekday()) % 7)
        return value

    def __radd__(self, other):
        return self.apply(other)

    def __rsub__(self, other):
        return self.apply(other, -1)


class _Namespace:
    def __init__(self, **members) -> None:
        self.members = members


#: a width such as %999999999d would fill the memory
_FORMAT = re.compile(r"%(\(\w+\))?[-+ #0]*\d{0,3}(\.\d{1,3})?[sdifr%]")
_WIDE_DATE = re.compile(r"%[^a-zA-Z%]*\d{3}")
MAX_TEXT = 1_000_000


def _modulo(left, right):
    if isinstance(left, str):
        if "%" in _FORMAT.sub("", left):
            raise ExprError("format not allowed")
        if len(left) + left.count("%") * (len(str(right)) + 1000) > MAX_TEXT:  # 1000: the widest width
            raise ExprError("text too long")
    return operator.mod(left, right)


def _check_method(base, name: str, args: list) -> None:
    """Refuse a call of which the result could be far larger than the expression."""
    if name == "strftime" and args and _WIDE_DATE.search(str(args[0])):
        raise ExprError("format not allowed")
    if name == "replace" and isinstance(base, str) and len(args) > 1 and isinstance(args[0], str) and isinstance(args[1], str) \
            and len(base) + base.count(args[0]) * len(args[1]) > MAX_TEXT:
        raise ExprError("text too long")


_zone: dt.tzinfo | None = None  #: of the Odoo user; without it the time of this computer counts


def use_timezone(zone: dt.tzinfo | None) -> None:
    """The time zone in which "today" and "now" are meant."""
    global _zone
    _zone = zone


def _now() -> dt.datetime:
    return dt.datetime.now(_zone).replace(tzinfo=None)


def _today() -> dt.date:
    return _now().date()


def _combine(date, time=dt.time()):
    return dt.datetime.combine(date, time)


def _strftime(fmt: str) -> str:
    _check_method(None, "strftime", [fmt])
    return _now().strftime(fmt)


_DATE = _Namespace(today=_today, __call__=dt.date)
_DATETIME = _Namespace(now=_now, today=_now, combine=_combine, __call__=dt.datetime)
_BUILTINS: dict[str, Any] = {
    "True": True, "False": False, "None": None, "true": True, "false": False,
    "datetime": _Namespace(datetime=_DATETIME, date=_DATE, time=dt.time, timedelta=dt.timedelta,
                           now=_now, combine=_combine),
    "date": _DATE, "timedelta": dt.timedelta, "relativedelta": relativedelta,
    "time": _Namespace(strftime=_strftime),
    "context_today": _today,
    "len": len, "bool": bool, "int": int, "float": float, "str": str, "abs": abs,
    "min": min, "max": max, "set": lambda items=(): list(dict.fromkeys(items)),
    "list": list, "tuple": tuple, "round": round, "any": any, "all": all, "sum": sum,
}

_METHODS: dict[type, set[str]] = {
    str: {"lower", "upper", "strip", "startswith", "endswith", "split", "replace"},
    dict: {"get", "keys", "values", "items"},
    list: {"index", "count"}, tuple: {"index", "count"},
    dt.date: {"strftime", "replace", "weekday", "isoformat"},
    dt.datetime: {"strftime", "replace", "weekday", "isoformat", "date"},
}
_ATTRIBUTES = {"year", "month", "day", "hour", "minute", "second", "days"}

_BINARY = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: _modulo,
}


def _plain(value):
    """Dates are compared as text, because Odoo delivers them as text."""
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dt.date):
        return value.strftime("%Y-%m-%d")
    return value


def _order(op, left, right) -> bool:
    left, right = _plain(left), _plain(right)
    try:
        return op(left, right)
    except TypeError:
        if isinstance(left, str) or isinstance(right, str):
            return op(left or "", right or "") if not (left and right) else False
        return op(left or 0, right or 0)


def _contains(item, container) -> bool:
    if container is None or container is False:
        return False
    try:
        return item in container
    except TypeError:
        return False


def _equal(left, right) -> bool:
    left, right = _plain(left), _plain(right)
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return list(left) == list(right)
    return left == right


def _compare(op: ast.cmpop, left, right) -> bool:
    if isinstance(op, (ast.Eq, ast.Is)):
        return _equal(left, right)
    if isinstance(op, (ast.NotEq, ast.IsNot)):
        return not _equal(left, right)
    if isinstance(op, ast.In):
        return _contains(left, right)
    if isinstance(op, ast.NotIn):
        return not _contains(left, right)
    return _order({ast.Lt: operator.lt, ast.LtE: operator.le,
                   ast.Gt: operator.gt, ast.GtE: operator.ge}[type(op)], left, right)


@functools.lru_cache(maxsize=4096)
def _parse(text: str) -> ast.AST:
    try:
        return ast.parse(" ".join(text.split("\n")).strip(), mode="eval").body
    except (SyntaxError, ValueError) as exc:
        raise ExprError(f"invalid expression: {text!r}") from exc


class _Evaluator:
    def __init__(self, names: dict, lenient: bool) -> None:
        self.names = names
        self.lenient = lenient

    def run(self, node: ast.AST):
        handler = getattr(self, "do_" + type(node).__name__, None)
        if handler is None:
            raise ExprError(f"not allowed: {type(node).__name__}")
        return handler(node)

    def do_Constant(self, node):
        if not isinstance(node.value, (str, int, float, type(None))):
            raise ExprError(f"not allowed: {type(node.value).__name__}")
        return node.value

    def do_Name(self, node):
        name = node.id
        if name in self.names:
            return self.names[name]
        if name in _BUILTINS:
            return _BUILTINS[name]
        if name in ("current_date", "today"):
            return _today().strftime("%Y-%m-%d")
        if name == "now":
            return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        if self.lenient:
            return False
        raise ExprError(f"unknown name: {name}")

    def do_Attribute(self, node):
        base = self.run(node.value)
        name = node.attr
        if isinstance(base, _Namespace):
            if name in base.members and not name.startswith("_"):
                return base.members[name]
        elif isinstance(base, dict) and name not in _METHODS[dict]:
            return base.get(name, False)
        elif isinstance(base, (dt.date, dt.timedelta)) and name in _ATTRIBUTES:
            return getattr(base, name)
        if self.lenient and (base is None or base is False):
            return False
        raise ExprError(f"unknown attribute: {name}")

    def do_Call(self, node):
        args = [self.run(arg) for arg in node.args]
        kwargs = {kw.arg: self.run(kw.value) for kw in node.keywords if kw.arg}
        if isinstance(node.func, ast.Attribute):
            base, name = self.run(node.func.value), node.func.attr
            if name == "to_utc" and isinstance(base, dt.datetime):
                return (base.replace(tzinfo=_zone) if _zone else base).astimezone(dt.timezone.utc).replace(tzinfo=None)
            for kind in type(base).__mro__:
                if name in _METHODS.get(kind, ()):
                    _check_method(base, name, [*args, *kwargs.values()])
                    return getattr(base, name)(*args, **kwargs)
        func = self.run(node.func)
        if isinstance(func, _Namespace):
            func = func.members.get("__call__")
        if not callable(func) or not any(func is ok for ok in _callables()):
            raise ExprError("call not allowed")
        return func(*args, **kwargs)

    def do_UnaryOp(self, node):
        value = self.run(node.operand)
        if isinstance(node.op, ast.Not):
            return not value
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return value
        raise ExprError("operator not allowed")

    def do_BoolOp(self, node):
        wanted = isinstance(node.op, ast.Or)
        value = None
        for item in node.values:
            value = self.run(item)
            if bool(value) is wanted:
                return value
        return value

    def do_BinOp(self, node):
        func = _BINARY.get(type(node.op))
        if func is None:
            raise ExprError("operator not allowed")
        left, right = self.run(node.left), self.run(node.right)
        if isinstance(node.op, ast.Mult) and not all(isinstance(v, (int, float)) for v in (left, right)):
            raise ExprError("only numbers can be multiplied")
        if isinstance(node.op, ast.Add) and isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
            return list(left) + list(right)
        if isinstance(right, relativedelta):
            return right.apply(left, 1 if isinstance(node.op, ast.Add) else -1)
        return func(left, right)

    def do_Compare(self, node):
        left = self.run(node.left)
        for op, comparator in zip(node.ops, node.comparators):
            right = self.run(comparator)
            if not _compare(op, left, right):
                return False
            left = right
        return True

    def do_IfExp(self, node):
        return self.run(node.body if self.run(node.test) else node.orelse)

    def do_List(self, node):
        return [self.run(item) for item in node.elts]

    do_Set = do_List

    def do_Tuple(self, node):
        return tuple(self.run(item) for item in node.elts)

    def do_Dict(self, node):
        result = {}
        for key, value in zip(node.keys, node.values):
            if key is None:
                result.update(self.run(value))
            else:
                result[self.run(key)] = self.run(value)
        return result

    def do_Subscript(self, node):
        base = self.run(node.value)
        if isinstance(node.slice, ast.Slice):
            parts = [self.run(p) if p else None for p in (node.slice.lower, node.slice.upper, node.slice.step)]
            return base[slice(*parts)]
        try:
            return base[self.run(node.slice)]
        except (KeyError, IndexError, TypeError):
            if self.lenient:
                return False
            raise ExprError("index does not exist") from None


@functools.lru_cache(maxsize=1)
def _callables() -> tuple:
    found = []

    def collect(value):
        if isinstance(value, _Namespace):
            for member in value.members.values():
                collect(member)
        elif callable(value):
            found.append(value)
    for value in _BUILTINS.values():
        collect(value)
    return tuple(found)


def _result(value, lenient: bool):
    """The result as a plain value that can be sent as JSON.

    If a built-in function remains, as in ``{'default_date': date}``, a field with that
    name was meant and its value is unknown.
    """
    if isinstance(value, dict):
        return {key: _result(item, lenient) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_result(item, lenient) for item in value)
    if isinstance(value, (_Namespace, relativedelta, dt.timedelta, dt.time)) or callable(value):
        if lenient:
            return False
        raise ExprError("the result is not a value")
    return _plain(value)


def evaluate(expression: Any, names: dict | None = None, *, lenient: bool = True) -> Any:
    """Evaluate ``expression``. Values that are not text are returned unchanged."""
    if not isinstance(expression, str):
        return expression
    if not expression.strip():
        return False
    try:
        return _result(_Evaluator(names or {}, lenient).run(_parse(expression)), lenient)
    except ExprError:
        raise
    except Exception as exc:
        raise ExprError(f"{expression!r}: {exc}") from exc


def test(expression: Any, names: dict | None = None, default: bool = False) -> bool:
    """Truth value of a condition; ``default`` if it cannot be determined."""
    if expression is None or expression == "":
        return False
    if expression in ("1", "True", True):
        return True
    if expression in ("0", "False", False):
        return False
    try:
        return bool(evaluate(expression, names))
    except ExprError:
        return default


def context(expression: Any, names: dict | None = None) -> dict:
    """A context (dict or text) as a dict; empty if it cannot be determined."""
    if not expression:
        return {}
    try:
        value = evaluate(expression, names)
    except ExprError:
        return {}
    return dict(value) if isinstance(value, dict) else {}


def domain(expression: Any, names: dict | None = None) -> list:
    """A domain (list or text) as a list that can be sent as JSON.

    Errors are not hidden: a filter that silently disappears would show too many records.
    """
    if not expression:
        return []
    value = evaluate(expression, names)

    def clean(item):
        return [clean(part) for part in item] if isinstance(item, (list, tuple)) else item
    return clean(value) if isinstance(value, (list, tuple)) else []


def join(*domains: list, operator: str = "&") -> list:
    """Combine domains with AND (``&``) or OR (``|``)."""
    parts = [normalize(item) for item in domains if item]
    if not parts:
        return []
    result = [operator] * (len(parts) - 1)
    for part in parts:
        result += part
    return result


def normalize(items: list) -> list:
    """Make the implicit AND operators of a domain explicit."""
    result, expected = [], 1
    for item in items:
        if expected == 0:
            result.insert(0, "&")
            expected = 1
        if item in ("&", "|"):
            expected += 1
        elif item != "!":
            expected -= 1
        result.append(item)
    return result


class _Term(list):
    """One condition of a domain, as text."""


def join_text(*domains: str, operator: str = "&") -> str:
    """The same as ``join`` for domains as text, so that ``uid`` and today keep their meaning."""
    parts = []
    for text in domains:
        tree = _parse(text)
        if not isinstance(tree, (ast.List, ast.Tuple)):
            raise ExprError(f"not a list: {text!r}")
        parts.append([node.value if isinstance(node, ast.Constant) else _Term([ast.unparse(node)]) for node in tree.elts])
    return "[" + ", ".join(item[0] if isinstance(item, _Term) else repr(item) for item in join(*parts, operator=operator)) + "]"
