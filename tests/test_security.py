"""What a hostile or badly configured server can not do."""

import io
import stat
import urllib.request

import pytest
import zipfile

from odooterm import expr
from odooterm.rpc import ConnectionFailed, Session, _SafeRedirect
from odooterm.ui.actions import PLAIN_FILES, only_data
from odooterm.ui.analysis import plain_cell
from test_rpc import VERSION, server, version  # noqa: F401


@pytest.mark.parametrize("address, number", [
    ("http://localhost:8069", 0), ("http://127.0.0.1:8069", 0), ("http://[::1]:8069", 0), ("https://erp.example.com", 0),
    ("erp.example.com:8069", 1), ("http://192.168.1.10", 1), ("HTTP://erp.example.com", 1), ("HTTPS://erp.example.com", 0), ("http://localhost.example.com", 1)])
def test_password_in_the_clear_is_a_risk(address, number):
    assert len(Session(address).risks()) == number


def test_other_server_is_a_risk(server):  # noqa: F811
    url, routes = server
    routes[VERSION] = version("19.0", 19)
    session = Session(url.replace("127.0.0.1", "localhost"))
    session.check()
    assert session.risks() == []
    session.url = "https://evil.example.com"
    assert "evil.example.com" in session.risks()[0]


@pytest.mark.parametrize("approved", [False, True])
def test_login_screen_asks_before_sending(server, tmp_path, monkeypatch, approved):  # noqa: F811
    from odooterm.config import Config
    from odooterm.ui.app import App
    from odooterm.ui.login import LoginScreen
    url, routes = server
    routes[VERSION] = (302, {"Location": url + VERSION}, "")
    typed = url.replace("127.0.0.1", "localhost")
    sent, asked = [], []
    real = Session.check

    def check(self):
        if "localhost" in self.url:
            routes[VERSION] = version("19.0", 19)
            self.url = url
        real(self)
    monkeypatch.setattr(Session, "check", check)
    monkeypatch.setattr(Session, "login", lambda self, user, password: sent.append(self.url))
    app = App(Config(tmp_path / "config.ini"))
    monkeypatch.setattr(app, "busy", lambda text="": None)
    monkeypatch.setattr(app, "start_session", lambda session: None)
    monkeypatch.setattr(app, "confirm", lambda text: asked.append(text) or approved)
    screen = LoginScreen(app, {"url": typed, "db": "demo", "user": "jan"})
    screen._set("password", "geheim")
    screen._login()
    assert len(asked) == 1 and sent == ([url] if approved else [])
    screen._login()  # the address is known once it has been approved
    assert len(asked) == (1 if approved else 2)


def test_redirect_never_drops_https():
    def follow(target):
        request = urllib.request.Request("https://erp.example.com:8443/web")
        return _SafeRedirect().redirect_request(request, None, 302, "", {}, target)
    assert follow("http://erp.example.com/web/login").full_url == "https://erp.example.com:8443/web/login"
    assert follow("https://other.example.com/x").full_url == "https://other.example.com/x"
    with pytest.raises(ConnectionFailed):
        follow("http://other.example.com/x")


@pytest.mark.parametrize("text", [
    "'%999999999d' % 1", "'%*d' % (999999999, 1)", "'%(a)999999999d' % {'a': 1}", "'%(a(b)c)99999999d' % {'a(b)c': 1}", "'%.999999999f' % 1", "b'%999999999d' % 1",
    "'" + "%(a)s" * 2000 + "' % {'a': '" + "x" * 2000 + "'}",
    "time.strftime('%999999999d')", "context_today().strftime('%_999999999d')", "context_today().strftime(format='%999999999d')",
    "'" + "a" * 2000 + "'.replace('a', '" + "b" * 2000 + "')"])
def test_expression_cannot_fill_the_memory(text):
    with pytest.raises(expr.ExprError):
        expr.evaluate(text)


def test_ordinary_formats_still_work():
    assert expr.evaluate("'%s-%02d' % ('a', 5)") == "a-05"
    assert expr.evaluate("'%(a)s 100%%' % {'a': 1}") == "1 100%"
    assert expr.evaluate("7 % 4") == 3
    assert len(expr.evaluate("time.strftime('%Y-%m-%d')")) == 10
    assert expr.evaluate("'a-b'.replace('-', '+')") == "a+b"


def test_spreadsheet_cells():
    assert plain_cell("=1+1") == "'=1+1" and plain_cell("  @x") == "'  @x"
    assert plain_cell("Azure Interior") == "Azure Interior"


def test_programs_are_not_plain_files():
    assert not PLAIN_FILES & {".desktop", ".html", ".htm", ".svg", ".sh", ".py", ".jar", ".docm", ".xlsm", ".doc", ".xls", ".ods", ".zip", ".appimage", ""}


def test_the_name_of_a_file_is_not_enough():
    def office(*parts):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for part in parts:
                archive.writestr(part, "x")
        return data.getvalue()
    good = office("[Content_Types].xml", "word/document.xml", "xl/printerSettings/printerSettings1.bin")
    assert only_data("a.docx", good) and only_data("A.PDF", b"%PDF-1.7") and only_data("a.csv", b"name;total\n") and only_data("a.txt", b"")
    for name, content in {
            "a.docx": office("[Content_Types].xml", "word/vbaProject.bin"), "b.docx": office("mimetype", "META-INF/manifest.xml"),
            "c.xlsx": b"\xd0\xcf\x11\xe0", "d.csv": good, "e.csv": b"\xef\xbb\xbf <?xml version='1.0'?>", "f.pdf": b"\x7fELF", "g.txt": b"#!/bin/sh",
            "h.pptx": b"", "i.desktop": b"text"}.items():
        assert not only_data(name, content), name


def test_error_log_is_private(tmp_path, monkeypatch):
    from odooterm.config import Config
    from odooterm.ui.app import App
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = App(Config(tmp_path / "config.ini"))
    monkeypatch.setattr(app, "message", lambda *args: None)
    path = tmp_path / "odooterm" / "errors.log"
    path.parent.mkdir()
    path.touch(0o644)
    app._crash(ValueError("x"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and "ValueError" in path.read_text()


def test_error_on_the_command_line_has_no_control_characters(monkeypatch, capsys, tmp_path):
    from odooterm import __main__ as program
    for name, value in {"ODOO_URL": "http://localhost:1", "ODOO_DB": "x", "ODOO_USER": "u", "ODOO_PASSWORD": "p"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(program.sys, "stdin", type("T", (), {"isatty": lambda self: True})())
    monkeypatch.setattr(program.sys.stdout, "isatty", lambda: True, raising=False)

    def fail(self):
        raise ConnectionFailed("\x1b]0;x\x07\x1b[2Jfout")
    monkeypatch.setattr(Session, "check", fail)
    assert program.main(["--config", str(tmp_path / "c.ini")]) == 1
    assert "\x1b" not in (shown := capsys.readouterr().err) and "fout" in shown
