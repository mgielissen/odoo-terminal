"""Every screen text is translated into every language, with the same placeholders."""

import ast
import re
from pathlib import Path

import pytest

from odooterm import i18n
from odooterm.ui import app, list as list_screen, login, search

SOURCE = Path(i18n.__file__).parent
LANGUAGES = [code for code in i18n.languages() if code != i18n.SOURCE]


@pytest.fixture(autouse=True)
def dutch_again():
    yield
    i18n.use("nl")


def used_texts() -> set[str]:
    found = {app.HELP, *list_screen.OPTIONS.values(), *dict(search.GRANULARITY).values(), *dict(login.FIELDS).values(), "API-sleutel"}
    for path in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("tr", "Text") \
                    and isinstance(node.args[0], ast.Constant):
                found.add(node.args[0].value)
    return found


def fields(text: str) -> list[str]:
    return sorted(set(re.findall(r"\{(\w+)\}", text)))


def test_languages_present():
    assert {"en", "de", "fr"} <= set(LANGUAGES)


@pytest.mark.parametrize("language", LANGUAGES)
def test_catalog_is_complete(language):
    catalog, used = i18n.load(language), used_texts()
    assert sorted(used - set(catalog)) == []
    assert sorted(set(catalog) - used) == []
    for text, translation in catalog.items():
        assert translation.strip(), text
        assert fields(text) == fields(translation), text


@pytest.mark.parametrize("language", ["nl", *LANGUAGES])
def test_fixed_shapes(language):
    """These texts are used in columns or word by word."""
    i18n.use(language)
    assert len({i18n.month(n) for n in range(1, 13)}) == 12
    assert len({i18n.weekday(n) for n in range(7)}) == 7
    assert [len(word) for word in i18n.tr("wk ma di wo do vr za zo").split()] == [2] * 8
    assert len(i18n.tr("Opt")) == 3 and len(i18n.tr("Tot")) == 3
    assert all(len(i18n.tr(label)) <= 14 for label in dict(login.FIELDS).values())
    assert len(i18n.tr("hele dag")) <= 10


def test_choice_of_language():
    assert i18n.use("de_CH") == "de" and i18n.tr("Opslaan") == "Speichern"
    assert i18n.use("nl_BE") == "nl" and i18n.tr("Opslaan") == "Opslaan"
    assert i18n.use("pt_BR") == "en" and i18n.tr("Opslaan") == "Save"
    assert i18n.use("C") == i18n.use(None) == "en"
