"""Messages, activities, attachments and chat."""

from __future__ import annotations

import html
import re
from typing import Any

from ..i18n import Text, tr
from ..richtext import Document
from ..values import clean, clip, display, html_to_text, pad, text_to_html, width, wrap
from .attach import Attachments, ask_file, open_attachment, upload
from .dialogs import Lookup, Prompt, TextEditor
from .list import lookup, select_records
from .screen import Screen

#: what is lost when a message that was written in the browser is edited as plain text
MENTION = re.compile(r"<a\b[^>]*>\s*@([^<]+)</a>")


def fetch_messages(session, route: str, target: dict, before: int | None = None, limit: int = 30) -> tuple[dict, list[int]]:
    """The newest messages (older than ``before``): the data and the ids, for every supported Odoo version."""
    params: dict = {"limit": limit, **({"before": before} if before else {})}
    if session.major >= 20:
        store = request_store(session, route, {**target, "fetch_params": params})
        return store, [i for answer in store.get("DataResponse") or [] for i in answer.get("messages") or []]
    answer = session.jsonrpc(route, {**target, **(params if session.major < 19 else {"fetch_params": params})})
    return answer, answer["messages"]


def request_store(session, name: str, params: dict) -> dict:
    """One request to the message store of Odoo 19 and 20."""
    if session.major >= 20:
        return session.jsonrpc("/mail/store", {"fetch_params": [[name, params, 1]], "context": session.context}) or {}
    return session.jsonrpc("/mail/action", {"fetch_params": [[name, params]], "context": session.context}) or {}


def read_messages(store: dict, ids: list[int], locale) -> list[dict]:
    """Turn Odoo's answer into simple messages."""
    data = store.get("data") if "data" in store else store
    people = {p["id"]: p.get("name") or "" for p in data.get("res.partner") or []}
    subtypes = {s["id"]: s.get("description") or "" for s in data.get("mail.message.subtype") or []}
    files = {a["id"]: a.get("name") or "" for a in data.get("ir.attachment") or []}
    found = {m["id"]: m for m in data.get("mail.message") or []}
    result = []
    for message_id in ids:
        message = found.get(message_id)
        if not message:
            continue
        body = message.get("body")
        text = html_to_text(body[1] if isinstance(body, (list, tuple)) else body)
        lines = [text] if text else []
        raw = str(body[1] if isinstance(body, (list, tuple)) else body or "")
        parent = found.get(_id(message.get("parent_id") or message.get("parentMessage")))
        subtype = subtypes.get(_id(message.get("subtype_id"))) or message.get("subtype_description")
        if subtype and clean(subtype) != clean(text):
            lines.insert(0, clean(subtype))
        for change in message.get("trackingValues") or []:
            info = change.get("fieldInfo") or change  # Odoo 18 has no separate fieldInfo
            meta = {"type": info.get("fieldType") if info.get("fieldType") != "many2one" else "char"}
            if meta["type"] == "selection":
                meta["type"] = "char"
            old, new = (_tracked(change.get(k), meta, info, locale) for k in ("oldValue", "newValue"))
            lines.append(f"  {clean(info.get('changedField', ''))}: {old} → {new}")
        attached = [(_id(a), clean(files.get(_id(a)) or "?")) for a in message.get("attachment_ids") or []]
        if attached:
            lines.append("  " + tr("Bijlagen: {name}", name=", ".join(name for _, name in attached)))
        if not lines and message.get("message_type") == "comment":
            lines = [tr("(verwijderd)")]
        if parent and parent.get("body"):  # what this is an answer to
            old = parent["body"]
            old = " ".join(html_to_text(old[1] if isinstance(old, (list, tuple)) else old).split())
            lines.insert(0, f"> {_author(parent, people)}: {clip(old, 50)}")
        kinds = {"email": tr("E-mail"), "comment": tr("Bericht"), "notification": tr("Systeem"), "auto_comment": tr("Bericht"),
                 "email_outgoing": tr("E-mail")}
        result.append({"id": message_id, "author": _author(message, people), "date": locale.datetime(message.get("date")),
                       "kind": kinds.get(message.get("message_type"), ""), "text": "\n".join(lines) or tr("(leeg)"),
                       "model": (message.get("thread") or {}).get("model") or message.get("model"),
                       "res_id": (message.get("thread") or {}).get("id") or message.get("res_id"),
                       "record": message.get("record_name") or "", "files": attached, "body": raw,
                       "type": message.get("message_type"), "empty": not text and not attached,
                       "edited": "o-mail-Message-edited" in raw and bool(text or attached),
                       "partner": _id(message.get("author_id") or message.get("author"))})
    return result


