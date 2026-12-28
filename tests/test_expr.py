import json

import pytest

from odooterm import arch, expr


@pytest.mark.parametrize("text, names, result", [
    ("state in ('draft', 'sent')", {"state": "draft"}, True),
    ("not partner_id", {"partner_id": False}, True),
    ("a and b or c", {"a": 1, "b": 0, "c": 3}, 3),
    ("parent.state == 'sale'", {"parent": {"state": "sale"}}, True),
    ("qty > 2 and price * qty >= 10", {"qty": 3, "price": 4}, True),
    ("x if y else z", {"x": 1, "y": False, "z": 2}, 2),
    ("state != 'done' or not picking_ids", {"state": "done", "picking_ids": []}, True),
])
def test_evaluate(text, names, result):
    assert expr.evaluate(text, names) == result


@pytest.mark.parametrize("text", [
    "__import__('os').system('id')", "().__class__.__bases__", "open('/etc/passwd')", "[x for x in (1,)]",
    "(lambda: 1)()", "'{0.__class__}'.format(1)", "9**9**9",
])
def test_evaluate_is_safe(text):
    with pytest.raises(expr.ExprError):
        expr.evaluate(text, {}, lenient=False)


def test_booleans_as_text():
    assert expr.test("1") and expr.test("True") and expr.test(True)
    assert not expr.test("0") and not expr.test(None) and not expr.test("")


def test_join():
    left, right = [["a", "=", 1], ["b", "=", 2]], ["|", ["c", "=", 3], ["d", "=", 4]]
    assert expr.join(left, []) == ["&", *left]
    joined = expr.join(left, right)
    assert joined[-3:] == right and joined.count("&") == 2


def test_field_named_like_a_function():
    """A field ``date`` that is not known yet must not become the built-in ``date``."""
    text = "{'default_date': date, 'default_time': [time], 'default_qty': 2, 'default_day': context_today()}"
    known = arch.partial_context(text, {})
    assert set(known) == {"default_qty", "default_day"}
    json.dumps(known)
    assert expr.context(text)["default_date"] is False
    json.dumps(expr.context(text))
    assert expr.context(text, {"date": "2026-01-31"})["default_date"] == "2026-01-31"


def test_dates_become_text():
    assert expr.domain("[('d', '>=', datetime.date(2026, 1, 31) + relativedelta(months=1))]") == [["d", ">=", "2026-02-28"]]


def test_today_is_the_day_of_the_user(monkeypatch):
    import datetime as dt
    from zoneinfo import ZoneInfo

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime(2026, 12, 31, 23, 30, tzinfo=dt.timezone.utc).astimezone(tz)
    monkeypatch.setattr(expr.dt, "datetime", Clock)
    monkeypatch.setattr(expr, "_zone", ZoneInfo("Europe/Amsterdam"))
    assert expr.evaluate("context_today().strftime('%Y-%m-%d')") == expr.evaluate("today") == "2027-01-01"
    assert expr.evaluate("time.strftime('%Y')") == "2027"
    monkeypatch.setattr(expr, "_zone", ZoneInfo("America/New_York"))
    assert expr.evaluate("context_today().strftime('%Y-%m-%d')") == "2026-12-31"


def test_midnight_of_the_user_in_utc(monkeypatch):
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(expr, "_zone", ZoneInfo("Europe/Amsterdam"))
    text = "datetime.datetime.combine(datetime.date(2026, 7, 1), datetime.time(0, 0, 0)).to_utc()"
    assert expr.evaluate(text) == "2026-06-30 22:00:00"


def test_domains_as_text():
    mine, state = "[('user_id', '=', uid)]", "['|', ('state', '=', 'draft'), ('state', '=', 'sent'), ('active', '=', True)]"
    text = expr.join_text(mine, "[]", state)
    assert "uid" in text and expr.domain(text, {"uid": 7}) == expr.join(expr.domain(mine, {"uid": 7}), expr.domain(state))
    assert expr.join_text() == expr.join_text("[]") == "[]"
    with pytest.raises(expr.ExprError):
        expr.join_text("uid")
