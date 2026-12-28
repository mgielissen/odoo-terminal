"""Connection to Odoo through the same JSON endpoints as the web client.

The client logs in with an ordinary session (cookie). So exactly the same access
rights, contexts and button handling apply as for a user in the browser.
"""

from __future__ import annotations

import html
import http.client
import http.cookiejar
import ipaddress
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

from . import __version__
from .i18n import tr

SUPPORTED = (18, 19, 20)  #: major versions of Odoo this program works with


class OdooError(Exception):
    """Base error; ``str(exc)`` is suitable for showing to the user."""


class ConnectionFailed(OdooError):
    """Server unreachable, or no (valid) Odoo answer."""


class AuthFailed(OdooError):
    """Wrong database, user name or password."""


class DatabaseRequired(AuthFailed):
    """The server cannot choose the database by itself."""


class SessionExpired(OdooError):
    """The session has expired; logging in again is needed."""


class TotpRequired(OdooError):
    """The account uses two-factor authentication; call ``submit_totp``."""


class ServerError(OdooError):
    """Odoo refused the command (UserError, AccessError, ValidationError ...)."""

    def __init__(self, message: str, name: str = "", debug: str = "", context: dict | None = None,
                 arguments: list | None = None) -> None:
        super().__init__(message)
        self.name = name
        self.debug = debug
        self.context = context or {}
        self.arguments = arguments or []

    @property
    def redirect(self) -> tuple[Any, str, dict] | None:
        """(action, button text, context) of a RedirectWarning, otherwise ``None``."""
        if self.name.endswith("RedirectWarning") and len(self.arguments) >= 3:
            extra = self.arguments[3] if len(self.arguments) > 3 else {}
            return self.arguments[1], str(self.arguments[2]), extra or {}
        return None


def _encrypted(url: str) -> bool:
    return urllib.parse.urlsplit(url).scheme == "https"  # this makes it lower case


def _same_host(first: str, second: str) -> bool:
    return urllib.parse.urlsplit(first).hostname == urllib.parse.urlsplit(second).hostname


def _is_local(url: str) -> bool:
    """Does the address stay on this computer?"""
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Never go from https to http, because that would send the session cookie in the clear."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _encrypted(req.full_url) and not _encrypted(newurl):
            if not _same_host(req.full_url, newurl):
                raise ConnectionFailed(tr("{url} stuurt door naar een onbeveiligd adres: {target}", url=req.full_url, target=newurl))
            # Odoo behind a proxy that does not know about https; the right address is the one already in use
            old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
            newurl = urllib.parse.urlunsplit(new._replace(scheme="https", netloc=old.netloc))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url and "://" not in url:
        host, _, port = url.split("/")[0].partition(":")
        # a port of its own, such as 8069, is Odoo without a proxy in front of it and so without https
        plain = host in ("localhost", "127.0.0.1", "[") or (port.isdigit() and not port.endswith("443"))
        url = ("http://" if plain else "https://") + url
    scheme, mark, rest = url.partition("://")
    url = scheme.lower() + mark + rest
    # An address copied from the browser: /odoo/sales/12, /web#action=1, /web/login?redirect=...
    return re.sub(r"((?<!/)/(web|odoo)(/[^?#]*)?)?([?#].*)?$", "", url, count=1).rstrip("/")


def major_version(info: Any) -> int:
    """The number 19 from ``[19, 0, ...]`` or ``["saas~19", 1, ...]``; 0 if it is unknown."""
    try:
        return int(str(info[0]).rpartition("~")[2])
    except (TypeError, IndexError, KeyError, ValueError):
        return 0


def with_own_screens(menus: dict) -> dict:
    """Give an app whose own screen is in none of its submenus a line for it, such as Chat in Odoo 18."""
    def actions(key) -> set:
        menu = menus.get(str(key)) or {}
        return {menu.get("actionID")}.union(*(actions(child) for child in menu.get("children") or []))
    for key in (menus.get("root") or {}).get("children") or []:
        app = menus.get(str(key))
        if app and app.get("actionID") and app.get("children") and \
                not any(app["actionID"] in actions(child) for child in app["children"]):
            own = f"{key}-own"
            menus[own] = {**app, "id": own, "children": []}
            app["children"] = [own, *app["children"]]
    return menus