def _author(message: dict, people: dict[int, str]) -> str:
    return people.get(_id(message.get("author_id") or message.get("author"))) or clean(message.get("email_from") or "") or tr("Systeem")


def _tracked(value: Any, meta: dict, info: dict, locale) -> str:
    currency = info.get("currencyId")
    if isinstance(value, dict):  # Odoo 18
        value, currency = value.get("value"), value.get("currencyId")
    return display(value, meta, locale, currency=currency or None) or "-"


def _id(value: Any) -> Any:
    return value.get("id") if isinstance(value, dict) else value


def schedule(app, model: str, record_id: int, kind: int | None = None) -> None:
    """Open Odoo's window to plan an activity, possibly with the type already filled in."""
    from .form import FormScreen
    context = {"active_model": model, "active_id": record_id, "active_ids": [record_id]}
    if kind:
        context["default_activity_type_id"] = kind
    action = {"name": tr("Activiteit plannen"), "views": [(False, "form")], "context": context}
    app.push(FormScreen(app, "mail.activity.schedule", None, action=action, dialog=True))


class ChatterScreen(Screen):
    help = (Text("F6 schrijft een notitie (alleen voor collega's), F7 verstuurt een bericht naar de "
                 "volgers, F8 plant een activiteit. Met F6 voegt u in het tekstvenster een bijlage toe. "
                 "Enter op een activiteit rondt die af. Enter op een bericht beantwoordt, wijzigt of verwijdert "
                 "het, of opent een bijlage. "
                 "Typ @ in de tekst om iemand te noemen; die krijgt dan bericht."))

    def __init__(self, app, model: str, record_id: int, title: str) -> None:
        super().__init__(app)
        self.model, self.record_id = model, record_id
        self.name = title
        self.top = 0
        self.messages: list[dict] = []
        self.activities: list[dict] = []
        self.more = False
        self.index = 0
        self.mentioned: dict[int, str] = {}  #: partners picked after an @
        self.found: dict[int, str] = {}
        self.files = Attachments(app)  #: to send with the text that is being written
        self.spans: list[tuple[int, int]] = []  #: first and last line of every activity and message
        self.room = 1
        self.reload()

    @property
    def message(self) -> dict | None:
        """The message under the cursor."""
        place = self.index - len(self.activities)
        return self.messages[place] if 0 <= place < len(self.messages) else None

    @property
    def title(self):
        return tr("Berichten: {name}", name=self.name)

    @property
    def subtitle(self):
        number = f"{len(self.messages)}{'+' if self.more else ''}"
        parts = [tr("1 bericht") if number == "1" else tr("{number} berichten", number=number)]
        if self.activities:
            number = len(self.activities)
            parts.insert(0, tr("1 geplande activiteit") if number == 1 else tr("{number} geplande activiteiten", number=number))
        return ", ".join(parts)

    def keys(self):
        keys = [("F6", tr("Notitie")), ("F7", tr("Bericht")), ("F8", tr("Activiteit")), ("F9", tr("Meer"))]
        if self.index < len(self.activities):
            keys.insert(0, ("Enter", tr("Activiteit afronden")))
        elif self.message:
            keys.insert(0, ("Enter", tr("Dit bericht")))
        return [*keys, ("PgUp/PgDn", tr("Bladeren")), ("F5", tr("Verversen")), ("F12", tr("Terug"))]

    route = "/mail/thread/messages"

    def _fetch(self, before: int | None = None) -> list[dict]:
        store, ids = fetch_messages(self.session, self.route,
                                    {"thread_model": self.model, "thread_id": self.record_id}, before)
        self.more = len(ids) >= 30
        return read_messages(store, ids, self.app.locale)

    def reload(self):
        self.activities = self.session.call(
            "mail.activity", "search_read", [["res_model", "=", self.model], ["res_id", "=", self.record_id]],
            ["activity_type_id", "summary", "date_deadline", "user_id", "state", "can_write"], order="date_deadline")
        self.messages = self._fetch()
        self.top = self.index = 0

    def resume(self) -> None:
        """Read everything again, but stay at the same message."""
        message, index, top = self.message, self.index, self.top
        self.reload()
        if message is None:
            self.index = min(index, max(0, len(self.activities) - 1))
        elif message["id"] in (ids := [m["id"] for m in self.messages]):
            self.index, self.top = len(self.activities) + ids.index(message["id"]), top

    def heading(self, message: dict) -> str:
        """Who wrote it, for above the message."""
        return clean(message["author"])

    def lines(self, columns: int) -> list[tuple[str, str]]:
        locale = self.app.locale
        result: list[tuple[str, str]] = []
        self.spans = []
        if self.activities:
            result.append((tr("Geplande activiteiten"), "head"))
            styles = {"overdue": "danger", "today": "warn"}
            for index, activity in enumerate(self.activities):
                kind = clean((activity["activity_type_id"] or [0, tr("Activiteit")])[1])
                who = clean((activity["user_id"] or [0, ""])[1])
                text = f"{locale.date(activity['date_deadline'])}  {kind}: {clean(activity['summary'] or '')}  ({who})"
                result.append((pad(text, columns - 3), "cursor" if index == self.index else styles.get(activity["state"], "text")))
                self.spans.append((len(result) - 1 if index else 0, len(result) - 1))
            result.append(("", "text"))
        for message in self.messages:
            here, first = len(self.spans) == self.index, len(result)
            head = f"{message['date']}  {self.heading(message)}  [{message['kind']}]"
            if message["edited"]:
                head += "  " + tr("(bewerkt)")
            result.append((pad(head, columns - 3) if here else head, "cursor" if here else "bright"))
            result += [("  " + line, "text") for line in wrap(message["text"], columns - 6)]
            self.spans.append((first, len(result) - 1))
            result.append(("", "text"))
        if self.more:
            result.append((tr("Blader verder voor oudere berichten..."), "dim"))
        elif not self.messages:
            result.append((tr("Er zijn nog geen berichten."), "dim"))
        return result

    def draw(self, term, top, height):
        columns = term.size[1]
        lines = self.lines(columns)
        self.room, self.length = height, len(lines)
        self.top = max(0, min(self.top, len(lines) - height))
        for row, (text, style) in enumerate(lines[self.top:self.top + height]):
            term.put(top + row, 1, text, style, columns - 2)
        if self.top + height < len(lines):
            term.put(top + height - 1, columns - 2 - width(tr("meer ↓")), " " + tr("meer ↓"), "bright")

    def handle(self, key):
        steps = {"DOWN": 1, "PGDN": self.room - 1, " ": self.room - 1, "UP": -1, "PGUP": 1 - self.room}
        if key in ("UP", "DOWN"):
            self._move(steps[key])
        elif key in steps:
            self._page(steps[key])
        elif key == "HOME":
            self.top = self.index = 0
        elif key == "F5":
            self.reload()
        elif key in ("F6", "F7"):
            self.write(note=key == "F6")
        elif key == "F8":
            self.schedule()
        elif key == "ENTER" and self.index < len(self.activities):
            self.finish_activity()
        elif key == "ENTER" and self.message:
            self.message_menu(self.message)
        elif key == "F9":
            self.show_actions()

    def _older(self) -> None:
        if self.more and self.messages:
            self.messages += self._fetch(self.messages[-1]["id"])
            self.lines(self.app.term.size[1])

    def _move(self, step: int) -> None:
        """To the next message; a message that is longer than the screen is scrolled through first."""
        if not self.spans:
            return
        first, last = self.spans[min(self.index, len(self.spans) - 1)]
        if step > 0 and last >= self.top + self.room or step < 0 and first < self.top:
            self.top += step
            return
        if step > 0 and self.index + 1 >= len(self.spans):
            self._older()
        self.index = max(0, min(len(self.spans) - 1, self.index + step))
        first, last = self.spans[self.index]
        if last >= self.top + self.room and step > 0:
            self.top = min(first, last - self.room + 1)
        elif first < self.top:
            self.top = max(first, last - self.room + 1)

    def _page(self, step: int) -> None:
        if step > 0 and self.top + self.room + step >= self.length:
            self._older()
            self.length = max(self.length, self.spans[-1][1] + 1 if self.spans else 0)
        top = max(0, min(self.top + step, self.length - self.room))
        if top == self.top:  # already at the end
            self.index = max(0, len(self.spans) - 1) if step > 0 else 0
            return
        self.top = top
        self.index = next((i for i, (first, _) in enumerate(self.spans) if first >= top), max(0, len(self.spans) - 1))

    def copies(self):
        message = self.message
        if not message:
            return []
        text = html_to_text(message["body"]) or message["text"]
        return [(tr("Tekst van dit bericht"), text), (tr("Met naam en datum"), f"{message['date']}  {clean(message['author'])}\n{text}")]

    # One message

    def message_menu(self, message: dict) -> None:
        """What can be done with a message."""
        mine = message["partner"] == self.session.info.get("partner_id")
        items: list[tuple[Any, str]] = [(("file", number), tr("Openen: {name}", name=name)) for number, name in message["files"]]
        if message["type"] != "notification" and message["model"]:
            items.insert(0, (("reply",), tr("Beantwoorden")))
            if message["type"] == "comment" and (mine or self.session.info.get("is_admin")) and not message["empty"]:
                items += [(("edit",), tr("Wijzigen")), (("delete",), tr("Verwijderen"))]
        items += self.more_choices(message)
        if not items:
            self.app.say(tr("Met dit bericht kunt u hier niets doen."), "warn")
            return
        choice = self.app.choose(f"{clip(clean(message['author']), 30)}  {message['date']}", items)
        if choice is None:
            return
        if choice[0] == "file":
            open_attachment(self.app, choice[1])
        else:
            getattr(self, f"{choice[0]}_message")(message)

    def more_choices(self, message: dict) -> list[tuple[Any, str]]:
        return []

    def reply_message(self, message: dict) -> None:
        """Answer in the same place: in a chat below the message, elsewhere the author is mentioned."""
        if message["model"] == "discuss.channel":
            if self._chat(message["res_id"], message):
                self.reload()
            return
        note = bool(self.session.call("mail.message", "search_count", [["id", "=", message["id"]], ["subtype_id.internal", "=", True]]))
        text = self.unsent
        if not text and message["partner"] and message["partner"] != self.session.info.get("partner_id"):
            self.mentioned[message["partner"]] = clean(message["author"]).strip()
            text = f"@{self.mentioned[message['partner']]} "
        self.write(note, text, (message["model"], message["res_id"]))

    def edit_message(self, message: dict) -> None:
        kept, self.mentioned = self.mentioned, {}
        for link, name in ((found.group(0), found.group(1)) for found in MENTION.finditer(message["body"])):
            if partner := re.search(r'data-oe-id="(\d+)"', link):
                self.mentioned[int(partner.group(1))] = html.unescape(name).strip()
        files = Attachments(self.app, message["files"])
        try:
            old = re.sub(r"""<span class=["']o-mail-Message-edited["'][^>]*?(/>|></span>)""", "", message["body"])  # Odoo adds this again
            body = self.app.dialog(TextEditor(tr("Bericht wijzigen"), Document(old), mention=self._mention, files=files))
            if body is None or body == old and files.stored == message["files"] and not files.files:
                return
            if not body and not files:
                self.delete_message(message)
                return
            data = self._data(body, "")
            for number in files.removed:
                self.session.call("ir.attachment", "unlink", [number])
            self._update(message, {"body": data["body"], "attachment_ids": files.send(), "partner_ids": data.get("partner_ids", [])})
        finally:
            self.mentioned = kept
        self.app.say(tr("Bericht gewijzigd."), "good")
        self.resume()

    def delete_message(self, message: dict) -> None:
        if self.app.confirm(tr("Dit bericht verwijderen? Wie het al per e-mail kreeg, houdt het.") if message["model"] != "discuss.channel"
                            else tr("Dit bericht verwijderen?")):
            self._update(message, {"body": "", "attachment_ids": []})
            self.app.say(tr("Bericht verwijderd."), "good")
            self.resume()

    def _update(self, message: dict, data: dict) -> None:
        self.session.jsonrpc("/mail/message/update_content", {
            "message_id": message["id"], **(data if self.session.major < 19 else {"update_data": data})})

    # Writing

    unsent = ""  #: text that was typed but not sent, because the user went back or sending failed

    def _mention(self) -> str:
        """Ask who to mention; the name goes after the @ and that person gets a message."""
        person = self.app.dialog(Lookup(tr("Wie noemen?"), self._people, create=False))
        if not person or person[0] == "clear":
            return ""
        if person[0] == "more":
            rows = select_records(self.app, "res.partner", [], {}, tr("Wie noemen?"), text=person[1])
            if not rows:
                return ""
            partner = rows[0]["id"]
            name = self.session.call("res.partner", "read", [partner], ["name"])[0]["name"]
        else:
            partner, name = person[1], self.found[person[1]]
        self.mentioned[partner] = clean(name).strip()
        return self.mentioned[partner] + " "

    def _people(self, text: str) -> list[tuple[int, str]]:
        """Colleagues first, then the other contacts with their address: they get an e-mail."""
        wanted = [["name", "ilike", text]] if text else []
        colleagues = self.session.call("res.partner", "search_read", [["user_ids.share", "=", False], *wanted],
                                       ["name"], limit=40, order="name")
        others = self.session.call("res.partner", "search_read", [
            ["id", "not in", [row["id"] for row in colleagues]], ["email", "!=", False], *wanted],
            ["name", "email"], limit=20, order="name") if text else []
        self.found = {row["id"]: clean(row["name"] or "").strip() for row in [*colleagues, *others] if row["name"]}
        return [(row["id"], f"{clean(row['name'])}  <{clean(row['email'])}>" if "email" in row else clean(row["name"]))
                for row in [*colleagues, *others] if row["name"]]

    def _data(self, body: str, subtype: str) -> dict:
        """What to post; only the people whose name is still in the text are mentioned."""
        partners, links = [], {}
        for found in MENTION.finditer(body):  # is a link already
            links[f"\0{len(links)}-\0"] = found[0]
            if partner := re.search(r'data-oe-id="(\d+)"', found[0]):
                partners.append(int(partner[1]))
        for mark, link in links.items():
            body = body.replace(link, mark)
        for partner, name in sorted(self.mentioned.items(), key=lambda pair: -len(pair[1])):
            shown = html.escape(f"@{name}")
            if shown in body:
                partners += [partner] if partner not in partners else []
                links[f"\0{partner}\0"] = (f'<a href="{self.session.url}/web#model=res.partner&amp;id={partner}" class="o_mail_redirect" '
                                          f'data-oe-id="{partner}" data-oe-model="res.partner" target="_blank">{shown}</a>')
                body = body.replace(shown, f"\0{partner}\0")
        for mark, link in links.items():
            body = body.replace(mark, link)
        return {"body": body, "message_type": "comment", "subtype_xmlid": subtype, **({"partner_ids": partners} if partners else {})}

    def write(self, note: bool, text: str = "", target: tuple[str, int] | None = None) -> None:
        """Write a note or a message, on this record or on that of a message in the inbox."""
        model, record_id = target or (self.model, self.record_id)
        title = tr("Notitie voor collega's") if note else tr("Bericht aan alle volgers")
        text = self.app.dialog(TextEditor(title, text or self.unsent, mention=self._mention, files=self.files))
        if text is None or not text.strip() and not self.files:
            return
        self.unsent = text
        data = self._data(text_to_html(text), "mail.mt_note" if note else "mail.mt_comment")
        if not note:
            names = [clean(f["partner_id"][1]) for f in self.session.call(
                "mail.followers", "search_read", [["res_model", "=", model], ["res_id", "=", record_id]],
                ["partner_id"]) if f["partner_id"]]
            names += [name for name in (self.mentioned[i] for i in data.get("partner_ids", [])) if name not in names]
            question = tr("Dit bericht gaat naar:") + "\n" + "\n".join(names[:15]) if names else \
                tr("Er zijn geen volgers; het bericht wordt alleen bewaard.")
            if not self.app.confirm(question + "\n\n" + tr("Versturen?"), tr("Versturen"), tr("Terug")):
                return
        self.post(data, model, record_id)
        self.app.say(tr("Notitie bewaard.") if note else tr("Bericht verstuurd."), "good")
        self.reload()

    def post(self, data: dict, model: str, record_id: int) -> None:
        """Send the text with its files, and forget them once that has worked."""
        if self.files:
            data["attachment_ids"] = self.files.send()
        self.session.jsonrpc("/mail/message/post", {"thread_model": model, "thread_id": record_id,
                                                    "post_data": data, "context": self.session.context})
        self.unsent, self.mentioned, self.files = "", {}, Attachments(self.app)

    def _chat(self, channel: int, parent: dict | None = None, first: str = "") -> bool:
        """Ask for a chat message and send it; ``first`` is the letter that was already typed."""
        label = tr("Antwoord aan {name}", name=clean(parent["author"])) if parent else self.name
        prompt = Prompt(tr("Bericht"), label, "" if first else self.unsent, mention=self._mention, files=self.files)
        if first:
            prompt.handle(first)
        text = self.app.dialog(prompt)
        if text is None or not text.strip() and not self.files:
            return False
        self.unsent = text
        self.post({**self._data(text_to_html(text), "mail.mt_comment"), **({"parent_id": parent["id"]} if parent else {})}, "discuss.channel", channel)
        return True

    def schedule(self) -> None:
        schedule(self.app, self.model, self.record_id)

    def finish_activity(self) -> None:
        activity = self.activities[min(self.index, len(self.activities) - 1)]
        name = clean(activity["summary"] or (activity["activity_type_id"] or [0, tr("Activiteit")])[1])
        choice = self.app.choose(name, [("done", tr("Afronden")), ("next", tr("Afronden en de volgende plannen")),
                                        ("edit", tr("Wijzigen")), ("cancel", tr("Annuleren (verwijderen)"))])
        if choice in ("done", "next"):
            feedback = self.app.ask(tr("Afronden"), tr("Resultaat (mag leeg blijven):"))
            if feedback is None:
                return
            if choice == "done":
                self.session.call("mail.activity", "action_feedback", [activity["id"]], feedback=feedback)
            else:
                action = self.session.call("mail.activity", "action_feedback_schedule_next", [activity["id"]], feedback=feedback)
                self.reload()
                if action:
                    self.app.actions.run(action)
                return
            self.app.say(tr("Activiteit afgerond."), "good")
        elif choice == "edit":
            from .form import edit_record
            edit_record(self.app, "mail.activity", activity["id"], {}, name)
        elif choice == "cancel":
            if not self.app.confirm(tr("Activiteit '{name}' verwijderen?", name=name)):
                return
            self.session.call("mail.activity", "unlink", [activity["id"]])
        if choice:
            self.reload()

    def show_actions(self) -> None:
        me = self.session.info.get("partner_id")
        followers = self.session.call("mail.followers", "search_read",
                                      [["res_model", "=", self.model], ["res_id", "=", self.record_id]], ["partner_id"])
        mine = any(f["partner_id"] and f["partner_id"][0] == me for f in followers)
        choice = self.app.choose(tr("Berichten"), [
            ("followers", tr("Volgers tonen ({number})", number=len(followers))), ("add", tr("Volger toevoegen")),
            ("follow", tr("Niet meer volgen") if mine else tr("Zelf volgen")), ("files", tr("Bijlagen"))])
        if choice == "followers":
            self.app.message("\n".join(clean(f["partner_id"][1]) for f in followers if f["partner_id"]) or tr("Niemand"), tr("Volgers"))
        elif choice == "add":
            row = lookup(self.app, "res.partner", [], {}, tr("Volger toevoegen"), create=False)
            if row:
                self.session.call(self.model, "message_subscribe", [self.record_id], [row["id"]])
                self.app.say(tr("{display_name} volgt dit nu.", display_name=row['display_name']), "good")
        elif choice == "follow":
            self.session.call(self.model, "message_unsubscribe" if mine else "message_subscribe", [self.record_id], [me])
            self.app.say(tr("U volgt dit niet meer.") if mine else tr("U volgt dit nu."), "good")
        elif choice == "files":
            self.app.push(AttachmentsScreen(self.app, self.model, self.record_id, self.name))


