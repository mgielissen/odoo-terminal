import datetime as dt

import pytest

from odooterm.values import InputError, Locale, clip, display, html_to_text, leader, pad, parse, text_to_html, width, wrap

NL = Locale({"date_format": "%d-%m-%Y", "time_format": "%H:%M:%S", "decimal_point": ",", "thousands_sep": "."},
            "Europe/Amsterdam", {1: {"symbol": "€", "position": "before", "digits": [69, 2]}})
US = Locale({"date_format": "%m/%d/%Y", "time_format": "%H:%M:%S", "decimal_point": ".", "thousands_sep": ","}, "UTC")


@pytest.mark.parametrize("text, value", [
    ("1.234,56", 1234.56), ("12.5", 12.5), ("1.500", 1500), ("700*0,95", 665), ("-3", -3), ("", 0), ("(1+2)*3", 9)])
def test_numbers(text, value):
    assert NL.parse_number(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["abc", "1,2,3", "1/0", "2**9", "5 euro"])
def test_bad_numbers(text):
    with pytest.raises(InputError):
        NL.parse_number(text)


def test_format():
    assert NL.number(1234567.891) == "1.234.567,89"
    assert NL.number(-0.001) == "0,00"
    assert NL.money(12.5, 1) == "€ 12,50"
    assert US.number(1234.5) == "1,234.50"


def test_dates():
    today = NL.today()
    assert NL.parse_date("v") == today.isoformat()
    assert NL.parse_date("+7") == (today + dt.timedelta(days=7)).isoformat()
    assert NL.parse_date("2512") == f"{today.year}-12-25"
    assert NL.parse_date("251226") == NL.parse_date("25-12-2026") == NL.parse_date("25/12/26") == "2026-12-25"
    assert US.parse_date("12252026") == "2026-12-25"
    for wrong in ("31-02-2026", "morgenochtend", "1-2-3-4"):
        with pytest.raises(InputError):
            NL.parse_date(wrong)


def test_time_zone():
    assert NL.parse_datetime("25-12-2026 10:00") == "2026-12-25 09:00:00"
    assert NL.parse_datetime("25-07-2026 10:00") == "2026-07-25 08:00:00"
    assert NL.datetime("2026-12-25 09:00:00") == "25-12-2026 10:00"


def test_terminal_codes_are_removed():
    text = display("goed\x1b]0;titel\x07\x1b[31mrood\r\nweg", {"type": "char"}, NL)
    assert "\x1b" not in text and "\x07" not in text and "\r" not in text


def test_width():
    assert width("日本") == 4 and width(clip("日本語", 5)) <= 5
    assert pad("ab", 5, right=True) == "   ab" and width(leader("Klant", 16)) == 17
    assert all(width(line) <= 10 for line in wrap("een lange regel met woorden en eenheellangwoord", 10))


def test_html():
    text = html_to_text("<p>Een &amp; twee</p><ul><li>punt</li></ul><script>kwaad()</script>")
    assert "Een & twee" in text and "punt" in text and "kwaad" not in text
    assert "<b>" not in text_to_html("<b>x</b>")


def test_wrap_wide_character_in_one_position():
    from odooterm.values import wrap
    assert "".join(wrap("\u4e2d\u6587", 1)) == "\u4e2d\u6587"


def test_the_first_year():
    """Odoo sends it without zeros in some reports."""
    assert NL.date("1-01-01").startswith("01-01-") and NL.datetime("1-01-01 00:00:00")
    west = Locale({"date_format": "%Y-%m-%d", "time_format": "%H:%M:%S"}, "America/New_York")
    assert west.datetime("1-01-01 00:00:00").endswith("00:00")


@pytest.mark.parametrize("locale, text, number", [
    (NL, "0.125", 0.125), (NL, "1.125", 1125), (NL, "1.234.567,5", 1234567.5), (NL, "1234.567", 1234.567),
    (US, "0,125", 0.125), (US, "1,125", 1125), (NL, "1 250", 1250), (NL, "1 250 000,5", 1250000.5), (NL, "3 * 2", 6)])
def test_thousands_or_decimals(locale, text, number):
    assert locale.parse_number(text) == number


@pytest.mark.parametrize("text", ["3 2", "12 34", "1 2 345", "9" * 400, "1,5 2"])
def test_no_number(text):
    for kind in ("integer", "float"):
        with pytest.raises(InputError):
            parse(text, {"type": kind}, NL)


def test_twelve_hour_clock():
    locale = Locale({"date_format": "%m/%d/%Y", "time_format": "%I:%M:%S %p"}, "UTC")
    for hour in range(24):
        value = f"2026-12-25 {hour:02d}:30:00"
        assert locale.parse_datetime(locale.datetime(value)) == value
    assert locale.datetime("2026-12-25 14:30:00") == "12/25/2026 02:30 PM"
    for text in ("2:30pm", "2:30 p.m.", "14:30"):
        assert locale.parse_datetime(f"12/25/2026 {text}") == "2026-12-25 14:30:00"
    assert locale.parse_datetime("12/25/2026 2pm") == "2026-12-25 14:00:00"
    for text in ("02:30", "13:30 PM", "0:10 am"):
        with pytest.raises(InputError):
            locale.parse_datetime(f"12/25/2026 {text}")
    assert NL.parse_datetime("25-12-2026 02:30") == "2026-12-25 01:30:00"
