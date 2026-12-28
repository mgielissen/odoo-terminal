"""Connection to Odoo with an API key, through the external API (``/jsonrpc``) instead of a browser session.

Useful for accounts that log in with Google or Microsoft and so have no password. The external API only reaches public
methods of models. What the web client gets from its own addresses is made here from those, or refused with a reason.
"""

from __future__ import annotations

import base64
import binascii
import urllib.parse
from typing import Any

from .i18n import tr
from .rpc import AuthFailed, DatabaseRequired, OdooError, ServerError, Session

MESSAGE_FIELDS = ["body", "date", "author_id", "email_from", "message_type", "subtype_id", "model", "res_id", "record_name",
                  "attachment_ids", "parent_id"]


class NotWithKey(OdooError):
    """Odoo only offers this to a browser session."""

    def __init__(self) -> None:
        super().__init__(tr("Dit kan niet met een API-sleutel. Meld aan met een wachtwoord om dit te doen."))


def find_key(place: str = "") -> str:
    """The API key from the keyring of this computer, given ``service/account``."""
    if not place:
        return ""
    service, _, account = place.rpartition("/")
    if not service or not account:
        raise OdooError(tr("De plaats van de sleutel is 'dienst/account', niet '{place}'.", place=place))
    try:
        import keyring
    except ImportError:
        raise OdooError(tr("Voor een sleutel uit de sleutelbos is het pakket 'keyring' nodig: pipx inject odooterm keyring")) from None
    try:
        key = keyring.get_password(service, account)
    except Exception as exc:  # every system has errors of its own
        raise OdooError(tr("De sleutelbos kan niet worden gelezen: {exc}", exc=exc)) from exc
    if not key:
        raise OdooError(tr("Geen sleutel gevonden in de sleutelbos voor '{place}'.", place=place))
    return key