class PickScreen(Screen):
    """Simple list with one cursor."""

    empty = Text("Niets gevonden.")

    def __init__(self, app) -> None:
        super().__init__(app)
        self.rows: list[dict] = []
        self.index = self.top = 0
        self.reload()

    def reload(self) -> None:
        raise NotImplementedError

    def resume(self):
        self.reload()

    def text(self, row: dict) -> str:
        raise NotImplementedError

    def draw(self, term, top, height):
        columns = term.size[1]
        self.room = height - 1
        self.index = max(0, min(self.index, len(self.rows) - 1))
        self.top = max(0, min(max(self.index - self.room + 1, self.top), self.index))
        for number, row in enumerate(self.rows[self.top:self.top + self.room]):
            style = "cursor" if self.top + number == self.index else "text"
            term.put(top + 1 + number, 2, pad(self.text(row), columns - 4), style)
        if not self.rows:
            term.put(top + 2, 2, self.empty, "dim")

    def handle(self, key):
        steps = {"UP": -1, "DOWN": 1, "PGUP": -self.room, "PGDN": self.room}
        if key in steps:
            self.index = max(0, min(len(self.rows) - 1, self.index + steps[key]))
        elif key == "F5":
            self.reload()
        else:
            self.act(key, self.rows[self.index] if self.rows else None)

    def act(self, key: str, row: dict | None) -> None:
        raise NotImplementedError


