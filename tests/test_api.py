"""Logging in with an API key, against an imitation of the external API."""

import base64
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from odooterm.api import ApiSession, NotWithKey, find_key
from odooterm.config import Config
from odooterm.rpc import AuthFailed, DatabaseRequired, OdooError, ServerError

KEY = "test-key"


@pytest.fixture
def odoo():
    """The address, the answers per model and method, and the calls. An answer can be a function of (args, kwargs)."""
    calls, state = [], {"major": 19, "databases": ["demo"]}
    answers = {
        ("res.users", "context_get"): {"lang": "en_US", "tz": "UTC"},
        ("res.users", "read"): [{"id": 7, "name": "Jan", "login": "jan", "partner_id": [70, "Jan"], "company_id": [1, "A"], "company_ids": [1, 2]}],
        ("res.users", "has_group"): lambda args, kwargs: args[1] == "base.group_user",
        ("res.company", "search_read"): [{"id": 1, "name": "A", "sequence": 1, "child_ids": []}, {"id": 2, "name": "B", "sequence": 2, "child_ids": []}],
        ("res.currency", "search_read"): [{"id": 1, "symbol": "€", "position": "after", "decimal_places": 2}],
    }

    def answer(path, params):
        version = {"server_version": f"{state['major']}.0", "server_serie": f"{state['major']}.0", "server_version_info": [state["major"], 0]}
        if path == "/web/webclient/version_info":
            return version
        if path == "/web/database/list":
            return state["databases"]
        assert path == "/jsonrpc", path
        if params["service"] == "common":
            if params["method"] == "version":
                return version
            db, user, key, _ = params["args"]
            return 7 if (db, user, key) == ("demo", "jan", KEY) else False
        db, uid, key, model, method, args, kwargs = params["args"]
        assert (db, uid, key) == ("demo", 7, KEY)
        calls.append((model, method, args, kwargs))
        found = answers[model, method]
        return found(args, kwargs) if callable(found) else found

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                body = {"result": answer(self.path, request["params"])}
            except PermissionError as exc:
                body = {"error": {"code": 200, "message": "x", "data": {"name": "odoo.exceptions.AccessError", "message": str(exc)}}}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield types.SimpleNamespace(url=f"http://127.0.0.1:{httpd.server_port}", answers=answers, calls=calls, state=state)
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def session(odoo):
    found = ApiSession(odoo.url)
    found.login("jan", KEY)
    odoo.calls.clear()
    return found


def test_login(session):
    assert (session.uid, session.db, session.major) == (7, "demo", 19)
    assert session.company_name == "A" and session.context["allowed_company_ids"] == [1]
    assert session.info["partner_id"] == 70 and not session.info["is_system"]
    assert session.info["currencies"][1]["digits"] == [69, 2]
    session.logout()
    assert session.uid is None and session._key == ""


def test_login_refused(odoo):
    with pytest.raises(AuthFailed, match="API-sleutel"):
        ApiSession(odoo.url, "demo").login("jan", "wrong")
    odoo.state["databases"] = ["a", "b"]
    with pytest.raises(DatabaseRequired):
        ApiSession(odoo.url).login("jan", KEY)


def test_portal_account_is_refused(odoo):
    odoo.answers["res.users", "has_group"] = False
    session = ApiSession(odoo.url, "demo")
    with pytest.raises(AuthFailed):
        session.login("jan", KEY)
    assert session.uid is None and session._key == ""


def test_calls_and_buttons(odoo, session):
    odoo.answers["res.partner", "web_search_read"] = {"length": 0, "records": []}
    assert session.call("res.partner", "web_search_read", [], context={"a": 1}) == {"length": 0, "records": []}
    _, _, args, kwargs = odoo.calls[-1]
    assert args == [[]] and kwargs["context"] == {**session.context, "a": 1}
    odoo.answers["sale.order", "action_confirm"] = True
    assert session.button("sale.order", "action_confirm", [[3]]) is False
    odoo.answers["sale.order", "action_confirm"] = {"type": "ir.actions.act_window_close"}
    assert session.button("sale.order", "action_confirm", [[3]])["type"] == "ir.actions.act_window_close"


def test_resequence_on_odoo_18(odoo, session):
    session.major = 18
    odoo.answers["crm.stage", "write"] = True
    session.resequence("crm.stage", [5, 3], "sequence", 10)
    assert [call[2] for call in odoo.calls] == [[[5], {"sequence": 10}], [[3], {"sequence": 11}]]


