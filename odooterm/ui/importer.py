"""Importing a file (Excel, CSV or ODS), read and checked by Odoo's own import module."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..i18n import Text, tr
from ..rpc import OdooError, ServerError
from ..values import clean, clip, pad, width
from .screen import Screen

LIMIT = 2000  #: lines per request, as in the browser
OPTIONS = {"encoding": "", "separator": "", "quoting": '"', "date_format": "", "datetime_format": "",
           "float_thousand_separator": ",", "float_decimal_separator": ".", "advanced": True, "has_headers": True,
           "keep_matches": False, "limit": LIMIT, "sheets": [], "sheet": "", "skip": 0, "tracking_disable": True,
           "import_skip_records": [], "import_set_empty_fields": [], "fallback_values": {}}
DATES = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%m/%d/%Y", "%Y%m%d")
NUMBERS = {(".", ","): "1.234,56", (",", "."): "1,234.56", ("", ","): "1234,56", ("", "."): "1234.56"}
KINDS = {".csv": "text/csv", ".txt": "text/csv", ".xls": "application/vnd.ms-excel",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         ".ods": "application/vnd.oasis.opendocument.spreadsheet"}


@dataclass
class Target:
    """A field to import into."""

    path: str
    label: str
    required: bool
    relation: bool  #: refers to other records


@dataclass
class Source:
    """A column of the file."""

    name: str
    sample: str
    path: str = ""  #: the field it goes to; empty is skip
    create: bool = False  #: make records for names that do not exist yet
    chosen: bool = False  #: by the user, not suggested by Odoo


def _wrong(messages: list[dict]) -> bool:
    return any(message.get("type") != "warning" for message in messages)


def flatten(tree: list[dict], path: str = "", label: str = "") -> list[Target]:
    """The fields as a list: first those of the record itself, then those of linked records."""
    own, linked = [], []
    for field in tree:
        here, name = path + field["name"], label + clean(field.get("string") or field["name"])
        own.append(Target(here, name, bool(field.get("required")) and not path, field.get("type") in ("many2one", "many2many")))
        linked += flatten(field.get("fields") or [], here + "/", name + " / ")
    return own + linked


class ImportScreen(Screen):
    help = Text("Links staan de kolommen van het bestand, rechts het veld waar ze heen gaan. Enter kiest een ander veld, "
                "Del slaat de kolom over. N maakt namen aan die nog niet bestaan, bijvoorbeeld een nieuw label.\n"
                "F8 regelt hoe het bestand wordt gelezen: kolomnamen, scheidingsteken, datums en getallen. T doet een "
                "proef zonder iets te bewaren. F2 doet eerst die proef en importeert daarna, als alles klopt.\n"
                "Een kolom 'Externe ID' werkt bestaande records bij in plaats van nieuwe te maken.")

    def __init__(self, app, model: str, name: str, path: Path, context: dict) -> None:
        super().__init__(app)
        self.model, self.name, self.path = model, name, path
        self.context = context
        self.options: dict[str, Any] = dict(OPTIONS)
        self.columns: list[Source] = []
        self.targets: dict[str, Target] = {}
        self.messages: list[str] = []
        self.verdict = ("", "text")  #: outcome of the last trial
        self.lines = 0
        self.skip = 0  #: lines at the start that are in Odoo already, after an import that stopped halfway
        self.index = self.top = 0
        self.room = 1
        try:
            self.number = self.session.call("base_import.import", "create", {"res_model": model})
        except ServerError as exc:
            if "base_import" in str(exc):
                raise OdooError(tr("Importeren kan niet: de module 'Base import' is niet geïnstalleerd in Odoo.")) from exc
            raise
        self.session.upload("/base_import/set_file", {"id": self.number}, path.name, path.read_bytes(),
                            KINDS.get(path.suffix.lower(), "application/octet-stream"))
        self.read()

    @property
    def title(self):
        return tr("Importeren: {name}", name=self.name)

    @property
    def subtitle(self):
        text = f"{self.path.name}   " + tr("{number} regels", number=self.lines)
        return text + ("   " + tr("de eerste {number} zijn al geïmporteerd", number=self.skip) if self.skip else "")

    def keys(self):
        return [("F2", tr("Importeren")), ("T", tr("Proef")), ("Enter", tr("Veld kiezen")), ("Del", tr("Overslaan")),
                ("N", tr("Nieuwe aanmaken")), ("F8", tr("Bestand")), *([("F9", tr("Alle meldingen"))] if self.messages else []),
                ("F12", tr("Terug"))]

    def read(self, *, keep: bool = False) -> None:
        """Let Odoo read the file and suggest a field for every column; ``keep`` holds on to the fields of before."""
        before = self.columns
        found = self.session.call("base_import.import", "parse_preview", [self.number], self.options, context=self.context)
        if found.get("error"):
            raise OdooError(tr("Dit bestand kan niet worden gelezen: {reason}", reason=clean(found["error"])))
        self.options.update({key: value for key, value in (found.get("options") or {}).items() if key in OPTIONS})
        self.targets = {target.path: target for target in flatten(found["fields"])}
        samples = found.get("preview") or []
        names = found.get("headers") or [tr("Kolom {number}", number=number + 1) for number in range(len(samples))]
        matches = {int(key): "/".join(path) for key, path in (found.get("matches") or {}).items()}
        self.columns = [Source(clean(name), ", ".join(clean(value) for value in sample if value), matches.get(number, ""))
                        for number, (name, sample) in enumerate(zip(names, samples))]
        if keep and len(before) == len(self.columns):
            for old, new in zip(before, self.columns):
                if (old.chosen or not new.path) and (not old.path or old.path in self.targets):
                    new.path, new.create, new.chosen = old.path, old.create, old.chosen
        lines = found.get("num_rows") or found.get("file_length") or 0  # the second is the name in Odoo 18
        self.lines = max(0, lines - self.options["has_headers"])
        self.messages, self.verdict = [], ("", "text")
        self.index = min(self.index, max(0, len(self.columns) - 1))

    # Drawing

    def draw(self, term, top, height):
        columns = term.size[1]
        below = min(len(self.messages), max(2, height // 3)) + 1 if self.verdict[0] else 0
        self.room = max(1, height - below - 2)
        self.index = max(0, min(self.index, len(self.columns) - 1))
        self.top = max(0, min(max(self.index - self.room + 1, self.top), self.index))
        first = min(max([width(c.name) for c in self.columns] + [12]), columns // 4)
        second = min(max([width(c.sample) for c in self.columns] + [10]), columns // 3)
        third = columns - first - second - 7
        for x, size, label in (1, first, tr("Kolom")), (first + 2, second, tr("Voorbeeld")), (first + second + 6, third, tr("Veld in Odoo")):
            term.put(top, x, pad(label, size), "head")
        for number, column in enumerate(self.columns[self.top:self.top + self.room]):
            y, here = top + 1 + number, self.top + number == self.index
            target = self.targets.get(column.path)
            text = target.label if target else column.path or tr("(overslaan)")
            if column.create:
                text += "  " + tr("[nieuwe aanmaken]")
            term.put(y, 1, pad(clip(column.name, first), first), "bright")
            term.put(y, first + 2, pad(clip(column.sample, second), second), "dim")
            term.put(y, first + second + 3, "→", "box")
            term.put(y, first + second + 6, pad(clip(text, third), third), "cursor" if here else "value" if target else "dim")
        if self.verdict[0]:
            y = top + height - below
            term.put(y, 1, self.verdict[0], self.verdict[1])
            for number, text in enumerate(self.messages[:below - 1]):
                term.put(y + 1 + number, 3, clip(text, columns - 5), "text")

    # Keys

    def handle(self, key):
        steps = {"UP": -1, "DOWN": 1, "PGUP": -self.room, "PGDN": self.room, "HOME": -len(self.columns), "END": len(self.columns)}
        column = self.columns[self.index] if self.columns else None
        if key in steps:
            self.index = max(0, min(len(self.columns) - 1, self.index + steps[key]))
        elif key == "F2":
            self.run()
        elif key.lower() == "t":
            self.trial()
        elif key == "F8":
            self.settings()
        elif key == "F9" and self.messages:
            self.app.message("\n".join(self.messages[:200]), tr("Meldingen"))
        elif column is None:
            return
        elif key in ("ENTER", "F4"):
            self.choose(column)
        elif key in ("DEL", "BACK"):
            column.path, column.create, column.chosen = "", False, True
            self._changed()
        elif key.lower() == "n":
            target = self.targets.get(column.path)
            if target and target.relation:
                column.create, column.chosen = not column.create, True
                self._changed()
            else:
                self.app.say(tr("Dit kan alleen bij een veld dat naar andere records verwijst."), "warn")

    def _changed(self) -> None:
        self.messages, self.verdict = [], ("", "text")

    def choose(self, column: Source) -> None:
        taken = {other.path for other in self.columns if other is not column}
        items = [("", tr("(overslaan)"))] + [
            (target.path, target.label + (" *" if target.required else "") + (" ✓" if target.path in taken else ""))
            for target in self.targets.values()]
        path = self.app.choose(tr("Veld voor '{name}'", name=column.name), items, column.path)
        if path is not None and path != column.path:
            column.path, column.create, column.chosen = path, False, True
            self._changed()

    def settings(self) -> None:
        """How to read the file; most of it Odoo finds out by itself."""
        options, csv = self.options, self.path.suffix.lower() in (".csv", ".txt")
        marks = {",": tr("komma"), ";": tr("puntkomma"), "\t": "Tab", " ": tr("spatie")}
        numbers = (options["float_thousand_separator"], options["float_decimal_separator"])
        sample = dt.date(2026, 12, 31)
        items: list[tuple[Any, str]] = [
            ("has_headers", tr("Eerste regel met kolomnamen: {answer}", answer=tr("ja") if options["has_headers"] else tr("nee")))]
        if len(options["sheets"]) > 1:
            items.append(("sheet", tr("Werkblad: {name}", name=clean(options["sheet"]))))
        if csv:
            items += [("separator", tr("Scheidingsteken: {mark}", mark=marks.get(options["separator"], options["separator"]))),
                      ("encoding", tr("Tekenset: {name}", name=options["encoding"] or "-"))]
        items += [("dates", tr("Datums: {sample}", sample=sample.strftime(options["date_format"]) if options["date_format"] else
                               tr("automatisch"))),
                  ("numbers", tr("Getallen: {sample}", sample=NUMBERS.get(numbers, "".join(numbers))))]
        choice = self.app.choose(tr("Bestand"), items)
        if choice == "has_headers":
            options["has_headers"] = not options["has_headers"]
            if self.skip:  # the first line counts now, or does not count any more
                self.skip += -1 if options["has_headers"] else 1
        elif choice == "sheet":
            sheet = self.app.choose(tr("Werkblad"), [(name, clean(name)) for name in options["sheets"]], options["sheet"])
            if not sheet:
                return
            if sheet != options["sheet"]:
                self.skip = 0
            options["sheet"] = sheet
        elif choice == "separator":
            mark = self.app.choose(tr("Scheidingsteken"), list(marks.items()), options["separator"])
            if not mark:
                return
            options["separator"] = mark
        elif choice == "encoding":
            name = self.app.choose(tr("Tekenset"), [(n, n) for n in ("utf-8", "utf-16", "windows-1252", "latin1", "latin2", "windows-1251",
                                                                     "big5", "gb18030", "shift_jis", "koi8_r")], options["encoding"])
            if not name:
                return
            options["encoding"] = name
        elif choice == "dates":
            style = self.app.choose(tr("Datums"), [("auto", tr("automatisch")), *((d, sample.strftime(d)) for d in DATES)],
                                    options["date_format"])
            if style:
                options["date_format"] = "" if style == "auto" else style
                options["datetime_format"] = f"{style} %H:%M:%S" if options["date_format"] else ""
                self._changed()
            return
        elif choice == "numbers":
            style = self.app.choose(tr("Getallen"), list(NUMBERS.items()), numbers)
            if style:
                options["float_thousand_separator"], options["float_decimal_separator"] = style
                self._changed()
            return
        else:
            return
        self.read(keep=choice in ("has_headers", "encoding"))

    # Importing

    def _send(self, dryrun: bool) -> tuple[int, list[dict]]:
        """Import everything in parts, each of them kept or refused as a whole; returns the number of records and the messages."""
        fields = [column.path or False for column in self.columns]
        names = [column.name.strip().lower() for column in self.columns]
        create = {column.path: True for column in self.columns if column.create}
        done, messages, skip = 0, [], self.skip
        while True:
            self.app.busy(tr("Proef") if dryrun else tr("Importeren"))
            options = {**self.options, "skip": skip, "limit": LIMIT, "name_create_enabled_fields": create}
            answer = self.session.call("base_import.import", "execute_import", [self.number], fields, names, options,
                                       dryrun=dryrun, context={**self.context, "tracking_disable": True})
            done += len(answer.get("ids") or [])
            for message in answer.get("messages") or []:
                rows = message.get("rows")
                start = skip + (2 if self.options["has_headers"] else 1)
                messages.append({**message, "first": rows["from"] + start if rows else 0, "last": rows["to"] + start if rows else 0})
            following = answer.get("nextrow") or 0
            if not dryrun and _wrong(messages):
                return done, messages
            if following <= skip:
                return done, messages
            skip = following
            if not dryrun:
                self.skip = skip  # after an error only what comes next has to be imported

    def _explain(self, messages: list[dict]) -> list[str]:
        """The messages as text; the same message for several lines only once."""
        found: dict[str, list[dict]] = {}
        for message in messages:
            found.setdefault(clean(message.get("message", "")), []).append(message)
        result = []
        for text, same in found.items():
            first, last = min(m["first"] for m in same), max(m["last"] for m in same)
            if len(same) > 1 and first:
                text = tr("Regel {first} en {number} andere: {text}", first=first, number=len(same) - 1, text=text)
            elif first:
                text = tr("Regel {first}: {text}", first=first if first == last else f"{first}-{last}", text=text)
            result.append(text)
        return result

    def trial(self) -> bool:
        """Import without keeping anything, to see what is wrong with the file."""
        if not any(column.path for column in self.columns):
            self.app.say(tr("Kies eerst een veld voor minstens één kolom."), "warn")
            return False
        done, messages = self._send(True)
        self.messages = self._explain(messages)
        wrong = _wrong(messages)
        if wrong:
            self.verdict = (tr("Zo kan het niet worden geïmporteerd:"), "error")
        else:
            self.verdict = (tr("Proef geslaagd: {number} records.", number=done), "good")
        return not wrong

    def run(self) -> None:
        if not self.trial():
            return
        question = tr("{number} regels importeren in '{title}'?", number=self.lines - self.skip, title=self.name)
        if self.messages:
            question += "\n\n" + "\n".join(self.messages[:10])
        if not self.app.confirm(question, tr("Importeren"), tr("Terug")):
            return
        self._changed()  # what the trial said is over once something is imported
        before = self.skip
        done, messages = self._send(False)
        if _wrong(messages):
            self.messages = self._explain(messages)
            text = tr("Er ging iets mis; {number} records zijn wel geïmporteerd.", number=done)
            if self.skip > before:
                text += " " + tr("F2 gaat daarna verder.")
            self.verdict = (text, "error")
            return
        self.app.pop(force=True)
        self.app.say(tr("{number} records geïmporteerd.", number=done), "good")