class AttachmentsScreen(PickScreen):
    empty = Text("Er zijn geen bijlagen. F6 voegt er een toe.")
    help = Text("Enter toont of bewaart de bijlage, F6 voegt een bestand toe, Del verwijdert.")

    def __init__(self, app, model: str, record_id: int, title: str) -> None:
        self.model, self.record_id, self.name = model, record_id, title
        super().__init__(app)

    @property
    def title(self):
        return tr("Bijlagen: {name}", name=self.name)

    def keys(self):
        return [("Enter", tr("Openen")), ("F6", tr("Toevoegen")), ("Del", tr("Verwijderen")), ("F5", tr("Verversen")), ("F12", tr("Terug"))]

    def reload(self):
        self.rows = self.session.call("ir.attachment", "search_read",
                                      [["res_model", "=", self.model], ["res_id", "=", self.record_id]],
                                      ["name", "file_size", "create_date", "create_uid"], order="id desc")

    def text(self, row):
        who = clean(row["create_uid"][1]) if row["create_uid"] else ""
        size = f"{(row['file_size'] or 0) // 1024 + 1} kB"
        return f"{self.app.locale.datetime(row['create_date'])}  {size:>9}  {clean(row['name'])}  ({who})"

    def act(self, key, row):
        if key == "F6":
            path = ask_file(self.app)
            if path:
                upload(self.app, path, self.model, self.record_id)
                self.reload()
                self.app.say(tr("{name} toegevoegd.", name=path.name), "good")
        elif row and key == "ENTER":
            open_attachment(self.app, row["id"])
        elif row and key == "DEL" and self.app.confirm(tr("Bijlage '{name}' verwijderen?", name=clean(row['name']))):
            self.session.call("ir.attachment", "unlink", [row["id"]])
            self.reload()