@pytest.mark.parametrize("name", [4, "sale.action_orders", "orders"])
def test_open_an_action(odoo, session, name):
    odoo.answers["ir.model.data", "search_read"] = [{"id": 1, "res_id": 4}]
    odoo.answers["ir.actions.actions", "search"] = [4]
    odoo.answers["ir.actions.actions", "search_read"] = [{"id": 4, "type": "ir.actions.act_window"}]
    odoo.answers["ir.actions.act_window", "read"] = lambda args, kwargs: [{"id": args[0][0], "res_model": "sale.order"}]
    assert session.load_action(name) == {"id": 4, "res_model": "sale.order"}


def test_only_administrators_open_menus(odoo, session):
    def refuse(args, kwargs):
        raise PermissionError("no")
    odoo.answers["ir.actions.actions", "search_read"] = refuse
    with pytest.raises(ServerError, match="beheerder"):
        session.load_action(4)


@pytest.mark.parametrize("major", [18, 19, 20])
def test_messages(odoo, session, major):
    from odooterm.ui.chatter import fetch_messages, read_messages
    from odooterm.values import Locale
    session.major = major
    odoo.answers["mail.message", "search_read"] = [
        {"id": 9, "body": "<p>Hallo</p>", "date": "2026-01-01 10:00:00", "author_id": [70, "Jan"], "email_from": "x", "message_type": "comment",
         "subtype_id": [1, "Discussions"], "model": "res.partner", "res_id": 5, "record_name": "P", "attachment_ids": [8], "parent_id": False}]
    odoo.answers["mail.message.subtype", "read"] = [{"id": 1, "description": False}]
    odoo.answers["ir.attachment", "read"] = [{"id": 8, "name": "a.pdf"}]
    store, ids = fetch_messages(session, "/mail/thread/messages", {"thread_model": "res.partner", "thread_id": 5}, 12)
    message, = read_messages(store, ids, Locale())
    assert message["author"] == "Jan" and message["files"] == [(8, "a.pdf")] and message["text"].startswith("Hallo")
    asked = next(args[0] for model, _, args, _ in odoo.calls if model == "mail.message")
    assert ["res_id", "=", 5] in asked and ["id", "<", 12] in asked


def test_post_a_message(odoo, session):
    odoo.answers["res.partner", "message_post"] = 1
    session.jsonrpc("/mail/message/post", {"thread_model": "res.partner", "thread_id": 5, "context": {},
                                           "post_data": {"body": "<p>x</p>", "message_type": "comment"}})
    _, _, args, kwargs = odoo.calls[-1]
    assert args == [[5]] and kwargs["body_is_html"] is True


@pytest.mark.parametrize("major", [18, 20])
def test_download(odoo, session, major):
    session.major = major
    text = base64.b64encode(b"%PDF").decode()
    content = {"content": text, "size": 4} if major == 20 else text
    odoo.answers["ir.attachment", "read"] = lambda args, kwargs: [{"id": 8, args[1][0]: content, "name": "a.pdf"}]
    assert session.download("/web/content/8?download=true") == (b"%PDF", "a.pdf")
    assert session.download(f"{session.url}/web/content/8") == (b"%PDF", "a.pdf")
    odoo.answers["res.partner", "read"] = [{"id": 5, "doc": content}]
    assert session.download("/web/content?model=res.partner&id=5&field=doc&download=true") == (b"%PDF", "")
    for path in ("https://other.example.com/web/content/8", "/report/pdf/x", "/web/content/x"):
        with pytest.raises(NotWithKey):
            session.download(path)


def test_what_needs_a_browser_session_is_explained(session):
    for work in (lambda: session.report({}, [1]), lambda: session.export("csv", {}), lambda: session.upload("/x", {}, "a", b"", ""),
                 lambda: session.jsonrpc("/web/export/get_fields", {})):
        with pytest.raises(NotWithKey, match="wachtwoord"):
            work()


def test_key_from_the_keyring(monkeypatch):
    assert find_key() == ""
    stored = {("my/service", "erp"): "b"}
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=lambda *place: stored.get(place)))
    assert find_key("my/service/erp") == "b"
    for place in ("other/erp", "erp"):
        with pytest.raises(OdooError):
            find_key(place)
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(OdooError, match="pipx inject"):
        find_key("my/service/erp")