class Session:
    """A logged-in user on one Odoo database."""

    def __init__(self, url: str, db: str = "", timeout: float = 120.0) -> None:
        self.url = self.typed_url = normalize_url(url)
        self.db = db
        self.timeout = timeout
        self.info: dict = {}
        self.uid: int | None = None
        self.major = 0  #: major version of the server, known after connecting
        self.context: dict = {}
        self.jar = http.cookiejar.CookieJar()
        cookies = urllib.request.HTTPCookieProcessor(self.jar)
        self._opener = urllib.request.build_opener(cookies, _SafeRedirect())
        self._opener_raw = urllib.request.build_opener(cookies, _NoRedirect())
        for opener in (self._opener, self._opener_raw):
            opener.addheaders = [("User-Agent", f"odoo-term/{__version__}")]
        self._checked = False
        self._views: dict[str, dict] = {}
        self._token = ""  #: for form requests, see ``_csrf``
        self.on_call = None  #: called right before every request

    def _open(self, request: urllib.request.Request, *, follow: bool = True):
        if self.on_call:
            self.on_call()
        opener = self._opener if follow else self._opener_raw
        try:
            return opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            if not follow and exc.code in (301, 302, 303, 307, 308):
                return exc
            if exc.code == 404 and self.uid and self._lost():
                raise SessionExpired(tr("De sessie is verlopen. Meld opnieuw aan.")) from exc
            raise ConnectionFailed(f"HTTP {exc.code} {exc.reason} ({request.selector})") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise ConnectionFailed(
                    tr("Het certificaat van {url} wordt niet vertrouwd: {verify_message}. Gebruikt uw "
                       "bedrijf een eigen certificaat, start dan met SSL_CERT_FILE=/pad/naar/ca.pem.",
                       url=self.url, verify_message=exc.reason.verify_message)) from exc
            raise ConnectionFailed(tr("Geen verbinding met {url}: {reason}", url=self.url, reason=exc.reason)) from exc
        except (socket.timeout, TimeoutError) as exc:
            seconds = round(self.timeout)
            raise ConnectionFailed(tr("Geen antwoord van {url} binnen {seconds} s", url=self.url, seconds=seconds)) from exc
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise ConnectionFailed(tr("Geen verbinding met {url}: {exc}", url=self.url, exc=exc)) from exc

    def _lost(self) -> bool:
        """Is the session gone?

        With several databases on one server an expired session no longer belongs to any
        database. Odoo then answers everything with 404 instead of 'expired'.
        """
        request = urllib.request.Request(f"{self.url}/web/session/check", data=b'{"jsonrpc": "2.0", "params": {}}',
                                         headers={"Content-Type": "application/json"})
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return bool(json.loads(response.read()).get("error"))
        except urllib.error.HTTPError as exc:
            return exc.code == 404
        except (OSError, http.client.HTTPException, ValueError):
            return False

    def jsonrpc(self, path: str, params: dict) -> Any:
        body = json.dumps({"jsonrpc": "2.0", "method": "call", "id": uuid.uuid4().hex,
                           "params": params}).encode()
        request = urllib.request.Request(
            self.url + path, data=body, headers={"Content-Type": "application/json"})
        try:
            with self._open(request) as response:
                payload = json.loads(response.read())
        except json.JSONDecodeError as exc:
            raise ConnectionFailed(tr("{url} geeft geen Odoo-antwoord", url=self.url)) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise ConnectionFailed(tr("Verbinding verbroken: {exc}", exc=exc)) from exc
        if not isinstance(payload, dict):
            raise ConnectionFailed(tr("{url} geeft geen Odoo-antwoord", url=self.url))
        if payload.get("error"):
            raise self._error(payload["error"])
        return payload.get("result")

    @staticmethod
    def _error(error: dict) -> OdooError:
        data = error.get("data") or {}
        name = data.get("name") or ""
        message = data.get("message") or error.get("message") or tr("Onbekende serverfout")
        if error.get("code") == 100 or name.endswith("SessionExpiredException"):
            return SessionExpired(tr("De sessie is verlopen. Meld opnieuw aan."))
        if name.endswith("AccessDenied"):
            return AuthFailed(tr("Aanmelden mislukt: controleer gebruiker en wachtwoord."))
        return ServerError(str(message).strip(), name, data.get("debug") or "",
                           data.get("context"), data.get("arguments"))

    def check(self) -> None:
        """Follow a redirect (http to https, with or without www) and check the Odoo version.

        A redirect turns a POST into a GET, so the real address must be known beforehand.
        """
        if self._checked:
            return
        path = "/web/webclient/version_info"
        for _ in range(5):
            request = urllib.request.Request(self.url + path, data=b'{"jsonrpc": "2.0", "params": {}}',
                                             headers={"Content-Type": "application/json"})
            try:
                with self._open(request, follow=False) as response:
                    target = response.headers.get("Location") if response.status >= 300 else None
                    body = b"" if target else response.read()
            except ConnectionFailed as exc:
                if isinstance(exc.__cause__, urllib.error.HTTPError) and exc.__cause__.code in (403, 404):
                    self._checked = True  # hidden; logging in will show whether this is Odoo
                    return
                raise
            except (OSError, http.client.HTTPException) as exc:
                raise ConnectionFailed(tr("Verbinding verbroken: {exc}", exc=exc)) from exc
            if not target:
                break
            target = urllib.parse.urljoin(self.url + path, target).split("?")[0]
            if not target.endswith(path) or (_encrypted(self.url) and not _encrypted(target)):
                raise ConnectionFailed(tr("{url} stuurt door naar {target}. Vul het adres van Odoo zelf in.", url=self.url, target=target))
            self.url = target[: -len(path)]
        else:
            raise ConnectionFailed(tr("{url} blijft doorsturen.", url=self.url))
        try:
            version = json.loads(body)["result"]
            series, major = version["server_serie"], major_version(version["server_version_info"])
        except (ValueError, KeyError, TypeError, IndexError):
            raise ConnectionFailed(tr("{url} geeft geen Odoo-antwoord", url=self.url)) from None
        self._require(major, series)
        self._checked = True

    def risks(self) -> list[str]:
        """What the user should know before a password goes to this address. Call ``check`` first."""
        found = []
        if not _same_host(self.typed_url, self.url):
            found.append(tr("{typed} stuurt door naar een andere server: {url}", typed=self.typed_url, url=self.url))
        if not _encrypted(self.url) and not _is_local(self.url):
            found.append(tr("De verbinding met {url} is niet versleuteld. Anderen op het netwerk kunnen uw wachtwoord "
                            "en gegevens lezen.", url=self.url))
        return found

    def _require(self, major: int, series: str) -> None:
        if major not in SUPPORTED:
            raise ConnectionFailed(tr("{url} draait Odoo {series}. Dit programma werkt alleen met Odoo "
                                      "{required}.", url=self.url, series=series,
                                      required=", ".join(map(str, SUPPORTED))))
        self.major = major

    def databases(self) -> list[str]:
        """Available databases; empty if the server hides the list."""
        self.check()
        try:
            return list(self.jsonrpc("/web/database/list", {}) or [])
        except OdooError:
            return []

    def login(self, user: str, password: str) -> dict:
        """Log in. Without a database name the server chooses the database, as in the browser."""
        self.check()
        if not self.db:
            return self._login_form(user, password)
        try:
            info = self.jsonrpc("/web/session/authenticate",
                                {"db": self.db, "login": user, "password": password})
        except ServerError as exc:
            if "database" in str(exc).lower():
                raise AuthFailed(tr("Database '{db}' niet gevonden.", db=self.db)) from exc
            raise
        if not info or not info.get("uid"):
            raise TotpRequired(tr("Voer de code van tweestapsverificatie in."))
        return self._start(info)

    def _login_form(self, user: str, password: str) -> dict:
        page_url = f"{self.url}/web/login"
        with self._open(urllib.request.Request(page_url)) as response:
            page, landed = response.read().decode("utf-8", "replace"), response.url
        match = re.search(r'name="csrf_token"\s+value="([^"]+)"', page)
        if "/web/database/" in landed or not match:
            raise DatabaseRequired(tr("Deze server heeft meer databases. Vul de naam van de database in."))
        form = urllib.parse.urlencode({"csrf_token": match.group(1), "login": user, "password": password,
                                       "type": "password"}).encode()
        with self._open(urllib.request.Request(page_url, data=form), follow=False) as response:
            target = response.headers.get("Location") or ""
            page = response.read().decode("utf-8", "replace")
        if "/web/login/totp" in target:
            raise TotpRequired(tr("Voer de code van tweestapsverificatie in."))
        if not target:
            alert = re.search(r'<p class="alert alert-danger"[^>]*>(.*?)</p>', page, re.S)
            reason = html.unescape(re.sub(r"<[^>]+>", "", alert.group(1))).strip() if alert else ""
            raise AuthFailed(tr("Aanmelden mislukt: {reason}", reason=reason) if reason else
                             tr("Aanmelden mislukt: controleer gebruiker en wachtwoord."))
        return self._start(self.jsonrpc("/web/session/get_session_info", {}))

    def submit_totp(self, code: str) -> dict:
        """Complete a login with two-factor authentication."""
        page_url = f"{self.url}/web/login/totp"
        with self._open(urllib.request.Request(page_url)) as response:
            page = response.read().decode("utf-8", "replace")
        match = re.search(r'name="csrf_token"\s+value="([^"]+)"', page)
        if not match:
            raise AuthFailed(tr("Tweestapsverificatie kon niet worden gestart."))
        form = urllib.parse.urlencode({"csrf_token": match.group(1),
                                       "totp_token": re.sub(r"\s", "", code)}).encode()
        with self._open(urllib.request.Request(page_url, data=form), follow=False) as response:
            response.read()
        try:
            info = self.jsonrpc("/web/session/get_session_info", {})
        except SessionExpired:
            raise AuthFailed(tr("De verificatiecode is onjuist of verlopen.")) from None
        return self._start(info)

    def _start(self, info: dict) -> dict:
        if info.get("is_internal_user") is False:
            raise AuthFailed(tr("Dit is een portaalaccount; dat heeft geen toegang tot de backend."))
        if not self.major:  # the version was hidden before logging in
            self._require(major_version(info.get("server_version_info")), info.get("server_version") or "?")
        self.info = info
        self._token = ""
        self.uid = info["uid"]
        self.db = info.get("db") or self.db
        self.context = dict(info.get("user_context") or {})
        companies = info.get("user_companies") or {}
        if companies.get("current_company"):
            self.context["allowed_company_ids"] = [companies["current_company"]]
        self._views.clear()
        return info

    def refresh(self) -> None:
        """Fetch the user's details again; the chosen companies are kept."""
        companies = self.company_ids
        self._start(self.jsonrpc("/web/session/get_session_info", {}))
        if companies:
            self.set_companies(companies)

    def logout(self) -> None:
        if self.uid:
            self.uid = None
            try:
                self.jsonrpc("/web/session/destroy", {})
            except OdooError:
                pass

    @property
    def companies(self) -> dict[int, dict]:
        allowed = (self.info.get("user_companies") or {}).get("allowed_companies") or {}
        return {int(key): value for key, value in allowed.items()}

    @property
    def company_ids(self) -> list[int]:
        return list(self.context.get("allowed_company_ids") or [])

    def set_companies(self, ids: list[int]) -> None:
        self.context["allowed_company_ids"] = list(ids)
        self._views.clear()

    @property
    def company_name(self) -> str:
        ids = self.company_ids
        return self.companies.get(ids[0], {}).get("name", "") if ids else ""

    def call(self, model: str, method: str, *args, context: dict | None = None, **kwargs) -> Any:
        kwargs["context"] = {**self.context, **(context or {})}
        return self.jsonrpc(f"/web/dataset/call_kw/{model}/{method}",
                            {"model": model, "method": method, "args": list(args), "kwargs": kwargs})

    def group(self, model: str, domain: list, by: list[str], aggregates: list[str],
              context: dict | None = None) -> list[dict]:
        """Grouped totals in the shape of ``formatted_read_group``, which Odoo 18 does not have yet."""
        if self.major >= 19:
            return self.call(model, "formatted_read_group", domain, by, aggregates, context=context)
        names = {f"a{number}": spec for number, spec in enumerate(aggregates) if spec != "__count"}
        fields = [f"{name}:{spec.split(':')[1]}({spec.split(':')[0]})" for name, spec in names.items()]
        # Odoo 18 only adds the empty groups in its lazy mode, which has another name for the count
        lazy = len(by) == 1 and bool((context or {}).get("read_group_expand"))
        count = f"{by[0].split(':')[0]}_count" if lazy else "__count"
        rows = self.call(model, "read_group", domain, fields, by, lazy=lazy, context=context)
        result = []
        for row in rows:
            ranges = row.get("__range") or {}
            group = {key: [ranges[key]["from"], row[key]] if ranges.get(key) else row[key] for key in by}
            group.update({spec: row.get(name) for name, spec in names.items()})
            result.append({**group, "__count": row.get(count, 0), "__extra_domain": row.get("__domain") or [],
                           **({"__fold": row["__fold"]} if "__fold" in row else {})})
        return result

    def resequence(self, model: str, ids: list[int], field: str, offset: int, context: dict | None = None) -> None:
        """Number the records from ``offset`` on, in this order."""
        if self.major >= 19:
            self.call(model, "web_resequence", ids, {field: {}}, field_name=field, offset=offset, context=context)
        else:
            self.jsonrpc("/web/dataset/resequence", {"model": model, "ids": ids, "field": field, "offset": offset,
                                                     "context": {**self.context, **(context or {})}})

    def button(self, model: str, method: str, args: list, context: dict | None = None) -> Any:
        return self.jsonrpc(f"/web/dataset/call_button/{model}/{method}",
                            {"model": model, "method": method, "args": args,
                             "kwargs": {"context": {**self.context, **(context or {})}}})

    def load_action(self, action_id: int | str, context: dict | None = None) -> dict:
        action = self.jsonrpc("/web/action/load", {
            "action_id": action_id, "context": {**self.context, **(context or {})}})
        if not action:
            raise ServerError(tr("Actie {action_id} bestaat niet of is niet toegankelijk.", action_id=action_id))
        return action

    def run_action(self, action_id: int, context: dict | None = None) -> Any:
        return self.jsonrpc("/web/action/run", {
            "action_id": action_id, "context": {**self.context, **(context or {})}})

    def get_views(self, model: str, views: list, context: dict | None = None,
                  action_id: int | None = None) -> dict:
        """Views plus field details; remembered per session, like the web client does."""
        context = {key: value for key, value in (context or {}).items()
                   if key.endswith("_view_ref") or key in ("lang", "default_move_type", "default_type")}
        key = json.dumps([model, views, context, action_id], sort_keys=True, default=str)
        if key not in self._views:
            options = {"toolbar": True, "load_filters": True}
            if action_id:
                options["action_id"] = action_id
            self._views[key] = self.call(model, "get_views", views, options, context=context)
        return self._views[key]

    def forget_views(self) -> None:
        self._views.clear()

    def menus(self, debug: bool = False) -> dict:
        return with_own_screens(self.call("ir.ui.menu", "load_web_menus", [], bool(debug)))

    def set_debug(self, enabled: bool) -> None:
        """Developer mode on or off (technical fields and menus)."""
        self.download(f"/odoo?debug={'1' if enabled else '0'}")

    def download(self, path: str, params: dict | None = None) -> tuple[bytes, str]:
        """Download a file. Returns (content, file name)."""
        url = path if "://" in path else self.url + path
        if not url.startswith(self.url + "/"):
            raise OdooError(tr("Downloaden van een andere server is niet toegestaan."))
        data = urllib.parse.urlencode(params).encode() if params else None
        with self._open(urllib.request.Request(url, data=data)) as response:
            content = response.read()
            name = response.headers.get_filename() or ""
            if response.url.startswith(f"{self.url}/web/login"):
                raise SessionExpired(tr("De sessie is verlopen. Meld opnieuw aan."))
        return content, name

    def _csrf(self) -> str:
        """The token Odoo requires for form requests; it is in the start page."""
        if not self._token:
            with self._open(urllib.request.Request(f"{self.url}/odoo")) as response:
                match = re.search(r'csrf_token:\s*"([^"]+)"', response.read().decode("utf-8", "replace"))
            self._token = match.group(1) if match else ""
        return self._token

    def upload(self, path: str, values: dict, name: str, content: bytes, kind: str) -> None:
        """Send a file the way a form in the browser does."""
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
                 for key, value in {"csrf_token": self._csrf(), **values}.items()]
        safe = re.sub(r'[\r\n"\\]', "_", name)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="ufile"; filename="{safe}"\r\nContent-Type: {kind}\r\n\r\n')
        body = "".join(parts).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(self.url + path, data=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}"})
        with self._open(request) as response:
            response.read()

    def export(self, kind: str, options: dict) -> bytes:
        """Let Odoo write records to a file of this ``kind`` (xlsx or csv)."""
        context = {**self.context, **options.get("context", {})}
        try:
            return self.download(f"/web/export/{kind}", {"data": json.dumps({**options, "context": context}),
                                                         "csrf_token": self._csrf()})[0]
        except ConnectionFailed as exc:  # the reason is in the page with the error
            page = exc.__cause__.read().decode("utf-8", "replace") if isinstance(exc.__cause__, urllib.error.HTTPError) else ""
            found = re.search(r"\{.*\}", html.unescape(page), re.S)
            try:
                raise self._error(json.loads(found.group())) from exc
            except (AttributeError, ValueError):
                raise exc from None

    def report(self, action: dict, ids: list[int]) -> tuple[bytes, str]:
        """Let Odoo create a report. Returns (content, file name)."""
        kind = "text" if action.get("report_type") == "qweb-text" else "pdf"
        name = action["report_name"]
        context = {**self.context, **(action.get("context") or {})}
        url = f"/report/{kind}/{name}"
        data = action.get("data")
        if data:
            options = urllib.parse.quote(json.dumps(data))
            url += f"?options={options}&context={urllib.parse.quote(json.dumps(context))}"
        else:
            url += "/" + ",".join(str(i) for i in ids)
        content, filename = self.download("/report/download", {
            "data": json.dumps([url, f"qweb-{kind}"]), "context": json.dumps(context),
            "token": "odooterm", "csrf_token": self._csrf()})
        if kind == "pdf" and not content.startswith(b"%PDF"):
            raise ServerError(_report_error(content))
        return content, filename or f"{name}.{'txt' if kind == 'text' else 'pdf'}"


def _report_error(content: bytes) -> str:
    text = content.decode("utf-8", "replace")
    match = re.search(r'"message":\s*"((?:[^"\\]|\\.)*)"', text.replace("&#34;", '"').replace("&quot;", '"'))
    if match and match.group(1):
        return tr("Rapport mislukt: {reason}", reason=match.group(1))
    return tr("Odoo kon het rapport niet maken.")
