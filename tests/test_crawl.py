import pytest

import crawl


@pytest.mark.parametrize("url", ["https://erp.example.com", "http://192.168.1.5:8069", "erp.example.com"])
def test_only_on_this_computer(url, monkeypatch, capsys):
    monkeypatch.setattr(crawl.Session, "login", lambda *args: pytest.fail("logged in"))
    with pytest.raises(SystemExit):
        crawl.main([url, "db", "admin", "admin"])
    assert "not on this computer" in capsys.readouterr().err


def test_menus_that_run_code():
    assert crawl.runs_code({"actionModel": "ir.actions.server"})
    assert not crawl.runs_code({"actionModel": "ir.actions.act_window"})