class ChannelsScreen(PickScreen):
    title = Text("Chat")
    empty = Text("U neemt nog niet deel aan een kanaal.")
    help = Text("Enter opent een gesprek. F6 begint een gesprek met een collega, F7 neemt deel aan een kanaal.")

    def keys(self):
        return [("Enter", tr("Openen")), ("F6", tr("Nieuw gesprek")), ("F7", tr("Kanaal zoeken")), ("F5", tr("Verversen")), ("F12", tr("Terug"))]

    def reload(self):
        channels = self.session.call("discuss.channel", "search_read", [["is_member", "=", True]],
                                     ["display_name", "channel_type", "message_needaction_counter", "last_interest_dt"],
                                     order="last_interest_dt desc")
        self.rows = [{"inbox": True, "display_name": tr("Postvak IN (berichten voor mij)")}, *channels]

    def text(self, row):
        if row.get("inbox"):
            return row["display_name"]
        sign = "#" if row["channel_type"] == "channel" else "@"
        number = row["message_needaction_counter"]
        new = "  " + tr("({number} nieuw)", number=number) if number else ""
        return f"{sign} {clean(row['display_name'])}{new}"

    def act(self, key, row):
        if key == "ENTER" and row:
            if row.get("inbox"):
                self.app.push(InboxScreen(self.app))
            else:
                self.app.push(ChatScreen(self.app, row["id"], row["display_name"]))
        elif key == "F6":
            person = lookup(self.app, "res.users", [["share", "=", False], ["id", "!=", self.session.uid]], {}, tr("Gesprek met"), create=False)
            if person:
                partner = self.session.call("res.users", "read", [person["id"]], ["partner_id"])[0]["partner_id"][0]
                if self.session.major < 19:
                    store = self.session.call("discuss.channel", "channel_get", partners_to=[partner])
                else:
                    store = request_store(self.session, "/discuss/get_or_create_chat", {"partners_to": [partner]})
                answers = [_id(a["channel"]) for a in store.get("DataResponse") or [] if a.get("channel")]
                channels = answers or [_id(c) for c in store.get("discuss.channel") or []]
                if channels:
                    self.app.push(ChatScreen(self.app, channels[0], person["display_name"]))
        elif key == "F7":
            channel = lookup(self.app, "discuss.channel", [["channel_type", "=", "channel"]], {}, tr("Kanaal"), create=False)
            if channel:
                partners = [self.session.info["partner_id"]]
                if self.session.major >= 20:
                    request_store(self.session, "/discuss/channel/add_members",
                                  {"channel_id": channel["id"], "partner_ids": partners})
                else:
                    self.session.call("discuss.channel", "add_members", [channel["id"]], partners)
                self.app.push(ChatScreen(self.app, channel["id"], channel["display_name"]))


