"""Connecting to an existing server: address, redirects, version and login without a database name."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import URL
from odooterm.rpc import AuthFailed, ConnectionFailed, DatabaseRequired, Session, normalize_url, major_version


@pytest.mark.parametrize("typed, expected", [
    ("erp.example.com", "https://erp.example.com"),
    ("https://erp.example.com/", "https://erp.example.com"),
    ("https://erp.example.com/odoo/sales/12?debug=1", "https://erp.example.com"),
    ("https://erp.example.com/web/login?redirect=%2Fodoo%3F", "https://erp.example.com"),
    ("https://erp.example.com/web#action=1&menu_id=2", "https://erp.example.com"),
    ("https://voorbeeld.nl/webshop", "https://voorbeeld.nl/webshop"),
    ("https://web.voorbeeld.nl", "https://web.voorbeeld.nl"),
    ("https://odoo", "https://odoo"),
    ("https://odoo/odoo", "https://odoo"),
    ("localhost:8069", "http://localhost:8069"),
    ("192.168.1.10:8069", "http://192.168.1.10:8069"),
    ("http://erp.lan:8069/web", "http://erp.lan:8069"),
    ("erp.example.com:8443", "https://erp.example.com:8443"),
])
def test_address_from_the_browser(typed, expected):
    assert normalize_url(typed) == expected


@pytest.fixture
def server():
    """Fake server; ``routes`` gives (status, headers, content) per path."""
    routes = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            status, headers, body = routes.get(self.path, (404, {}, ""))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body.encode())))
            self.end_headers()
            self.wfile.write(body.encode())

        do_POST = do_GET

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", routes
    httpd.shutdown()
    httpd.server_close()


VERSION = "/web/webclient/version_info"


def version(series, major):
    return 200, {}, json.dumps({"result": {"server_serie": series, "server_version_info": [major, 0]}})


def test_redirect_is_followed_before_login(server):
    url, routes = server
    routes[VERSION] = (301, {"Location": f"{url}/erp{VERSION}"}, "")
    routes[f"/erp{VERSION}"] = version("19.0", 19)
    session = Session(url)
    session.check()
    assert session.url == f"{url}/erp"


@pytest.mark.parametrize("answer, message", [
    (version("17.0", 17), "draait Odoo 17.0.*18, 19, 20"),
    (version("21.0", 21), "draait Odoo 21.0"),
    ((200, {}, "<html>"), "geen Odoo-antwoord"),
    ((302, {"Location": "/inloggen"}, ""), "stuurt door naar"),
    ((302, {"Location": VERSION}, ""), "blijft doorsturen"),
])
def test_unusable_server_is_explained(server, answer, message):
    url, routes = server
    routes[VERSION] = answer
    with pytest.raises(ConnectionFailed, match=message):
        Session(url).login("jan", "geheim")


@pytest.mark.parametrize("info, major", [([18, 0], 18), (["saas~19", 1], 19), ([20, 0, 0, "final"], 20), (None, 0)])
def test_major_version(info, major):
    assert major_version(info) == major


def test_groups_look_the_same_on_odoo_18():
    session = Session("http://localhost")
    session.major = 18
    asked = {}

    def read_group(model, method, domain, fields, by, **kwargs):
        asked.update(method=method, fields=fields)
        return [{"date:month": "januari 2026", "a0": 5.0, "__count": 2, "__domain": [["id", ">", 0]],
                 "__range": {"date:month": {"from": "2026-01-01", "to": "2026-02-01"}}},
                {"date:month": False, "a0": 1.0, "__count": 1, "__domain": [], "__range": {"date:month": False}}]
    session.call = read_group
    first, empty = session.group("sale.order", [], ["date:month"], ["amount:sum", "__count"])
    assert asked == {"method": "read_group", "fields": ["a0:sum(amount)"]}
    assert first == {"date:month": ["2026-01-01", "januari 2026"], "amount:sum": 5.0, "__count": 2,
                     "__extra_domain": [["id", ">", 0]]}
    assert empty["date:month"] is False


def test_hidden_version_is_no_obstacle(server):
    url, _ = server
    Session(url).check()


def test_more_databases_ask_for_a_name(server):
    url, routes = server
    routes[VERSION] = version("saas~19.1", "saas~19")
    routes["/web/login"] = (303, {"Location": "/web/database/selector"}, "")
    routes["/web/database/selector"] = (200, {}, "<html>")
    with pytest.raises(DatabaseRequired):
        Session(url).login("jan", "geheim")


def test_login_without_database_name(session):
    found = Session(URL)
    found.login("admin", "admin")
    assert found.db == session.db and found.uid == session.uid
    assert found.call("res.users", "read", [found.uid], ["login"])[0]["login"] == "admin"
    found.logout()


def test_wrong_password_without_database_name(session):
    with pytest.raises(AuthFailed, match="Aanmelden mislukt"):
        Session(URL).login("admin", "fout")


def test_login_screen_without_database_name(session, tmp_path):
    from harness import Driver
    from odooterm.ui.login import LoginScreen
    driver = Driver(session, tmp_path)
    driver.app.push(LoginScreen(driver.app, {"url": f"{URL}/odoo/sales", "user": "admin"}))
    driver.send("=admin", "ENTER")
    assert driver.app.session is not session and driver.app.session.db == session.db
    assert driver.app.config.profiles[session.db].url == URL
    driver.app.session.logout()


def test_other_server_does_not_inherit_the_old_database(tmp_path):
    from odooterm.config import Config
    config = Config(tmp_path / "config.ini")
    config.remember("http://localhost:8069", "demo", "admin")
    assert config.find().db == "demo"
    assert config.find("localhost:8069/odoo").db == "demo"
    assert config.find("https://erp.example.com") is None


def test_config_with_the_old_dutch_names(tmp_path):
    from odooterm.config import Config
    path = tmp_path / "config.ini"
    path.write_text("[scherm]\nthema = groen\nlaatste = work\n\n"
                    "[profiel work]\nurl = https://erp.example.com\ndatabase = production\ngebruiker = jane\n")
    old = Config.load(path)
    assert (old.theme, old.last, old.profiles["work"].user) == ("green", "work", "jane")
    old.save()
    assert "[screen]\ntheme = green\nlast = work" in path.read_text()
    assert "[profile work]" in path.read_text() and "user = jane" in path.read_text()
    assert Config.load(path) == old


@pytest.mark.parametrize("text, minutes", [("15", 15), ("0", 0), ("-3", 0), ("ten", 15)])
def test_config_with_a_lock(tmp_path, text, minutes):
    from odooterm.config import Config
    path = tmp_path / "config.ini"
    assert Config.load(path).lock_minutes == 0
    path.write_text(f"[screen]\nlock_minutes = {text}\n")
    config = Config.load(path)
    config.save()
    assert config.lock_minutes == Config.load(path).lock_minutes == minutes


def test_config_with_secret_widgets(tmp_path):
    from odooterm.config import Config
    path = tmp_path / "config.ini"
    path.write_text("[screen]\nsecret_widgets = vault, my_key\n")
    config = Config.load(path)
    assert config.secret_widgets == {"vault", "my_key"}
    config.save()
    assert Config.load(path) == config


@pytest.mark.parametrize("content", [b"[screen\ntheme = amber\n", b"\xff\xfe\x00broken", b"[profile a]\nurl = x\nurl = y\n"])
def test_damaged_settings_are_kept(tmp_path, content):
    from odooterm.config import Config
    path = tmp_path / "config.ini"
    path.write_bytes(content)
    for number in range(2):
        config = Config.load(path)
        assert config.damaged
        spare = config.spare_path()
        config.remember("https://a.example", "a", "jane")
        assert spare.read_bytes() == content and not config.damaged and "a" in Config.load(path).profiles
        config.save()
        path.write_bytes(content)
    assert len(list(tmp_path.glob("*.damaged*"))) == 2
    assert not Config.load(tmp_path / "none.ini").damaged


def test_any_error_puts_a_record_back(monkeypatch):
    from odooterm import arch
    from odooterm.record import Record
    fields = {"name": arch.FieldInfo("name", {"type": "char"}, onchange=True)}
    record = Record(type("S", (), {"context": {}, "company_ids": [1], "uid": 1})(), "x", fields, id=1)
    record.reset({"name": "old"})
    monkeypatch.setattr(record, "_onchange", lambda names: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        record.set("name", "new")
    assert record.data["name"] == "old" and not record.dirty and not record.changed


def test_alt_keys_are_not_escape():
    from collections import deque
    import curses
    from odooterm.ui.terminal import Terminal

    class Window:
        def __init__(self, keys): self.keys = deque(keys)
        def timeout(self, _): pass
        def get_wch(self):
            if not self.keys:
                raise curses.error
            return self.keys.popleft()
    for keys, name in (("\x1b", "ESC"), ("\x1b\x1b", "ESC"), ("\x1b2", "F2"), ("\x1bx", ""), ("\x1b[1;9Zx", "")):
        term = Terminal.__new__(Terminal)
        term.window = Window(keys)
        assert term.key() == name
        assert term.key() == ("x" if keys.endswith("Zx") else "")