def test_profile_keeps_the_place_and_never_the_key(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[profile work]\nurl = https://erp.example.com\ndatabase = demo\nuser = jan\nmethod = api\nkey = odoo/work\n")
    config = Config.load(path)
    assert config.profiles["work"].api and config.profiles["work"].key == "odoo/work"
    config.remember("https://erp.example.com", "demo", "jan", True)
    assert len(config.profiles) == 1 and Config.load(path).profiles["work"].key == "odoo/work"
    config.remember("https://erp.example.com", "demo", "piet")
    assert len(config.profiles) == 2 and not config.profiles["demo"].api


def test_login_screen_with_a_key(odoo, tmp_path, monkeypatch):
    from odooterm.ui.app import App
    from odooterm.ui.login import LoginScreen
    app, started = App(Config(tmp_path / "config.ini")), []
    monkeypatch.setattr(app, "start_session", started.append)
    screen = LoginScreen(app, {"url": odoo.url, "user": "jan"})
    screen.handle("F9")
    for key in KEY:
        screen.handle(key)
    screen.handle("ENTER")
    assert isinstance(started[0], ApiSession) and started[0].uid == 7
    assert KEY not in (tmp_path / "config.ini").read_text() and app.config.profiles["demo"].api


def test_saved_key_only_goes_to_its_own_server(odoo, tmp_path, monkeypatch):
    from odooterm.ui.app import App
    from odooterm.ui.login import LoginScreen
    path = tmp_path / "config.ini"
    path.write_text(f"[profile work]\nurl = {odoo.url}\ndatabase = demo\nuser = jan\nmethod = api\nkey = svc/erp\n")
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=lambda *place: KEY))
    app, started = App(Config.load(path)), []
    monkeypatch.setattr(app, "start_session", started.append)
    screen = LoginScreen(app)
    screen._set("url", "https://other.example.com")
    screen.handle("ENTER")
    assert not started and not odoo.calls and screen.key_place == ""
    screen = LoginScreen(app)
    screen.handle("ENTER")
    assert started[0].uid == 7


def test_command_line_uses_the_key(odoo, tmp_path, monkeypatch):
    from odooterm import __main__ as program
    from odooterm.ui.app import App
    started = []
    monkeypatch.setattr(App, "run", lambda self: started.append((type(self.session), self.session.uid)))
    monkeypatch.setattr(program.sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(program.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=lambda *place: KEY if place == ("svc", "erp") else None))
    path = tmp_path / "c.ini"
    arguments = ["--config", str(path), "--url", odoo.url, "--db", "demo", "--user", "jan"]
    assert program.main([*arguments, "--key", "svc/erp"]) == 0
    monkeypatch.setenv("ODOO_API_KEY", KEY)
    assert program.main(arguments) == 0
    path.write_text(f"[profile work]\nurl = {odoo.url}\ndatabase = demo\nuser = jan\nmethod = api\nkey = svc/erp\n")
    assert program.main(["--config", str(path), "work"]) == 0
    assert started == [(ApiSession, 7)] * 3
    assert program.main([*arguments, "--key", "svc/none"]) == 1


def test_secrets_leave_the_environment(tmp_path, monkeypatch):
    """Also when something is missing and the login screen has to ask for it."""
    import os
    from odooterm import __main__ as program
    from odooterm.ui.app import App
    seen = []
    monkeypatch.setattr(App, "run", lambda self: seen.append({"ODOO_API_KEY", "ODOO_PASSWORD"} & set(os.environ)))
    monkeypatch.setattr(program.sys, "stdin", types.SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(program.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setenv("ODOO_API_KEY", KEY)
    monkeypatch.setenv("ODOO_PASSWORD", "x")
    assert program.main(["--config", str(tmp_path / "c.ini")]) == 0 and seen == [set()]


def test_the_application_starts_with_a_key(odoo, session, tmp_path):
    from harness import Driver
    odoo.answers["res.lang", "search_read"] = []
    odoo.answers["ir.ui.menu", "load_web_menus"] = {"root": {"id": "root", "name": "root", "children": [1]}, "1": {
        "id": 1, "name": "Contacts", "children": [], "actionID": 4, "actionModel": "ir.actions.act_window", "appID": 1, "xmlid": "contacts.menu"}}
    odoo.answers["discuss.channel.member", "search_read"] = []
    odoo.answers["mail.message", "search_count"] = 3
    driver = Driver(session, tmp_path)
    driver.app.check_work()
    assert "Contacts" in driver.send("^L") and driver.app.work["messages"] == 3
