"""Showing and entering values according to the language settings of the user."""

from __future__ import annotations

import datetime as dt
import html
import math
import re
import unicodedata
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

from .i18n import tr

NUMERIC = {"integer", "float", "monetary"}
X2MANY = {"one2many", "many2many"}
TEXTUAL = {"char", "text", "html"}
SERVER_DATE = "%Y-%m-%d"
SERVER_DATETIME = "%Y-%m-%d %H:%M:%S"


#: a number with spaces between the thousands
_SPACED = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(\s\d{3})+(?!\d)")


class InputError(ValueError):
    """The typed value is not valid; the text is meant for the user."""


def char_width(char: str) -> int:
    if unicodedata.combining(char) or unicodedata.category(char) in ("Cf", "Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def clean(text: Any) -> str:
    """One line without control characters, which could upset the screen."""
    text = str(text).replace("\t", " ").replace("\r", "").replace("\n", " ")
    if text.isascii() and text.isprintable():
        return text
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))


def width(text: str) -> int:
    return len(text) if text.isascii() else sum(char_width(c) for c in text)


def clip(text: str, size: int, *, mark: bool = True) -> str:
    """Shorten ``text`` to ``size`` positions; ``»`` shows that there is more."""
    if size <= 0:
        return ""
    if width(text) <= size:
        return text
    result, used, limit = [], 0, size - 1 if mark else size
    for char in text:
        w = char_width(char)
        if used + w > limit:
            break
        result.append(char)
        used += w
    return "".join(result) + ("»" if mark else "")


def pad(text: str, size: int, right: bool = False, fill: str = " ") -> str:
    text = clip(text, size)
    space = fill * max(0, size - width(text))
    return space + text if right else text + space


def wrap(text: str, size: int) -> list[str]:
    """Wrap text at words; existing line breaks are kept."""
    lines: list[str] = []
    size = max(1, size)
    for paragraph in str(text).split("\n"):
        line = ""
        for word in clean(paragraph).split(" "):
            candidate = f"{line} {word}" if line else word
            if width(candidate) <= size:
                line = candidate
                continue
            if line:
                lines.append(line)
            while width(word) > size:
                part = clip(word, size, mark=False) or word[0]  # one wide character can be too wide
                lines.append(part)
                word = word[len(part):]
            line = word
        lines.append(line)
    return lines