class ChatScreen(ChatterScreen):
    """One channel or conversation; new messages are at the top."""

    wait = 5000
    help = Text("Enter of F6 schrijft een bericht; F6 in dat venster voegt een bijlage toe. ↑↓ kiest een bericht en F9 "
                "beantwoordt, wijzigt of verwijdert het, of opent een bijlage. Nieuwe berichten verschijnen vanzelf.")

    def __init__(self, app, channel_id: int, title: str) -> None:
        super().__init__(app, "discuss.channel", channel_id, title)

    @property
    def title(self):
        return tr("Chat: {name}", name=self.name)

    @property
    def subtitle(self):
        return tr("Nieuwste bericht bovenaan")

    def keys(self):
        return [("Enter", tr("Schrijven")), ("↑↓", tr("Kiezen")), ("F9", tr("Dit bericht")), ("PgUp/PgDn", tr("Bladeren")), ("F5", tr("Verversen")), ("F12", tr("Terug"))]

    def _fetch(self, before=None):
        store, ids = fetch_messages(self.session, "/discuss/channel/messages", {"channel_id": self.record_id}, before)
        self.more = len(ids) >= 30
        messages = read_messages(store, ids, self.app.locale)
        if messages and not before:
            self.session.jsonrpc("/discuss/channel/mark_as_read", {"channel_id": self.record_id,
                                                                   "last_message_id": messages[0]["id"]})
        return messages

    def reload(self):
        self.activities = []
        self.messages = self._fetch()
        self.top = self.index = 0

    def idle(self) -> None:
        """Show new and changed messages as they come in, unless the user is reading back."""
        if self.top == 0:
            chosen, more = self.message if self.index else None, self.more
            messages = self._fetch()
            if messages and messages != self.messages[:len(messages)]:
                older = [m for m in self.messages if m["id"] < messages[-1]["id"]]
                self.more = more if older else self.more
                self.messages = messages + older
                ids = [m["id"] for m in self.messages]
                if chosen and chosen["id"] in ids:
                    self.index = ids.index(chosen["id"])

    def handle(self, key):
        if key in ("ENTER", "F6") or (len(key) == 1 and key != " "):
            if self._chat(self.record_id, first=key if len(key) == 1 else ""):
                self.reload()
        elif key == "F9" and self.message:
            self.message_menu(self.message)
        elif key not in ("F7", "F8", "F9"):
            super().handle(key)


