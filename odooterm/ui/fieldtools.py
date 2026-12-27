"""What can be done with a field besides changing its value: translate it, or keep the value as a default."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..i18n import tr
from ..values import clean, html_to_text
from .dialogs import Prompt, TextEditor

if TYPE_CHECKING:
    from ..arch import FieldInfo
    from .form import FormScreen

NO_DEFAULT = ("one2many", "many2many", "binary", "properties", "json", "many2one_reference")


def field_actions(form: "FormScreen", info: "FieldInfo", readonly: bool) -> list[tuple[tuple, str]]:
    """The entries for the actions menu (F9) about the field under the cursor."""
    entries: list[tuple[tuple, str]] = []
    record = form.record
    if info.meta.get("translate") and not readonly and not form.dialog:
        entries.append((("translate", info), tr("Vertalen")))
    if not readonly and info.type not in NO_DEFAULT and not info.secret:
        entries.append((("default", info), tr("Standaardwaarde")))
    return entries if record.parent is None else []


def translate(form: "FormScreen", info: "FieldInfo") -> None:
    """Show the text in every language and change those the user picks."""
    app, session, name = form.app, form.session, info.name
    title = tr("Vertalen: {name}", name=form.label_of_field(form.record, info))
    languages = dict(session.call("res.lang", "get_installed"))
    changed, place = False, 0
    while True:
        terms, about = session.call(form.model, "get_field_translations", [form.record.id], name)
        if len(languages) < 2 or not terms:
            app.say(tr("Er is maar één taal geïnstalleerd.") if terms else tr("Dit veld bevat nog geen tekst."), "warn")
            break
        parts = bool(about.get("translation_show_source"))  # a long text is translated sentence by sentence
        terms.sort(key=lambda term: clean(languages.get(term["lang"], term["lang"])))
        if parts:  # keep the sentences in the order of the text
            order = {source: number for number, source in enumerate(dict.fromkeys(term["source"] for term in terms))}
            terms = sorted((term for term in terms if term["lang"] != "en_US"), key=lambda term: order[term["source"]])
        items: list[tuple[Any, str]] = []
        for number, term in enumerate(terms):
            if parts and (not number or terms[number - 1]["source"] != term["source"]):
                items.append((None, clean(term["source"])))
            text = html_to_text(term["value"]) if info.type == "html" else term["value"] or ""
            items.append((number, f"{clean(languages.get(term['lang'], term['lang']))}: {clean(text) or '-'}"))
        place = app.choose(title, items, place)
        if place is None:
            break
        term = terms[place]
        language, old = clean(languages.get(term["lang"], term["lang"])), term["value"] or ""
        if about.get("translation_type") == "text" and not parts:
            new = app.dialog(TextEditor(language, old))
        else:
            new = app.dialog(Prompt(language, clean(term["source"] or "") or title, old))
        if new is None or new == old:
            continue
        value: Any = {term["source"]: new or term["source"]} if parts else new or False
        session.call(form.model, "update_field_translations", [form.record.id], name, {term["lang"]: value})
        changed = True
        app.say(tr("Vertaling bewaard."), "good")
    if changed:
        form.reload(discard=True)


def set_default(form: "FormScreen", info: "FieldInfo") -> None:
    """Use the value of this field for every new record, for this user or for everyone."""
    app, session, name, record = form.app, form.session, info.name, form.record
    label = form.label_of_field(record, info)
    company = session.company_ids[0] if session.company_ids else False
    own = session.call("ir.default", "search_read", [
        ["field_id.model", "=", form.model], ["field_id.name", "=", name], ["user_id", "=", session.uid],
        ["company_id", "in", [company, False]]], ["condition"])
    value = record.data.get(name)
    text = form.text_value(record, info) or clean(value or "")
    items: list[tuple[Any, str]] = []
    if value or info.type == "boolean":
        items += [(None, f"{label}: {tr('Ja') if value is True else tr('Nee') if value is False else text}"),
                  ("me", tr("Bij nieuwe records invullen, alleen voor mij")),
                  ("all", tr("Bij nieuwe records invullen, voor alle gebruikers"))]
    if own:
        items.append(("clear", tr("Mijn standaardwaarde wissen")))
    if not items:
        app.say(tr("Vul eerst een waarde in."), "warn")
        return
    choice = app.choose(tr("Standaardwaarde"), items)
    if choice is None:
        return
    if choice == "clear":
        session.call("ir.default", "unlink", [row["id"] for row in own])
        app.say(tr("Standaardwaarde gewist."), "good")
        return
    condition = _condition(form, name)
    if condition is None:
        return
    session.call("ir.default", "set", form.model, name, value["id"] if isinstance(value, dict) else value,
                 choice == "me", True, condition)
    app.say(tr("Standaardwaarde bewaard."), "good")


def _condition(form: "FormScreen", name: str) -> str | bool | None:
    """Some fields can limit a default, such as only for this customer. ``False`` is always, ``None`` is back."""
    record = form.record
    items: list[tuple[Any, str]] = []
    for other, info in form.fields.items():
        value = record.data.get(other)
        if info.meta.get("change_default") and other != name and value:
            raw = value["id"] if isinstance(value, dict) else value
            items.append((f"{other}={raw}", tr("Alleen bij {label}: {value}", label=clean(form.label_of_field(record, info)),
                                               value=form.text_value(record, info))))
    if not items:
        return False
    choice = form.app.choose(tr("Wanneer?"), [("", tr("Altijd")), *items])
    return None if choice is None else choice or False
