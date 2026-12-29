"""Open every menu of an Odoo database and report everything that goes wrong.

    python tests/crawl.py [--server-actions] http://127.0.0.1:8919 demo admin admin [search word]

Only for a server on this computer. Menus that start a server action are left out, because opening one runs it: that can be
the stock scheduler, a mail synchronisation or a paid service. On a database that may be thrown away, --server-actions
opens them too.
"""

from __future__ import annotations

import argparse
import collections
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parent)]

from harness import Driver

from odooterm.rpc import Session, _is_local
from odooterm.ui.activities import ActivityScreen
from odooterm.ui.agenda import AgendaScreen
from odooterm.ui.kanban import KanbanScreen
from odooterm.ui.analysis import AnalysisScreen
from odooterm.ui.form import FormScreen
from odooterm.ui.list import ListScreen


def runs_code(menu: dict) -> bool:
    """Opening this menu runs a server action."""
    return menu.get("actionModel") == "ir.actions.server"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open every menu of an Odoo database and report everything that goes wrong.")
    for name in ("url", "db", "user", "password"):
        parser.add_argument(name)
    parser.add_argument("word", nargs="?", default="", help="only menus with this word in their name")
    parser.add_argument("--server-actions", action="store_true", help="also open menus that run a server action")
    args = parser.parse_args(argv)
    needle = args.word.lower()
    session = Session(args.url, args.db)
    if not _is_local(session.url):
        parser.error(f"{session.url} is not on this computer; use a test server here")
    session.login(args.user, args.password)
    driver = Driver(session, Path(tempfile.mkdtemp()), 80, 24)
    driver.auto_escape = True
    app = driver.app
    session.set_debug(True)
    app.debug = True
    app.reload_menus()
    problems, notes, kinds, seen = [], [], collections.Counter(), set()
    slow = []

    def attempt(where: str, work) -> bool:
        before, driver.shown = driver.shown, []
        began = time.time()
        try:
            work()
            ok = True
        except Exception as exc:
            driver.crashes.clear()
            frames = traceback.extract_tb(exc.__traceback__)[-2:]
            problems.append(f"{where}: {type(exc).__name__}: {exc}\n      " + " <- ".join(
                f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames)))
            ok = False
        app.dialogs.clear()
        if time.time() - began > 4:
            slow.append(f"{where}: {time.time() - began:.1f}s")
        for screen in driver.shown:
            notes.append(f"{where}: " + " ".join(line.strip("│┌└─┐┘ ") for line in screen.split("\n") if "│" in line)[:260])
        if app.status_style == "error" and app.status:
            notes.append(f"{where}: [status] {app.status}")
        app.status = ""
        driver.shown = before
        return ok

    def examine(where: str) -> None:
        for size in ((80, 24), (150, 45), (60, 20)):
            driver.term.resize(*size)
            attempt(f"{where} {size}", lambda: driver.send("IDLE"))
        driver.term.resize(80, 24)
        screen = app.screen
        if isinstance(screen, FormScreen):
            tabs = [c for c in screen.cells if c.kind == "tabs"]
            for _ in range(len(tabs[0].text) if tabs else 0):
                attempt(f"{where} tab", lambda: driver.send("PGDN"))
            attempt(f"{where} focus", lambda: driver.send(*["DOWN"] * 30, *["TAB"] * 10, *["UP"] * 10))
        if isinstance(screen, AgendaScreen):
            for keys in ("TAB", "TAB", "DOWN", "RIGHT", "PGDN"), ("w", "TAB", "TAB", "UP", "LEFT", "PGUP"), ("l", "DOWN", "w"), ("l",):
                attempt(f"{where} {keys}", lambda: driver.send(*keys))
        if isinstance(screen, KanbanScreen):
            attempt(f"{where} columns", lambda: driver.send("END", "HOME", *["RIGHT", "PGDN"] * 8, "-", "LEFT", "RIGHT", "+", " ", " "))
        if isinstance(screen, ListScreen) and screen.panel:
            attempt(f"{where} panel", lambda: driver.send("P", *["DOWN", "RIGHT"] * 4, " ", "ESC"))
        if isinstance(screen, ListScreen) and screen.can_edit_cells:
            attempt(f"{where} cells", lambda: driver.send("E", *["TAB"] * 6, "RIGHT", "DOWN", "UP", "BTAB", "ESC"))
        if isinstance(screen, ListScreen) and "activity" in screen.views and not screen.dialog:
            depth = len(app.stack)
            attempt(f"{where} activities", lambda: driver.do(lambda: app.push(ActivityScreen(app, screen.action, search=screen.search))))
            for size in ((80, 24), (150, 45), (60, 20)):
                driver.term.resize(*size)
                attempt(f"{where} activities {size}", lambda: driver.send("IDLE", "RIGHT", "DOWN", "END", "RIGHT", "LEFT"))
            driver.term.resize(80, 24)
            del app.stack[depth:]
        if isinstance(screen, AnalysisScreen):
            if screen.mode == "pivot":
                attempt(f"{where} G", lambda: driver.send("g"))
            for screen.kind in ("bars", "columns", "lines", "pie"):
                for size in ((80, 24), (150, 45), (60, 20)):
                    driver.term.resize(*size)
                    attempt(f"{where} {screen.kind} {size}", lambda: driver.send("RIGHT", "END", "HOME"))
            driver.term.resize(80, 24)
            attempt(f"{where} G", lambda: driver.send("g"))
            attempt(f"{where} measures", lambda: driver.send("m", "HOME", " ", "DOWN", " ", "DOWN", " ", "ENTER", "RIGHT", "LEFT"))
        attempt(f"{where} F9", lambda: driver.send("F9"))
        attempt(f"{where} copies", lambda: screen.copies())

    items = [(menu, label) for menu, label in app.menu_items() if needle in label.lower()]
    skipped = []
    for menu, label in items:
        if menu["actionID"] in seen:
            continue
        if runs_code(menu) and not args.server_actions:
            skipped.append(label)
            continue
        seen.add(menu["actionID"])
        app.stack = app.stack[:1]
        if not attempt(label, lambda m=menu: driver.do(lambda: app.actions.run(m["actionID"]))) or len(app.stack) < 2:
            kinds["no screen"] += 1
            notes.append(f"{label}: opens no screen")
            continue
        kinds[type(app.screen).__name__] += 1
        examine(label)
        if isinstance(app.screen, ListScreen):
            lister = app.screen
            row = next((r for r in lister.rows if r.kind == "record"), None)
            if row is None and lister.rows:
                attempt(f"{label} group", lambda: driver.send("HOME", "ENTER"))
                row = next((r for r in lister.rows if r.kind == "record"), None)
            if row is not None:
                depth = len(app.stack)
                attempt(f"{label} > record", lambda: driver.do(lambda: lister.open_record(row.data["id"])))
                if len(app.stack) > depth:
                    kinds["record"] += 1
                    examine(f"{label} > record")
                del app.stack[depth:]
            if lister.can_create:
                depth = len(app.stack)
                attempt(f"{label} > new", lambda: driver.do(lister.new))
                if len(app.stack) > depth:
                    kinds["new"] += 1
                    examine(f"{label} > new")
                del app.stack[depth:]
    print(f"{len(seen)} actions opened: {dict(kinds)}")
    if skipped:
        print(f"\n{len(skipped)} SERVER ACTIONS NOT OPENED (--server-actions)", *dict.fromkeys(skipped), sep="\n - ")
    print(f"\n{len(problems)} PROBLEMS")
    for text in dict.fromkeys(problems):
        print(" -", text)
    print(f"\n{len(notes)} NOTES")
    for text in dict.fromkeys(notes):
        if " F9: " not in text:
            print(" -", text)
    print("\nSLOW:", *slow, sep="\n - ")
    session.logout()
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