class _TextExtractor(HTMLParser):
    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol",
              "blockquote", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in ("td", "th"):
            self.parts.append(" ")
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCKS and tag not in ("br", "li", "hr"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(value: Any) -> str:
    if not value:
        return ""
    parser = _TextExtractor()
    parser.feed(str(value))
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ").replace("\ufeff", "")
    text = re.sub(r"[ ]*\n[ ]*", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def text_to_html(text: str) -> str:
    if not text.strip():
        return ""
    paragraphs = text.strip("\n").split("\n\n")
    return "".join("<p>" + html.escape(p).replace("\n", "<br>") + "</p>" for p in paragraphs)


def _python_format(fmt: str) -> str:
    return fmt.replace("%-d", "%d").replace("%-m", "%m").replace("%e", "%d")


def full_year(value: Any) -> str:
    """A server date with four digits for the year; Odoo sends the year 1 (for "never") without zeros."""
    year, dash, rest = str(value).partition("-")
    return year.zfill(4) + dash + rest


def server_date(value: Any) -> dt.date:
    """The day of a server date, with or without a time."""
    return dt.datetime.strptime(full_year(value)[:10], SERVER_DATE).date()


#: 14:30, 14:30:15, 2:30 PM or 2pm, at the end of a text
_CLOCK = re.compile(r"(?:^|\s)(?P<hour>\d{1,2})(?::(?P<minute>\d{2})(?::(?P<second>\d{2}))?(?:\s*(?P<half>[ap])\.?m\.?)?"
                    r"|\s*(?P<bare>[ap])\.?m\.?)$", re.I)


class Locale:
    """Notation of numbers, dates and currency, and the time zone of the user."""

    def __init__(self, lang: dict | None = None, tz: str | None = None, currencies: dict | None = None) -> None:
        lang = lang or {}
        self.date_format = _python_format(lang.get("date_format") or "%d-%m-%Y")
        self.time_format = lang.get("time_format") or "%H:%M:%S"
        self.decimal = lang.get("decimal_point") or ","
        self.thousands = lang.get("thousands_sep") or ""
        self.currencies = {int(k): v for k, v in (currencies or {}).items()}
        try:
            self.tz = ZoneInfo(tz) if tz else ZoneInfo("UTC")
        except (KeyError, ValueError, OSError):
            self.tz = ZoneInfo("UTC")

    def number(self, value: Any, digits: int = 2, group: bool = True) -> str:
        text = f"{float(value or 0):,.{max(0, digits)}f}"
        if not any(digit in "123456789" for digit in text):
            text = text.lstrip("-")
        whole, _, fraction = text.partition(".")
        whole = whole.replace(",", self.thousands if group else "")
        return whole + (self.decimal + fraction if fraction else "")

    def money(self, value: Any, currency_id: int | None = None) -> str:
        currency = self.currencies.get(currency_id or 0)
        if not currency:
            return self.number(value)
        text = self.number(value, (currency.get("digits") or [0, 2])[1])
        symbol = currency.get("symbol") or ""
        return f"{symbol} {text}" if currency.get("position") == "before" else f"{text} {symbol}"

    def parse_number(self, text: str) -> float:
        """Read a number; a simple calculation such as ``12*1,21`` is allowed too."""
        raw = _SPACED.sub(lambda match: re.sub(r"\s", "", match[0]), text.strip())
        if re.search(r"[\d.,]\s+[\d.,]", raw):  # 3 2 is not 32
            raise InputError(tr("'{text}' is geen geldig getal", text=text))
        raw = re.sub(r"\s", "", raw)
        if not raw:
            return 0.0
        tokens = re.findall(r"[\d.,]+|[-+*/()]", raw)
        if "".join(tokens) != raw:
            raise InputError(tr("'{text}' is geen geldig getal", text=text))
        numbers = [self._token(t, text) if t[0] in "0123456789.," else t for t in tokens]
        if len(tokens) == 1:
            value = float(numbers[0])
        else:
            value = _calculate("".join(numbers), text)
        if not math.isfinite(value):
            raise InputError(tr("'{text}' is geen geldig getal", text=text))
        return value

    def _token(self, token: str, text: str) -> str:
        if self.decimal in token:
            if self.thousands:
                whole, _, fraction = token.rpartition(self.decimal)
                token = whole.replace(self.thousands, "") + self.decimal + fraction
            token = token.replace(self.decimal, ".")
        elif self.thousands and self.thousands in token:
            groups = token.split(self.thousands)
            if all(len(g) == 3 for g in groups[1:]) and re.fullmatch(r"[1-9]\d{0,2}", groups[0]):
                token = "".join(groups)
            elif len(groups) == 2:  # 12.5 or 0.125 on the numeric keypad
                token = ".".join(groups)
        try:
            return repr(float(token))
        except ValueError:
            raise InputError(tr("'{text}' is geen geldig getal", text=text)) from None

    def date(self, value: Any) -> str:
        if not value:
            return ""
        return server_date(value).strftime(self.date_format)

    def datetime(self, value: Any, seconds: bool = False) -> str:
        if not value:
            return ""
        local = self.to_local(value)
        fmt = self.time_format if seconds else self.time_format.replace(":%S", "")
        # the names of the computer's own language are not always AM and PM
        fmt = fmt.replace("%p", "AM" if local.hour < 12 else "PM")
        return local.strftime(f"{self.date_format} {fmt}")

    def to_local(self, value: str) -> dt.datetime:
        moment = dt.datetime.strptime(full_year(value)[:19], SERVER_DATETIME)
        try:
            return moment.replace(tzinfo=dt.timezone.utc).astimezone(self.tz)
        except OverflowError:  # the very first day, west of Greenwich
            return moment.replace(tzinfo=self.tz)

    def to_server(self, moment: dt.datetime) -> str:
        return moment.replace(tzinfo=self.tz).astimezone(dt.timezone.utc).strftime(SERVER_DATETIME)

    def today(self) -> dt.date:
        return dt.datetime.now(self.tz).date()

    def parse_date(self, text: str) -> str:
        """Date input with shorthand.

        ``t`` or ``.`` is today (``v`` works too), ``+7``/``-1`` counts days, ``25`` is the
        25th of this month, ``2512`` is 25 December, ``251226`` is 25-12-26.
        """
        raw = text.strip().lower()
        today = self.today()
        if raw in ("v", ".", "t", "today", tr("vandaag"), tr("vandaag")[0]):
            return today.strftime(SERVER_DATE)
        if re.fullmatch(r"[+-]\d{1,5}", raw):
            return (today + dt.timedelta(days=int(raw))).strftime(SERVER_DATE)
        for fmt in (self.date_format, SERVER_DATE):
            try:
                return dt.datetime.strptime(raw, fmt).strftime(SERVER_DATE)
            except ValueError:
                pass
        order = [letter for letter in re.findall(r"%([dmYy])", self.date_format)]
        order = [letter.lower() for letter in order] or ["d", "m", "y"]
        parts = re.split(r"[-/. ]+", raw)
        if len(parts) == 1 and raw.isdigit():
            if len(raw) <= 2:
                parts = [raw]
            elif len(raw) == 4:
                parts = [raw[:2], raw[2:]]
            elif len(raw) == 6:
                parts = [raw[:2], raw[2:4], raw[4:]]
            elif len(raw) == 8:
                sizes = [4 if letter == "y" else 2 for letter in order]
                parts = [raw[:sizes[0]], raw[sizes[0]:sizes[0] + sizes[1]], raw[sizes[0] + sizes[1]:]]
        if not all(p.isdigit() for p in parts) or not 1 <= len(parts) <= 3:
            raise InputError(tr("'{text}' is geen geldige datum", text=text))
        found = {"d": today.day, "m": today.month, "y": today.year}
        if len(parts) == 1:
            found["d"] = int(parts[0])
        else:
            letters = order if len(parts) == 3 else [letter for letter in order if letter != "y"]
            found.update(zip(letters, map(int, parts)))
        if found["y"] < 100:
            found["y"] += 2000
        try:
            return dt.date(found["y"], found["m"], found["d"]).strftime(SERVER_DATE)
        except ValueError:
            raise InputError(tr("'{text}' is geen geldige datum", text=text)) from None

    def parse_datetime(self, text: str) -> str:
        raw = text.strip()
        if raw.lower() in ("n", "nu", "now"):
            return dt.datetime.now(dt.timezone.utc).strftime(SERVER_DATETIME)
        match = _CLOCK.search(raw)
        clock = dt.time()
        if match:
            hour, half = int(match["hour"]), (match["half"] or match["bare"] or "").lower()
            if not half and 1 <= hour <= 12 and "%p" in self.time_format:
                raise InputError(tr("Zet AM of PM achter de tijd."))
            try:
                if half and not 1 <= hour <= 12:
                    raise ValueError
                hour = hour % 12 + (12 if half == "p" else 0) if half else hour
                clock = dt.time(hour, int(match["minute"] or 0), int(match["second"] or 0))
            except ValueError:
                raise InputError(tr("'{text}' is geen geldige tijd", text=text)) from None
            raw = raw[: match.start()].strip()
        day = self.parse_date(raw) if raw else self.today().strftime(SERVER_DATE)
        return self.to_server(dt.datetime.combine(dt.datetime.strptime(day, SERVER_DATE), clock))

    def hours(self, value: Any) -> str:
        minutes = round(abs(float(value or 0)) * 60)
        return f"{'-' if float(value or 0) < 0 and minutes else ''}{minutes // 60:02d}:{minutes % 60:02d}"

    def parse_hours(self, text: str) -> float:
        match = re.fullmatch(r"\s*(-?)(\d*):(\d{1,2})\s*", text)
        if not match:
            return self.parse_number(text)
        value = int(match[2] or 0) + int(match[3]) / 60
        return -value if match[1] else value


def _calculate(expression: str, text: str) -> float:
    from . import expr
    try:
        return float(expr.evaluate(expression, {}, lenient=False))
    except (expr.ExprError, TypeError, ValueError):
        raise InputError(tr("'{text}' is geen geldige berekening", text=text)) from None


def digits_of(meta: dict, node: Any = None) -> int:
    digits = node.get("digits") if node is not None else None
    if isinstance(digits, str):
        match = re.fullmatch(r"\s*[\[(]\s*\d+\s*,\s*(\d+)\s*[\])]\s*", digits)
        if match:
            return int(match[1])
    digits = meta.get("digits")
    return int(digits[1]) if isinstance(digits, (list, tuple)) and len(digits) == 2 else 2


def label_of(value: Any) -> str:
    """Name of a linked record in each of the shapes Odoo uses."""
    if isinstance(value, dict):
        # with show_address the address is on the following lines
        return clean((value.get("display_name") or "").split("\n")[0] or (f"#{value['id']}" if value.get("id") else ""))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return clean(str(value[1] or "").split("\n")[0])
    return "" if not value else clean(value)


def display(value: Any, meta: dict, locale: Locale, *, widget: str = "", currency: int | None = None,
            node: Any = None) -> str:
    """A field value as one line of text."""
    kind = meta.get("type", "char")
    if kind == "boolean":
        return "[X]" if value else "[ ]"
    if kind == "selection" or (kind == "char" and meta.get("selection")):
        for key, label in meta.get("selection") or []:
            if key == value:
                return clean(label)
        return clean(value) if value else ""
    if kind in NUMERIC:
        if value is None or value is False:
            return ""
        if widget in ("float_time", "timesheet_uom", "timesheet_uom_no_toggle"):
            return locale.hours(value)
        if widget == "percentage":
            return locale.number(float(value) * 100, 2).rstrip("0").rstrip(locale.decimal) + "%"
        if kind == "integer":
            return str(int(value))
        if kind == "monetary" or widget == "monetary":
            return locale.money(value, currency)
        return locale.number(value, digits_of(meta, node))
    if not value:
        return ""
    if kind == "date":
        return locale.date(value)
    if kind == "datetime":
        return locale.date(locale.to_local(value).strftime(SERVER_DATE)) if widget == "date" else locale.datetime(value)
    if kind in ("many2one", "reference", "many2one_reference"):
        return label_of(value)
    if kind in X2MANY:
        names = [label_of(item) for item in value if isinstance(item, dict)]
        if any(names) and all(name and not name.startswith("#") for name in names):
            return ", ".join(names)
        return f"({len(value)})"
    if kind == "html":
        return clean(html_to_text(value))
    if kind == "binary":
        return f"<{clean(value)}>" if len(str(value)) < 24 else tr("<bestand>")
    if kind == "properties":
        return ", ".join(f"{p.get('string')}: {p.get('value')}" for p in value if p.get("value"))
    if isinstance(value, dict):
        return clean(", ".join(f"{k}: {v}" for k, v in value.items()))
    return clean(value)


def edit_text(value: Any, meta: dict, locale: Locale, widget: str = "", node: Any = None) -> str:
    """The text the input field starts with."""
    kind = meta.get("type", "char")
    if kind in NUMERIC:
        if value in (None, False):
            return ""
        if kind == "integer":
            return str(int(value))
        if widget in ("float_time", "timesheet_uom", "timesheet_uom_no_toggle"):
            return locale.hours(value)
        if widget == "percentage":
            return locale.number(float(value) * 100, 2, group=False)
        return locale.number(value, digits_of(meta, node), group=False)
    if kind == "datetime":
        return locale.datetime(value)
    if kind in ("date", "many2one", "selection"):
        return display(value, meta, locale)
    return "" if not value else str(value)


def parse(text: str, meta: dict, locale: Locale, widget: str = "") -> Any:
    """Turn input into a server value. An invalid value raises ``InputError``."""
    kind = meta.get("type", "char")
    if kind == "integer":
        value = locale.parse_number(text)
        if value != int(value):
            raise InputError(tr("'{text}' is geen geheel getal", text=text))
        return int(value)
    if kind in ("float", "monetary"):
        if widget in ("float_time", "timesheet_uom", "timesheet_uom_no_toggle"):
            return locale.parse_hours(text)
        if widget == "percentage":
            return locale.parse_number(text.replace("%", "")) / 100
        return locale.parse_number(text)
    if kind == "date":
        return locale.parse_date(text) if text.strip() else False
    if kind == "datetime":
        return locale.parse_datetime(text) if text.strip() else False
    return text if text != "" else False


def leader(label: str, size: int) -> str:
    """Label with dots up to the colon: ``Customer . . . . :``"""
    label = clip(label, size - 2)
    dots = "".join("." if (size - i) % 2 == 0 else " " for i in range(width(label) + 1, size))
    return f"{label} {dots}:"