class ApiSession(Session):
    """A user on one Odoo database, known by an API key."""

    def __init__(self, url: str, db: str = "", timeout: float = 120.0) -> None:
        super().__init__(url, db, timeout)
        self._key = ""

    # Logging in

    def login(self, user: str, password: str) -> dict:
        self.check()
        if not self.db:
            names = self.databases()
            if len(names) != 1:
                raise DatabaseRequired(tr("Vul de naam van de database in; met een API-sleutel kiest de server die niet."))
            self.db = names[0]
        uid = self._service("common", "authenticate", [self.db, user, password, {}])
        if not uid:
            raise AuthFailed(tr("Aanmelden mislukt: controleer gebruiker en API-sleutel."))
        self.uid, self._key = uid, password
        try:
            return self._start(self._info())
        except OdooError:
            self.uid, self._key = None, ""
            raise

    def logout(self) -> None:
        self.uid, self._key = None, ""  # there is no session on the server

    def _lost(self) -> bool:
        return False

    def _service(self, service: str, method: str, args: list) -> Any:
        return super().jsonrpc("/jsonrpc", {"service": service, "method": method, "args": args})

    def _execute(self, model: str, method: str, args: list, kwargs: dict | None = None) -> Any:
        return self._service("object", "execute_kw", [self.db, self.uid, self._key, model, method, args, kwargs or {}])

    def _info(self) -> dict:
        """What ``session_info`` tells the browser, as far as this program uses it."""
        context = self._execute("res.users", "context_get", [])
        user = self._execute("res.users", "read", [[self.uid], ["name", "login", "partner_id", "company_id", "company_ids"]])[0]
        groups = {name: self._execute("res.users", "has_group", [[self.uid], f"base.group_{name}"]) for name in ("user", "system", "erp_manager")}
        info = {"uid": self.uid, "db": self.db, "user_context": context, "name": user["name"], "username": user["login"],
                "partner_id": user["partner_id"][0], "is_internal_user": groups["user"], "is_system": groups["system"],
                "is_admin": groups["erp_manager"]}
        version = self._service("common", "version", [])
        info.update(server_version=version.get("server_version"), server_version_info=version.get("server_version_info"))
        if not groups["user"]:
            return info
        companies = self._execute("res.company", "search_read", [[["id", "in", user["company_ids"]]], ["name", "sequence", "child_ids"]])
        info["user_companies"] = {"current_company": user["company_id"][0], "allowed_companies": {c["id"]: c for c in companies}}
        currencies = self._execute("res.currency", "search_read", [[], ["symbol", "position", "decimal_places"]])
        info["currencies"] = {c["id"]: {"symbol": c["symbol"], "position": c["position"], "digits": [69, c["decimal_places"]]}
                              for c in currencies}
        return info

    # The addresses of the web client

    def jsonrpc(self, path: str, params: dict) -> Any:
        if path.startswith("/web/dataset/call_kw/"):
            return self._execute(params["model"], params["method"], params["args"], params["kwargs"])
        if path.startswith("/web/dataset/call_button/"):
            result = self._execute(params["model"], params["method"], params["args"], params["kwargs"])
            return result if isinstance(result, dict) and result.get("type") != "" else False
        if path == "/web/dataset/resequence":
            for number, record_id in enumerate(params["ids"], params["offset"]):
                self._execute(params["model"], "write", [[record_id], {params["field"]: number}], {"context": params["context"]})
            return True
        if path == "/web/action/load":
            return self._load_action(params["action_id"], params.get("context") or self.context)
        if path == "/web/action/run":
            result = self._execute("ir.actions.server", "run", [[params["action_id"]]], {"context": params["context"]})
            return result if isinstance(result, dict) and result else False
        if path == "/web/session/get_session_info":
            return self._info()
        if path == "/web/database/list":
            return super().jsonrpc(path, params)
        if path == "/mail/message/post":
            data = {**params["post_data"], "body_is_html": True}  # without this Odoo shows the tags
            self._execute(params["thread_model"], "message_post", [[params["thread_id"]]], {**data, "context": params["context"]})
            return True
        if path in ("/mail/data", "/mail/action", "/mail/store", "/mail/thread/messages", "/mail/inbox/messages"):
            return self._mail(path, params)
        raise NotWithKey

    def _load_action(self, action: int | str, context: dict) -> dict | bool:
        try:
            if isinstance(action, str) and not action.isdigit():
                if "." in action:
                    module, _, name = action.partition(".")
                    found = self._execute("ir.model.data", "search_read", [
                        [["module", "=", module], ["name", "=", name], ["model", "=like", "ir.actions.%"]], ["res_id"]], {"limit": 1})
                    action = found[0]["res_id"] if found else 0
                else:
                    action = next(iter(self._execute("ir.actions.actions", "search", [[["path", "=", action]]], {"limit": 1})), 0)
            kind = self._execute("ir.actions.actions", "search_read", [[["id", "=", int(action)]], ["type"]])
            if not kind:
                return False
            rows = self._execute(kind[0]["type"], "read", [[int(action)]], {"context": {**context, "bin_size": True}})
        except ServerError as exc:
            if not exc.name.endswith("AccessError"):
                raise
            raise ServerError(tr("Met een API-sleutel mag alleen een beheerder menu's openen. Zoeken met ^G werkt wel."), exc.name) from exc
        return rows[0] if rows else False

    # Messages

    def _mail(self, path: str, params: dict) -> dict:
        """Messages in the shape of the message store."""
        name, target = path, params
        if path == "/mail/data":
            return {}  # the number of activities; Odoo has no public method for it
        if path in ("/mail/action", "/mail/store"):
            name, target = params["fetch_params"][0][:2]
        if name == "systray_get_activities":
            return {}
        options = target.get("fetch_params") or target
        if name == "/mail/thread/messages":
            domain = [["model", "=", target["thread_model"]], ["res_id", "=", target["thread_id"]], ["message_type", "!=", "user_notification"]]
        elif name == "/mail/inbox/messages":
            domain = [["needaction", "=", True]]
        else:
            raise NotWithKey
        if options.get("before"):
            domain.append(["id", "<", options["before"]])
        extra = {"context": self.context}
        rows = self._execute("mail.message", "search_read", [domain, MESSAGE_FIELDS],
                             {"limit": options.get("limit") or 30, "order": "id desc", **extra})
        ids = [row["id"] for row in rows]
        store: dict = {"res.partner": [], "mail.message.subtype": [], "ir.attachment": []}
        for row in rows:
            for field, model, label in (("author_id", "res.partner", "name"), ("subtype_id", "mail.message.subtype", "description")):
                if row[field]:
                    store[model].append({"id": row[field][0], label: row[field][1]})
                    row[field] = row[field][0]
            row["parent_id"] = row["parent_id"] and row["parent_id"][0]
        # the name of a subtype is not always meant to be shown, the description is
        if kinds := sorted({row["subtype_id"] for row in rows if row["subtype_id"]}):
            store["mail.message.subtype"] = self._execute("mail.message.subtype", "read", [kinds, ["description"]], extra)
        if files := sorted({number for row in rows for number in row["attachment_ids"]}):
            store["ir.attachment"] = self._execute("ir.attachment", "read", [files, ["name"]], extra)
        store["mail.message"] = rows
        return {"data": store, "messages": ids} if self.major < 20 else {**store, "DataResponse": [{"messages": ids}]}

    # Files

    def set_debug(self, enabled: bool) -> None:
        """Without a session there is nothing to remember; the menus get this along every time."""

    def download(self, path: str, params: dict | None = None) -> tuple[bytes, str]:
        """Files of attachments and binary fields; reports and exports only exist for the browser."""
        parts = urllib.parse.urlsplit(path[len(self.url):] if path.startswith(self.url + "/") else path)
        if parts.scheme or parts.netloc or params:
            raise NotWithKey
        query = dict(urllib.parse.parse_qsl(parts.query))
        folder, _, number = parts.path.rpartition("/")
        if folder == "/web/content" and number.isdigit():
            model, record_id, field, name_field = "ir.attachment", int(number), "raw" if self.major >= 20 else "datas", "name"
        elif parts.path == "/web/content" and {"model", "id", "field"} <= set(query) and query["id"].isdigit():
            model, record_id, field, name_field = query["model"], int(query["id"]), query["field"], query.get("filename_field")
        else:
            raise NotWithKey
        row = self._execute(model, "read", [[record_id], [field, *([name_field] if name_field else [])]], {"context": self.context})[0]
        value = row[field]
        if isinstance(value, dict):  # Odoo 20
            value = value.get("content")
        try:
            return base64.b64decode(value or ""), (row.get(name_field) or "") if name_field else ""
        except (binascii.Error, ValueError, TypeError) as exc:
            raise OdooError(tr("Odoo stuurt dit bestand in een onbekende vorm.")) from exc

    def upload(self, path: str, values: dict, name: str, content: bytes, kind: str) -> None:
        raise NotWithKey

    def export(self, kind: str, options: dict) -> bytes:
        raise NotWithKey

    def report(self, action: dict, ids: list[int]) -> tuple[bytes, str]:
        raise NotWithKey


def make_session(api: bool, url: str, db: str = "") -> Session:
    return (ApiSession if api else Session)(url, db)