class InboxScreen(ChatterScreen):
    help = Text("Enter opent het document of gesprek bij het gekozen bericht. F9 beantwoordt het, markeert het als gelezen of "
                "opent een bijlage. F6 markeert alles als gelezen.")

    def __init__(self, app) -> None:
        super().__init__(app, "mail.box", 0, tr("Postvak IN"))

    @property
    def title(self):
        return tr("Postvak IN")

    def keys(self):
        return [("Enter", tr("Document openen")), ("F9", tr("Dit bericht")), ("F6", tr("Alles gelezen")), ("F5", tr("Verversen")), ("F12", tr("Terug"))]

    def _fetch(self, before=None):
        if self.session.major >= 20:  # the inbox became part of the browser's own menu
            found = self.session.call("mail.message", "search_read",
                                      [["needaction", "=", True], *([["id", "<", before]] if before else [])],
                                      ["author_id", "email_from", "body", "date", "message_type", "model", "res_id",
                                       "record_name", "attachment_ids"], limit=30, order="id desc")
            files = [number for m in found for number in m["attachment_ids"]]
            store: dict = {"mail.message": [{**m, "author_id": (m["author_id"] or [False])[0]} for m in found],
                           "res.partner": [{"id": m["author_id"][0], "name": m["author_id"][1]} for m in found if m["author_id"]],
                           "ir.attachment": self.session.call("ir.attachment", "read", files, ["name"]) if files else []}
            ids = [m["id"] for m in found]
        else:
            store, ids = fetch_messages(self.session, "/mail/inbox/messages", {}, before)
        self.more = len(ids) >= 30
        messages = read_messages(store, ids, self.app.locale)
        return messages

    def heading(self, message: dict) -> str:
        if not message["record"]:
            return super().heading(message)
        return tr("{author} over {record}", author=clean(message["author"]), record=clean(message["record"]))

    def more_choices(self, message):
        return [(("read",), tr("Als gelezen markeren"))]

    def read_message(self, message: dict) -> None:
        self.session.call("mail.message", "set_message_done", [message["id"]])
        self.reload()

    def reload(self):
        self.activities = []
        self.messages = self._fetch()
        self.top = self.index = 0

    def handle(self, key):
        if key == "ENTER":
            message = self.message
            if not message or not message["model"] or not message["res_id"]:
                return
            if message["model"] == "discuss.channel":
                self.app.push(ChatScreen(self.app, message["res_id"], message["record"] or message["author"]))
            else:
                self.app.actions.run({"type": "ir.actions.act_window", "res_model": message["model"], "res_id": message["res_id"],
                                      "views": [(False, "form")]})
        elif key == "F9" and self.message:
            self.message_menu(self.message)
        elif key == "F6":
            if self.messages and self.app.confirm(tr("Alle berichten als gelezen markeren?")):
                self.session.call("mail.message", "mark_all_as_read", [])
                self.reload()
        elif key not in ("F7", "F8", "F9"):
            super().handle(key)
