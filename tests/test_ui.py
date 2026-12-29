"""Operates the real application with keys against the test server."""

import datetime as dt
import os
import shutil

import pytest

from odooterm.config import Config
from odooterm.rpc import OdooError

pytestmark = pytest.mark.server


def open_action(driver, xmlid):
    driver.do(lambda: driver.app.actions.run(xmlid))
    return driver.app.screen


def focus(driver, name):
    for _ in range(60):
        if getattr(getattr(driver.app.screen.focus, "info", None), "name", "") == name:
            return
        driver.send("TAB")
    raise AssertionError(f"{name} is niet met Tab te bereiken")


def new_order(driver, product="FURN_7777", quantity="2"):
    open_action(driver, "sale.action_quotations_with_onboarding")
    driver.send("F6")
    driver.send("=gemini", "ENTER", "ENTER")
    driver.send("F6", f"={product}", "ENTER")
    driver.send(f"={quantity}", "ENTER", "F2")
    return driver.app.screen.record


def test_order_to_payment(driver, session):
    order = new_order(driver)
    assert order.id and order.data["order_line"].records[0].data["price_subtotal"] == 140
    driver.send("F9", "=bevestig", "ENTER")
    assert order.data["state"] == "sale"

    driver.send("F9", "=levering:", "ENTER")
    picking = driver.app.screen.record
    assert picking.model == "stock.picking"
    driver.send("F9", "=controleer", "ENTER")
    if picking.data["state"] != "assigned":
        focus(driver, "move_ids" if session.major >= 19 else "move_ids_without_package")
        if session.major >= 19:  # there the description comes first
            driver.send("TAB")
        driver.send("=2", "ENTER")
    driver.send("F9", "=bevestig", "ENTER")
    if driver.app.screen.model == "confirm.stock.sms":
        driver.send("F9", "=sms uit", "ENTER")
    assert picking.data["state"] == "done"
    driver.send("ESC")
    assert order.data["order_line"].records[0].data["qty_delivered"] == 2

    driver.send("F9", "=factuur maken", "ENTER")
    driver.send("F2")
    invoice = driver.app.screen.record
    assert invoice.model == "account.move" and invoice.id
    driver.send("F9", "=bevestig", "ENTER")
    assert invoice.data["state"] == "posted"
    driver.send("F9", "=betaal", "ENTER")
    assert driver.app.screen.model == "account.payment.register"
    driver.send("F2")
    [state] = session.call("account.move", "read", [invoice.id], ["payment_state"])
    assert state["payment_state"] in ("paid", "in_payment")


def test_price_calculation_and_section_line(driver, session):
    open_action(driver, "sale.action_quotations_with_onboarding")
    driver.send("F6")
    driver.send("=gemini", "ENTER", "ENTER")
    driver.send("F6", "=FURN_7777", "ENTER")
    driver.send("=3", "ENTER")
    focus_column(driver, "price_unit")
    text = driver.send("=100*0,9", "ENTER")
    assert "270,00" in text
    driver.send("INS", "=sectie", "ENTER")
    driver.send("ENTER", "=Montage", "ENTER")
    driver.send("F2")
    record = driver.app.screen.record
    lines = session.call("sale.order.line", "search_read", [["order_id", "=", record.id]],
                         ["name", "display_type", "price_subtotal"])
    assert sorted((line["display_type"] or "", line["price_subtotal"]) for line in lines) == [("", 270.0), ("line_section", 0)]


def focus_column(driver, name):
    screen = driver.app.screen
    item = screen._grid_item()
    state = screen.grid_state(item)
    for _ in range(20):
        if state["columns"][state["col"]].name == name:
            return
        driver.send("TAB")
    raise AssertionError(name)


def test_missing_field_is_reported(driver):
    open_action(driver, "base.action_partner_form")
    driver.send("F6")
    text = driver.send("F2")
    assert "Verplicht" in text and driver.app.screen.record.id is None


def test_unsaved_changes_are_protected(driver):
    open_action(driver, "base.action_partner_form")
    driver.send("F6")
    driver.send("=Niet bewaren", "ENTER")
    assert "nog niet zijn bewaard" in driver.send("ESC")
    assert driver.app.screen.record.dirty
    driver.send("ESC", "RIGHT", "ENTER")
    assert type(driver.app.screen).__name__ == "ListScreen"


def test_search_group_and_option_codes(driver, session):
    for name in ("Zoektest Een", "Zoektest Twee"):
        session.call("res.partner", "create", [{"name": name, "email": "zoek@example.com"}])
    screen = open_action(driver, "base.action_partner_form")
    driver.send("F7", "=zoektest", "ENTER")
    assert len(screen.rows) >= 2
    driver.send("F8", "=land", "ENTER")
    assert any(row.kind != "record" for row in screen.rows)
    open_action(driver, "base.action_partner_form")
    driver.send("F7", "=zoektest", "ENTER")
    count = len(driver.app.screen.rows)
    driver.send("HOME", *["4"] * count, "ENTER", "v")
    assert session.call("res.partner", "search_count", [["name", "like", "Zoektest"]]) == 0


def test_search_bar_shows_the_active_filters(driver):
    screen = open_action(driver, "base.action_partner_form")
    screen.search.facets.clear()
    assert "/ om te zoeken" in driver.send("IDLE").split("\n")[1]
    line = driver.send("/", "=gemini", "ENTER").split("\n")[1]
    assert line.strip().startswith("Zoek: [") and "gemini]" in line


def test_space_marks_several_filters(driver):
    screen = open_action(driver, "sale.action_orders")
    state = screen.search
    state.facets.clear()
    shown = [f for f in state.search.filters if state.shown(f)]
    first, second = [f for f in shown if not f.date][:2]
    steps = shown.index(second) - shown.index(first)
    start = ["DOWN"] * shown.index(first)
    assert "[X]" in driver.send("F7", *start, " ") and not state.facets
    driver.send("F7", *start, " ", *["DOWN"] * steps, " ", "ENTER")
    assert {f.name for f in state.facets} == {first.name, second.name}
    driver.send("F7", *start, " ", "ENTER")
    assert {f.name for f in state.facets} == {second.name}
    driver.send("F7", "=gemini furniture", "ENTER")
    assert "gemini furniture" in state.summary()


def date_filter(state, field):
    return next(f for f in state.search.filters if f.date == field and state.shown(f))


def test_periods_of_a_date_filter(driver):
    state = open_action(driver, "account.action_account_invoice_report_all").search
    item, today = date_filter(state, "invoice_date"), driver.app.locale.today()
    assert item.label != item.name  # without a name of its own it gets the name of the field
    state.facets = []
    state.toggle_period(item, "month")
    assert state.chosen_periods(item) == ["month", "year"]  # a month belongs to a year
    first = today.replace(day=1)
    assert state.domain()[1:] == [["invoice_date", ">=", str(first)],
                                  ["invoice_date", "<", str((first + dt.timedelta(days=31)).replace(day=1))]]
    state.toggle_period(item, "year-1")
    assert state.facets[0].label.count("/") == 1  # the same month in two years
    state.toggle_period(item, "today")
    assert state.chosen_periods(item) == ["today"]
    state.toggle_period(item, "second_quarter")
    assert ["invoice_date", ">=", f"{today.year}-04-01"] in state.domain()
    state.toggle_period(item, "year")
    assert not state.facets  # no year, no period


def test_date_filter_in_the_window(driver):
    driver.term.resize(100, 45)
    state = open_action(driver, "account.action_account_invoice_report_all").search
    item = date_filter(state, "invoice_date")
    state.facets = []
    steps = ["DOWN"] * [f for f in state.search.filters if state.shown(f)].index(item)
    text = driver.send("F7", *steps, " ")
    assert "Filters" in text and "Groeperen op" in text and "Favorieten" in text and "Kwartaal 4" in text
    driver.send("F7", *steps, " ", "DOWN", " ", "DOWN", " ", "ENTER")
    assert sorted(state.chosen_periods(item)) == ["month", "month-1", "year"]
    last = next(i for i, (key, _) in enumerate(p for p in state.periods(item) if p[0]) if key == "week") + 3
    state.facets = []
    driver.send("F7", *steps, " ", *["DOWN"] * (last - 1), "ENTER", "=01-02-2026", "ENTER", "=15-02-2026", "ENTER")
    assert state.domain() == ["&", ["invoice_date", ">=", "2026-02-01"], ["invoice_date", "<", "2026-02-16"]]


def test_group_by_in_the_window(driver):
    screen = open_action(driver, "sale.action_orders")
    state = screen.search
    state.group_by = []
    driver.send("F7", "RIGHT", " ", "ENTER")
    assert len(state.group_by) == 1 and screen.rows[0].kind == "group"
    state.group_by = []
    state.toggle_group("date_order", "month")
    state.toggle_group("date_order", "year")
    assert state.group_by == ["date_order:year", "date_order:month"]
    state.toggle_group("date_order", "month")
    assert state.group_by == ["date_order:year"]


def test_favourites(driver, session):
    screen = open_action(driver, "sale.action_orders")
    state = screen.search
    names = lambda: [f["name"] for f in state.favorites]
    try:
        driver.send("F7", "=gemini", "ENTER")
        state.group_by, state.order = ["partner_id"], "name desc"
        driver.send("F7", "RIGHT", "RIGHT", "END", *["DOWN"] * len(state.favorites), "ENTER", "=Testfavoriet", "ENTER", "ENTER")
        assert "Testfavoriet" in names()
        domain = state.domain()

        state = open_action(driver, "sale.action_orders").search
        assert "Testfavoriet" in names()
        place = ["DOWN"] * names().index("Testfavoriet")
        driver.send("F7", "RIGHT", "RIGHT", *place, " ", "ENTER")
        assert (state.group_by, state.order) == (["partner_id"], "name desc")
        assert state.summary().startswith("Testfavoriet") and len(state.domain()) == len(domain)
        driver.send("F7", "RIGHT", "RIGHT", *place, " ", "ENTER")
        assert not state.facets and not state.group_by
        driver.send("F7", "RIGHT", "RIGHT", *place, "DEL", "LEFT", "ENTER", "ESC")
        assert "Testfavoriet" not in names()
    finally:
        session.call("ir.filters", "unlink", session.call("ir.filters", "search", [["name", "=", "Testfavoriet"]]))
        session.forget_views()


def test_favourite_of_a_report(driver):
    screen = open_action(driver, "account.action_account_invoice_report_all")
    favorite = {"id": 1, "name": "Per land", "domain": "[]", "sort": "[]",
                "context": "{'group_by': ['invoice_date:month', 'country_id']}"}
    screen.search.favorites = [favorite]
    screen.mode = "graph"
    driver.send("F7", "RIGHT", "RIGHT", "ENTER")
    assert (screen.rows_by, screen.cols_by) == (["invoice_date:month"], ["country_id"])
    screen.mode = "pivot"
    favorite["context"] = "{'group_by': ['partner_id'], 'pivot_column_groupby': ['invoice_date:year'], 'pivot_measures': ['quantity']}"
    driver.send("F7", "RIGHT", "RIGHT", "ENTER")  # off
    driver.send("F7", "RIGHT", "RIGHT", "ENTER")
    assert (screen.rows_by, screen.cols_by, screen.measure) == (["partner_id"], ["invoice_date:year"], "quantity")


def test_space_never_carries_out(driver):
    screen = open_action(driver, "sale.action_orders")
    driver.send("F7", "=gemini", "ENTER")  # Odoo 18 has no default filter here
    before = screen.search.summary()
    assert "Zoeken en filteren" in driver.send("F7", *["UP"], " ")  # the last line clears everything
    assert "Acties" in driver.send("F9", " ")
    assert driver.app.screen is screen and screen.search.summary() == before != ""


def test_space_switches_groupings(driver):
    state = open_action(driver, "sale.action_orders").search
    state.group_by = []
    names = [g.group_by for g in state.search.groups if state.metas.get(g.group_by, {}).get("type") == "many2one"][:2]
    at = [[g.group_by for g in state.search.groups].index(n) for n in names]
    driver.send("F8", *["DOWN"] * at[0], " ", *["DOWN"] * (at[1] - at[0]), " ", "ENTER")
    assert state.group_by == names
    assert "[X]" in driver.send("F8")
    driver.send("F8", *["DOWN"] * (at[0] + 1), " ", "ENTER")
    assert state.group_by == names[1:]


def test_sending_a_quotation_by_mail(driver):
    order = new_order(driver)
    driver.send("F9", "ENTER")  # Send, the first line
    if driver.app.screen.model == "base.document.layout":  # a new company first chooses its letterhead
        driver.send("F2")
    assert driver.app.screen.model == "mail.compose.message" and driver.app.screen.record.data["partner_ids"]
    driver.send("F9", "=verzenden", "ENTER")
    assert driver.app.screen.record is order and order.data["state"] == "sent"
    assert driver.app.status == "Bericht verstuurd." or driver.app.session.major == 18


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext is not installed")
def test_print_preview_as_text(driver, tmp_path):
    new_order(driver)
    text = driver.send("F9", "=offerte / order", "ENTER")
    assert "Offerte" in text and "S=Bewaren" in text
    assert "140,00" in driver.send("F9", "=offerte / order", "ENTER", "PGDN")  # fits, though the page is wider


def test_switching_company_leaves_the_previous_one_out(driver, session):
    first = session.company_ids
    current = session.companies[first[0]]
    other = next(c for c in session.companies.values() if c["id"] not in first and not c.get("child_ids"))
    try:
        driver.send("F9", "=bedrijf wisselen", "ENTER", f"={other['name']}", "ENTER", "ENTER")
        assert session.company_ids == [other["id"]]
        assert driver.app.status.startswith("U werkt nu in") and not driver.app.status.endswith("..")
        session.set_companies([other["id"], current["id"]])  # the same company again keeps what was marked
        driver.send("F9", "=bedrijf wisselen", "ENTER", f"={other['name']}", "ENTER", "ENTER")
        assert session.company_ids == [other["id"], current["id"]]
    finally:
        session.set_companies(first)
        driver.app.reload_menus()


def test_logging_out_returns_to_the_login_screen(session, tmp_path):
    from harness import Driver
    from odooterm.rpc import Session
    for keys in (("^Q", "ENTER"), ("F9", "=afmelden", "ENTER", "ENTER")):
        own = Session(session.url, session.db)
        own.login("admin", "admin")
        driver = Driver(own, tmp_path)
        driver.send("^Q", "ESC")
        assert driver.app.session is own and own.uid
        driver.send(*keys)
        assert driver.app.running and driver.app.session is None and not driver.app.stack and not own.uid


def test_browser_only_parts_are_left_out(driver):
    new_order(driver)
    assert "Voorbeeld" not in driver.send("F9")
    driver.send("ESC")
    labels = [label for _, label in driver.app.menu_items()]
    assert any(label.startswith("Chat") for label in labels) and any("Verkoop" in label for label in labels)
    assert not [label for label in labels if "Dashboards > Dashboards" in label or "Thema store" in label or "Audio" in label]
    screen = driver.app.screen
    for action in ({"type": "ir.actions.client", "tag": "some_dashboard"}, {"type": "ir.actions.act_url", "url": "/my/orders/1"}):
        driver.do(lambda: driver.app.actions.run(action))
        assert driver.app.screen is screen and "alleen in de browser" in driver.app.status


def test_export_and_import(driver, session, tmp_path):
    source = tmp_path / "klanten.csv"
    source.write_text("name;email;city\nImporttest;imp@example.com;Utrecht\n", encoding="utf-8")
    open_action(driver, "base.action_partner_form")
    driver.send("F9", "=import", "ENTER", f"={source}", "ENTER", "F2", "RIGHT", "ENTER")
    ids = session.call("res.partner", "search", [["name", "=", "Importtest"], ["city", "=", "Utrecht"]])
    assert ids
    driver.send("F7", "=importtest", "ENTER")
    target = tmp_path / "uit.csv"
    driver.send("^E", "F6", "F8", "ENTER", "^U", f"={target}", "ENTER")  # CSV, with names that can be imported
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    assert "Importtest" in lines[1] and "email" in lines[0] and len(lines) == 2
    session.call("res.partner", "unlink", ids)


def test_messages_activity_and_attachment(driver, session, tmp_path):
    record = new_order(driver)
    driver.send("F10")
    assert "Belt morgen" in driver.send("F6", "=Belt morgen", "F2")
    driver.send("F8")
    driver.send("F2")
    assert session.call("mail.activity", "search_count",
                        [["res_model", "=", "sale.order"], ["res_id", "=", record.id]]) == 1
    driver.send("ESC")
    bestand = tmp_path / "brief.txt"
    bestand.write_text("hallo")
    driver.send("F9", "=bijlagen", "ENTER")
    assert "brief.txt" in driver.send("F6", f"={bestand}", "ENTER")


def test_older_messages_changes_and_chat(driver, session):
    from odooterm.ui.chatter import ChannelsScreen, ChatterScreen, InboxScreen
    partner = session.call("res.partner", "create", [{"name": "Berichtentest"}])[0]
    for number in range(35):
        session.call("res.partner", "message_post", [partner], body=f"bericht {number}")
    driver.do(lambda: driver.app.push(ChatterScreen(driver.app, "res.partner", partner, "x")))
    screen = driver.app.screen
    assert [screen.messages[0]["text"], len(screen.messages), screen.more] == ["bericht 34", 30, True]
    older = screen._fetch(screen.messages[-1]["id"])
    assert older[0]["text"] == "bericht 4" and older[0]["author"] != "Systeem"
    session.call("res.partner", "unlink", [partner])

    order = new_order(driver)
    session.call("sale.order", "action_confirm", [order.id])
    assert "→ Verkooporder" in driver.send("F10").replace("\n", " ")

    colleague = session.call("res.users", "search_read", [["share", "=", False], ["id", "!=", session.uid]], ["name"], limit=1)[0]
    driver.do(lambda: driver.app.push(ChannelsScreen(driver.app)))
    driver.send("F6", f"={colleague['name']}", "ENTER")
    assert type(driver.app.screen).__name__ == "ChatScreen"
    assert "hallo collega" in driver.send("ENTER", "=hallo collega", "F2")
    driver.do(lambda: driver.app.push(InboxScreen(driver.app)))
    assert isinstance(driver.app.screen, InboxScreen)


def test_more_companies(driver, session, tmp_path):
    first = session.company_ids
    other = next(c for c in session.companies.values() if c["id"] not in first)
    try:
        driver.term.keys.extend([*other["name"], "ENTER", "ENTER"])
        driver.do(driver.app.choose_companies)
        assert session.company_ids[0] == other["id"] and other["name"][:20] in driver.send("IDLE")
        partner = session.call("res.partner", "create", [{"name": "Bedrijventest", "company_id": other["id"]}])[0]
        session.set_companies(first)
        assert not session.call("res.partner", "search", [["id", "=", partner]])
        show = {"type": "ir.actions.act_window", "res_model": "res.partner", "res_id": partner, "views": [(False, "form")]}
        driver.term.keys.extend(["RIGHT", "ENTER"])
        driver.do(lambda: driver.app.actions.run(show))
        assert session.company_ids == [*first, other["id"]] and "+1" in driver.send("IDLE").split("\n")[0]
        assert session.call("res.partner", "search", [["id", "=", partner]]) == [partner]
        session.call("res.partner", "unlink", [partner])
    finally:
        session.set_companies(first)


def test_pdf_report(driver, session):
    record = new_order(driver)
    action = session.load_action("sale.action_report_saleorder", {})
    content, name = session.report(action, [record.id])
    assert content.startswith(b"%PDF") and name.endswith(".pdf")


def test_settings_open_on_the_right_tab(driver):
    screen = open_action(driver, "sale.action_sale_config_settings")
    pages = next(i for i in screen.form.items if type(i).__name__ == "NotebookItem")
    assert pages.pages[screen.pages[id(pages)]].name == "sale_management"


@pytest.fixture
def board(driver, session):
    """A pipeline with one lead of its own, in the first stage."""
    screen = open_action(driver, "crm.crm_lead_action_pipeline")
    stages = session.call("crm.stage", "search", [], order="sequence, id")
    lead = session.call("crm.lead", "create", {"name": "Kaart een", "type": "opportunity", "stage_id": stages[0],
                                               "user_id": session.uid, "expected_revenue": 1234, "priority": "2"})
    screen.search.facets.append(screen.search.field_facet(screen.search.search.fields[0], "Kaart"))
    screen._changed(True)
    yield screen, stages, lead
    session.call("crm.lead", "unlink", session.call("crm.lead", "search", [["name", "like", "Kaart"]],
                                                     context={"active_test": False}))


def test_kanban_moves_a_card(driver, session, board):
    screen, stages, lead = board
    stage = lambda: session.call("crm.lead", "read", [lead], ["stage_id"])[0]["stage_id"][0]
    text = driver.send("IDLE")
    assert type(screen).__name__ == "KanbanScreen" and "┼" in text and "Kaart een" in text and "**" in text
    assert len(screen.lanes) == len(stages)  # empty columns too
    assert screen.current.data["id"] == lead
    driver.send(">")
    assert stage() == stages[1] and screen.lane == 1 and screen.current.data["id"] == lead
    driver.send("<")
    assert stage() == stages[0] and screen.lane == 0
    driver.send("m", f"={screen.lanes[2].label}", "ENTER")
    assert stage() == stages[2] and screen.lane == 2


def test_kanban_moves_marked_cards(driver, session, board):
    screen, stages, lead = board
    session.call("crm.lead", "copy", [lead], {"name": "Kaart twee", "stage_id": stages[0]})
    driver.send("F5", "HOME", " ", " ")
    assert len(screen.marked) == 2
    driver.send(">")
    assert not screen.marked and [lane.count for lane in screen.lanes[:2]] == [0, 2]


def test_kanban_folds_columns_and_starts_a_record_there(driver, session, board):
    screen, stages, lead = board
    driver.send("-")
    assert screen.lanes[0].folded and screen.current is None
    driver.send("F5")
    assert screen.lanes[0].folded  # stays folded
    driver.send("ENTER")
    assert not screen.lanes[0].folded and screen.current.data["id"] == lead
    driver.send("RIGHT", "F6")
    assert driver.app.screen.record.data["stage_id"]["id"] == stages[1]


def test_kanban_and_list_share_the_search(driver, board):
    screen, _, lead = board
    driver.send("l")
    listed = driver.app.screen
    assert type(listed).__name__ == "ListScreen" and [row.data["id"] for row in listed.rows] == [lead]
    driver.send("F11", "=Kanban", "ENTER")
    assert type(driver.app.screen).__name__ == "KanbanScreen" and driver.app.screen.total == 1


def test_kanban_by_a_field_that_cannot_change(driver, session):
    open_action(driver, "sale.action_orders").search.group_by = ["state"]
    driver.do(lambda: driver.app.actions.switch(driver.app.screen, "kanban"))
    screen = driver.app.screen
    driver.send("IDLE")
    assert not screen.can_move and "< >" not in dict(screen.keys())
    before = [lane.count for lane in screen.lanes]
    assert "niet" in driver.send(">") and [lane.count for lane in screen.lanes] == before


def test_kanban_without_a_grouping_is_a_list(driver):
    assert type(open_action(driver, "contacts.action_contacts")).__name__ == "ListScreen"


def test_kanban_fits_every_window(driver, board):
    screen = board[0]
    for size in (40, 12), (60, 20), (80, 24), (200, 60):
        driver.term.resize(*size)
        for key in ["RIGHT"] * len(screen.lanes) + ["-", "LEFT", "+"]:
            driver.send(key)
            assert screen.lane in [number for number, *_ in screen.shape]
            assert sum(size for *_, size in screen.shape) < driver.term.columns


def test_calendar_and_analysis(driver, session):
    screen = open_action(driver, "calendar.action_calendar_event")
    assert type(screen).__name__ == "AgendaScreen"
    text = driver.send("F6")
    assert "Afspraak" in text
    driver.send("=Testafspraak", "ENTER", "F2")
    assert driver.app.screen.record.id
    session.call("calendar.event", "unlink", [driver.app.screen.record.id])
    open_action(driver, "sale.action_order_report_all")
    assert "Totaal" in driver.send("IDLE")


def test_calendar_grid(driver, session):
    day = driver.app.locale.today().replace(day=1) + dt.timedelta(days=9)
    day -= dt.timedelta(days=day.weekday())  # a Monday, with the whole week in one month
    at = lambda hour, days=0: driver.app.locale.to_server(dt.datetime.combine(day + dt.timedelta(days=days), dt.time(hour)))
    events = [session.call("calendar.event", "create", values) for values in (
        {"name": "Raster een", "start": at(9), "stop": at(11)},
        {"name": "Raster twee", "start": at(10), "stop": at(12)},
        {"name": "Rasterbeurs", "allday": True, "start_date": str(day + dt.timedelta(days=1)),
         "stop_date": str(day + dt.timedelta(days=3)), "start": at(8, 1), "stop": at(18, 3)})]
    try:
        driver.term.resize(120, 40)
        screen = open_action(driver, "calendar.action_calendar_event")
        screen.search.facets = []
        if screen.week:
            driver.send("w")
        screen.day = day
        text = driver.send("F5")
        assert f"►{day.day}◄" in text and "09:00 Raster" in text and "┼" in text
        assert text.count("Rasterbeurs") == 1  # one bar over three days

        text = driver.send("w")
        assert screen.week and "10:00 │" in text and "─┴─" in text
        screen.minute = 9 * 60
        assert [e.event["display_name"] for e in screen._selected()] == ["Raster een"]
        driver.send("DOWN", "DOWN")
        assert {e.event["display_name"] for e in screen._selected()} >= {"Raster een", "Raster twee"}
        driver.send("RIGHT")
        assert screen.day == day + dt.timedelta(days=1)
        screen.minute = -1
        driver.send("ENTER")
        assert driver.app.screen.record.data["name"] == "Rasterbeurs"
        driver.send("F12")

        assert "Raster een" in driver.send("l") and not screen.drawn  # the list per day
        driver.send("l")
        driver.term.resize(50, 20)
        driver.send("IDLE")
        assert not screen.drawn  # too narrow for a grid
    finally:
        session.call("calendar.event", "unlink", events)


def test_calendar_by_a_date_without_order(driver):
    open_action(driver, "sale.action_orders")
    driver.do(lambda: driver.app.actions.switch(driver.app.screen, "calendar"))
    assert type(driver.app.screen).__name__ == "AgendaScreen"


def test_calendar_shows_own_events(driver, session):
    begin = driver.app.locale.to_server(dt.datetime.combine(driver.app.locale.today(), dt.time(9)))
    other = session.call("res.partner", "create", {"name": "Raster Collega"})
    event = session.call("calendar.event", "create", {
        "name": "Van een ander", "start": begin, "stop": begin, "partner_ids": [[6, 0, [other]]],
        "user_id": session.call("res.users", "search", [["id", "!=", session.uid], ["share", "=", False]], limit=1)[0]})
    ticked = "partner_checked" if session.major < 20 else "active"
    kept = session.call("calendar.filters", "search", [["user_id", "=", session.uid], [ticked, "=", True]])
    session.call("calendar.filters", "write", kept, {ticked: False})
    try:
        screen = open_action(driver, "calendar.action_calendar_event")
        shown = lambda: event in [e.event["id"] for e in screen.entries]
        assert not shown() and "Van: " in driver.send("IDLE")
        driver.send("p", "END", "ENTER", "=Raster Collega", "ENTER")  # add and tick a colleague
        assert shown() and [o["name"] for o in screen.others if o["checked"]] == ["Raster Collega"]
        place = [o["name"] for o in screen.others].index("Raster Collega") + 1
        driver.send("p", "HOME", *["DOWN"] * place, " ", "ENTER")
        assert not shown() and not any(o["checked"] for o in screen.others)
        driver.send("p", "END", "UP", " ", "ENTER")  # everyone
        assert shown() and screen.everyone
    finally:
        session.call("calendar.event", "unlink", [event])
        session.call("calendar.filters", "unlink", session.call(
            "calendar.filters", "search", [["partner_id", "=", other]], context={"active_test": False}))
        session.call("res.partner", "unlink", [other])
        session.call("calendar.filters", "write", kept, {ticked: True})


def test_new_event_at_the_cursor(driver):
    screen = open_action(driver, "calendar.action_calendar_event")
    if not screen.week:
        driver.send("w")
    screen.minute = 14 * 60
    driver.send("F6")
    begin = driver.app.locale.to_local(driver.app.screen.record.data["start"])
    assert (begin.date(), begin.hour) == (screen.day, 14)


def test_charts(driver, session):
    new_order(driver)
    screen = open_action(driver, "sale.action_order_report_all")
    if screen.mode != "graph":
        driver.send("g")
    screen.rows_by, screen.cols_by = ["date:month"], ["state"]
    screen.reload()
    for kind, sign in ("bars", "█"), ("columns", "└"), ("lines", "■"), ("pie", "%"):
        screen.kind = kind
        text = driver.send("IDLE")
        assert sign in text and "Totaal:" in text, kind
    assert "Taart" in driver.send("t")
    driver.send("ENTER")
    assert type(driver.app.screen).__name__ == "ListScreen"


def test_chart_of_a_dashboard(driver, session):
    screen = open_action(driver, "account.open_account_journal_dashboard_kanban")
    assert screen.graph == "kanban_dashboard_graph"
    driver.send("IDLE")
    chart = '[{"key": "Saldo", "values": [{"label": "Een", "value": 5}, {"label": "Twee", "value": -3}]}]'
    screen.rows[0].data[screen.graph] = chart
    del screen.rows[1:]
    text = driver.send("IDLE")
    assert "Saldo" in text and "Twee" in text and "█" in text and "░" in text


def test_expired_session_keeps_input(session, tmp_path):
    from conftest import DB, URL
    from harness import Driver

    from odooterm.rpc import Session
    session = Session(URL, DB)  # a session of its own: the shared one stays intact
    session.login("admin", "admin")
    driver = Driver(session, tmp_path)
    open_action(driver, "base.action_partner_form")
    driver.send("F6")
    name = f"Sessietest {dt.datetime.now():%H%M%S}"
    driver.send(f"={name}", "ENTER")
    session.jsonrpc("/web/session/destroy", {})
    driver.send("F2", "=admin", "ENTER")
    assert driver.app.screen.record.data["name"] == name
    driver.send("F2")
    partner = driver.app.screen.record.id
    assert partner
    session.call("res.partner", "unlink", [partner])


@pytest.mark.parametrize("size", [(80, 24), (132, 43), (60, 16)])
def test_every_size_fits(driver, size):
    driver.term.resize(*size)
    new_order(driver)
    text = driver.send("IDLE")
    lines = text.split("\n")
    assert len(lines) == size[1] and all(len(line) <= size[0] for line in lines)
    assert "F12=Terug" in text


def test_missing_page_is_not_an_expired_session(session):
    from odooterm.rpc import ConnectionFailed, SessionExpired
    with pytest.raises(ConnectionFailed) as caught:
        session.jsonrpc("/bestaat/niet", {})
    assert not isinstance(caught.value, SessionExpired)


def pull_down(driver):
    return driver.app.stack[0].pull


def test_menu_unfolds_with_arrows_and_numbers(driver):
    pull = pull_down(driver)
    names = [menu["name"] for menu in pull.bar()]
    number = names.index("Verkoop") + 1
    text = driver.send(f"={number}", "ENTER")
    assert "Orders ►" in text and pull.path == [number - 1, 0]
    assert "Offertes" in driver.send("RIGHT")
    driver.send("LEFT", "ESC")
    assert pull.path == [number - 1]
    assert "bestaat niet" in driver.send("=99", "ENTER") and pull.path == [number - 1]
    driver.send(f"={number}.1.1", "ENTER")
    assert driver.app.screen.model == "sale.order"


def test_every_menu_can_be_unfolded(driver):
    pull = pull_down(driver)
    driver.send("DOWN")
    seen = []
    for size in ((80, 24), (60, 14), (132, 43)):
        driver.term.resize(*size)
        for _ in pull.bar():
            driver.send(*["END", "RIGHT", "LEFT"] if len(pull.path) > 1 else ["IDLE"])
            seen.append(len(pull.path) > 1)
            pull.path = pull.path[:2]
            driver.send("RIGHT" if len(pull.path) < 2 else "HOME")
            pull._sideways(1, len(pull.bar()))
    assert sum(seen) > len(seen) / 2


def test_every_app_can_open_its_own_screen(driver):
    menus = driver.app.menus or driver.app.session.menus()
    reachable = {entry["actionID"] for entry in menus.values() if entry.get("actionID") and not entry.get("children")}
    for key in menus["root"]["children"]:
        app = menus[str(key)]
        assert not app.get("actionID") or app["actionID"] in reachable, app["name"]


def test_menu_over_a_form_keeps_unsaved_input(driver):
    open_action(driver, "base.action_partner_form")
    driver.send("F6")
    driver.send("=Menutest", "ENTER")
    form = driver.app.screen
    assert "Keuze of zoekwoord" in driver.send("F3")
    driver.send("F3", "F12")
    assert driver.app.screen is form and form.record.data["name"] == "Menutest"
    assert "nog niet zijn bewaard" in driver.send("F3", "F3")
    driver.send("F3", "F3", "n")
    assert type(driver.app.screen).__name__ == "MenuScreen"


def test_language_follows_the_odoo_user(session, tmp_path):
    """If the user changes the language in Odoo, the program follows at once."""
    from harness import Driver
    from odooterm import i18n
    from odooterm.rpc import Session
    own = Session(session.url, session.db)
    own.login("admin", "admin")
    before = own.context["lang"]
    driver = Driver(own, tmp_path)
    try:
        for code, word in (("en_US", "Unfold"), ("nl_NL", "Uitklappen")):
            own.call("res.users", "write", [own.uid], {"lang": code})
            driver.do(lambda: driver.app.actions.run({"type": "ir.actions.client", "tag": "reload_context"}))
            assert own.context["lang"] == code
            assert word in driver.send("IDLE")
    finally:
        own.call("res.users", "write", [own.uid], {"lang": before})
        own.logout()
        i18n.use(before)


@pytest.fixture
def fake_cups(tmp_path, monkeypatch):
    """Stand-ins for lp and lpstat, so that no test ever reaches a real printer."""
    folder = tmp_path / "cups"
    folder.mkdir()
    (folder / "names").write_text("Office\nWarehouse\n")
    scripts = {"lpstat": f'[ "$1" = -e ] && cat {folder}/names || echo "system default destination: Warehouse"',
               "lp": f'echo "$@" >> {folder}/jobs; [ -s "$6" ] || exit 1; [ ! -e {folder}/broken ] || '
                     '{ echo "out of paper" >&2; exit 1; }'}
    for name, body in scripts.items():
        (folder / name).write_text(f"#!/bin/sh\n{body}\n")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    return folder


def test_printing(driver, fake_cups):
    config, actions = driver.app.config, driver.app.actions

    def run(*keys):
        driver.term.keys.extend(keys)
        actions.show_file(b"hello", "note.txt")
        return (fake_cups / "jobs").read_text().splitlines() if (fake_cups / "jobs").exists() else []

    assert run("P", "ESC") == []
    assert run("P", "ENTER")[-1].startswith("-d Warehouse -t note.txt -- ")  # the default printer first
    assert config.printer == "Warehouse" and "Warehouse" in driver.app.status
    assert run("P", "UP", "ENTER")[-1].startswith("-d Office ")
    assert Config.load(config.path).printer == "Office"
    assert run("P", "ENTER")[-1].startswith("-d Office ")  # and then the one used last
    (fake_cups / "names").write_text("Office\n")
    assert len(run("P")) == 4  # a single printer needs no question


def test_printing_goes_wrong(driver, fake_cups):
    show = driver.app.actions.show_file
    (fake_cups / "names").write_text("Office\n")
    (fake_cups / "broken").touch()
    with pytest.raises(OdooError, match="out of paper"):
        driver.term.keys.append("P")
        show(b"hello", "note.txt")
    (fake_cups / "names").write_text("")
    with pytest.raises(OdooError):
        driver.term.keys.append("P")
        show(b"hello", "note.txt")


def session_order(driver, screen, limit):
    return driver.app.session.call(screen.model, "search", screen.search.domain(), order=screen.order, limit=limit,
                                   context=screen.call_context)


def test_sorting_by_heading(driver):
    screen = open_action(driver, "contacts.action_contacts")
    driver.send("IDLE")
    assert screen.heading is None
    names = [c.name for c in screen.visible_columns()]
    driver.send("S")
    assert screen.heading is not None
    driver.send(*["LEFT"] * 10, "RIGHT")
    column = names[screen.heading]
    assert "▲" in driver.send("ENTER", "IDLE") and screen.orders[0] == (column, False)
    assert "▼" in driver.send("ENTER", "IDLE") and screen.orders[0] == (column, True)
    ids = [row.data["id"] for row in screen.rows]
    assert ids == session_order(driver, screen, len(ids))
    driver.send("ESC")
    assert screen.heading is None and driver.app.screen is screen
    driver.send(">", "DOWN", "DOWN")
    assert screen.heading is None and screen.index == 1
    driver.send("S", "RIGHT", "ENTER", "ESC")
    assert [name for name, _ in screen.orders[:2]] == [names[names.index(column) + 1], column]  # the earlier order is second


@pytest.fixture
def partners(session):
    ids = session.call("res.partner", "create", [{"name": f"Zz test {n}", "is_company": True} for n in range(3)])
    yield ids
    session.call("res.partner", "unlink", ids)


def partner_list(driver, ids):
    action = driver.app.session.load_action("contacts.action_contacts")
    driver.do(lambda: driver.app.actions.run({**action, "context": {}, "domain": [["id", "in", ids]],
                                              "views": [[False, "list"], [False, "form"]]}))
    driver.send("IDLE")
    return driver.app.screen


def test_change_several_lines(driver, session, partners):
    screen = partner_list(driver, partners)
    assert "F2" not in dict(screen.keys())
    driver.send("F2")
    assert "arkeer" in driver.app.status
    driver.send(" ", " ")
    marked = list(screen.marked)
    assert len(marked) == 2 and "F2" in dict(screen.keys())

    def change(field, *keys):
        label = next(c.label for c in screen.columns if c.name == field)
        return driver.send("F2", f"={label}", "ENTER", *keys)

    change("email", "=info@example.com", "ENTER", "ENTER")  # not confirmed
    assert not any(row["email"] for row in session.call("res.partner", "read", partners, ["email"]))
    change("email", "=info@example.com", "ENTER", "RIGHT", "ENTER")
    rows = {row["id"]: row["email"] for row in session.call("res.partner", "read", partners, ["email"])}
    assert [rows[i] for i in partners if i in marked] == ["info@example.com"] * 2
    assert [rows[i] for i in partners if i not in marked] == [False]
    assert list(screen.marked) == marked and "2" in driver.app.status


def test_change_several_lines_only_where_odoo_allows_it(driver):
    screen = open_action(driver, "base.action_country")
    driver.send("IDLE")
    driver.send(" ", "F2")
    assert not screen.can_multi_edit and not driver.app.dialogs and driver.app.status


def test_tags_are_added(driver, session, partners):
    old, new = session.call("res.partner.category", "create", [{"name": "Zz old"}, {"name": "Zz new"}])
    session.call("res.partner", "write", partners[:1], {"category_id": [[4, old]]})
    screen = partner_list(driver, partners)
    driver.send("A")
    label = next(c.label for c in screen.columns if c.name == "category_id")
    driver.send("F2", f"={label}", "ENTER", "=Zz new", " ", "ENTER", "RIGHT", "ENTER")
    rows = session.call("res.partner", "read", partners, ["category_id"])
    session.call("res.partner.category", "unlink", [old, new])
    assert sorted(sorted(row["category_id"]) for row in rows) == sorted([sorted([old, new]), [new], [new]])


def test_records_opened_last(driver, session, partners):
    screen = partner_list(driver, partners)
    driver.send("^Y")
    assert driver.app.status  # nothing yet
    driver.send("ENTER", "IDLE")
    first = driver.app.screen.record.id
    driver.send("F12", "DOWN", "ENTER", "IDLE")
    second = driver.app.screen.record.id
    assert first != second and driver.app.recent[0][:2] == ("res.partner", second)
    driver.send("F12", "F12", "^Y", "DOWN", "ENTER", "IDLE")
    assert driver.app.screen.record.id == first
    assert [row[1] for row in driver.app.recent] == [first, second]
    assert screen not in driver.app.stack


@pytest.fixture
def colleague(session):
    """Another user, with a conversation with the user of the tests."""
    from conftest import DB, URL
    from odooterm.rpc import Session
    name = f"zz{dt.datetime.now().timestamp()}"
    group = "group_ids" if session.major >= 19 else "groups_id"
    user = session.call("res.users", "create", [{"name": "Zz Colleague", "login": name, "password": name + "!Aa1"}])[0]
    internal = session.call("res.users", "read", [session.uid], [group])[0][group]
    session.call("res.users", "write", [user], {group: [[6, 0, internal]]})
    other = Session(URL, DB)
    other.login(name, name + "!Aa1")
    yield other
    other.logout()
    session.call("res.users", "write", [user], {"active": False})


def test_new_chat_message(driver, session, colleague):
    from odooterm.ui.chatter import ChatScreen, _id, request_store
    app = driver.app
    driver.send("IDLE")
    before = app.work
    me = session.info["partner_id"]
    if session.major < 19:
        store = colleague.call("discuss.channel", "channel_get", partners_to=[me])
    else:
        store = request_store(colleague, "/discuss/get_or_create_chat", {"partners_to": [me]})
    answers = [_id(a["channel"]) for a in store.get("DataResponse") or [] if a.get("channel")]
    channel = (answers or [_id(c) for c in store.get("discuss.channel") or []])[0]

    def write(text):
        colleague.call("discuss.channel", "message_post", [channel], body=text, message_type="comment",
                       subtype_xmlid="mail.mt_comment")

    open_action(driver, "contacts.action_contacts")
    write("Hello")
    app.work_at -= 60
    text = driver.send("IDLE", "IDLE")
    assert app.work["chats"][channel][1] == before["chats"].get(channel, ("", 0))[1] + 1
    assert "nieuw" in text.split("\n")[0] and "Zz Colleague" in app.status and driver.term.bells == 1
    driver.send("^D", "=Colleague", "ENTER", "IDLE")
    assert isinstance(app.screen, ChatScreen)
    write("Second")
    assert "Second" in driver.send("IDLE", "IDLE")  # an open conversation updates itself
    assert "Antwoord aan Zz Colleague" not in driver.send("F9", "ENTER", "=An answer", "ENTER")
    text = driver.send("IDLE")
    assert "> Zz Colleague: Second" in text and "An answer" in text
    parent = session.call("mail.message", "search_read", [["model", "=", "discuss.channel"], ["res_id", "=", channel]],
                          ["parent_id"], limit=1)[0]["parent_id"]
    assert parent and app.screen.messages[1]["id"] == parent[0]
    driver.send("DOWN", "F9")
    assert app.screen.message["id"] == parent[0]
    driver.send("F12", "F12", "IDLE")
    assert channel not in app.work["chats"]


def test_no_answer_while_waiting(driver):
    """Looking for news must never disturb the user."""
    driver.send("IDLE")
    old, app = driver.app.work, driver.app
    app.work_at -= 60
    url, app.session.url = app.session.url, "http://127.0.0.1:1"
    try:
        driver.send("IDLE")
    finally:
        app.session.url = url
    assert app.work == old and not driver.app.status


def test_open_activities(driver, session, partners):
    driver.send("IDLE")
    kind = session.call("mail.activity.type", "search", [], limit=1)[0]
    model = session.call("ir.model", "search", [["model", "=", "res.partner"]])[0]
    session.call("mail.activity", "create", [{"res_model_id": model, "res_id": partners[1], "activity_type_id": kind,
                                              "date_deadline": "2020-01-01", "user_id": session.uid}])
    text = driver.send("F5", "IDLE", "IDLE")
    assert "te laat" in text and "F10" in text
    group = next(g for g in driver.app.work["activities"] if g["model"] == "res.partner")
    driver.send("F10", f"={group['name']}:", "ENTER", "IDLE")
    assert partners[1] in [row.data["id"] for row in driver.app.screen.rows]


def test_list_refreshes_itself(driver, session, partners):
    screen = partner_list(driver, partners)
    driver.send("DOWN", "R", "=30 sec", "ENTER")
    assert screen.every == 30 and screen.fetched_at in driver.send("IDLE").split("\n")[1]
    current = screen.current.data["id"]
    first = next(i for i in partners if i != current)
    session.call("res.partner", "write", [first], {"name": "Aa test"})
    driver.send("IDLE")
    assert "Aa test" not in driver.send("IDLE")  # not yet
    screen.fetched -= 60
    text = driver.send("IDLE", "IDLE")
    assert "Aa test" in text and screen.current.data["id"] == current
    screen.fetched -= 60
    rows, url = len(screen.rows), session.url
    session.url = "http://127.0.0.1:1"
    try:
        assert "Aa test" in driver.send("IDLE", "IDLE") and len(screen.rows) == rows  # the old data stay
    finally:
        session.url = url
    driver.send("R", "=uit", "ENTER")
    assert screen.every == 0


@pytest.mark.parametrize("xmlid", ["account.action_account_invoice_report_all", "calendar.action_calendar_event"])
def test_reports_and_calendar_refresh_themselves(driver, xmlid):
    screen = open_action(driver, xmlid)
    driver.send("R", "=10 sec", "ENTER")
    screen.fetched -= 60
    before = screen.fetched
    driver.send("IDLE", "IDLE")
    assert screen.every == 10 and screen.fetched > before


def test_calendar_list_keeps_cursor_when_refreshed(driver):
    screen = open_action(driver, "calendar.action_calendar_event")
    driver.send("L", "W", "HOME", "DOWN", "DOWN", "DOWN")
    index = screen.index
    assert index and driver.send("F5") and screen.index == index


def test_turn_on_two_factor_authentication(session, tmp_path):
    import base64, hashlib, hmac, struct, time
    from harness import Driver
    from odooterm.rpc import Session
    login = f"factor{time.time_ns()}@example.com"
    user = session.call("res.users", "create", [{"name": "Zz factor", "login": login, "password": "secret-word-1"}])[0]
    try:
        own = Session(session.url, session.db)
        own.login(login, "secret-word-1")
        driver = Driver(own, tmp_path)
        driver.auto_escape = True
        driver.do(lambda: driver.app.run_system("prefs"))
        screen, button = driver.app.screen, None
        while button is None:
            driver.send("PGDN")
            button = next((cell.item for cell in screen.cells if cell.kind == "button" and
                           cell.item.node.get("name") == "action_totp_enable_wizard"), None)
        screen.focus = button
        driver.send("ENTER")
        assert "secret-word-1" not in driver.send("=secret-word-1")  # also not while typing
        driver.send("ENTER", "F2")
        key = driver.app.screen.record.data["secret"]
        assert "▄▄▄▄▄▄▄" in driver.shown[-1] and key[:14] in driver.shown[-1]
        moment = struct.pack(">Q", int(time.time()) // 30)
        digest = hmac.new(base64.b32decode(key.replace(" ", "")), moment, hashlib.sha1).digest()
        number = struct.unpack_from(">I", digest, digest[-1] & 15)[0] & 0x7FFFFFFF
        driver.send(f"={number % 10 ** 6:06d}", "ENTER", "F2")
        assert session.call("res.users", "read", [user], ["totp_enabled"])[0]["totp_enabled"]
    finally:
        session.call("res.users", "unlink", [user])


def test_login_again_with_second_factor(driver, session, monkeypatch):
    from odooterm.rpc import SessionExpired, TotpRequired
    codes = []

    def login(user, password):
        raise TotpRequired("code")
    monkeypatch.setattr(session, "login", login)
    monkeypatch.setattr(session, "submit_totp", codes.append)

    def expired():
        raise SessionExpired("expired")
    monkeypatch.setattr(driver.app.screen, "handle", lambda key: expired())
    assert "Weer aangemeld" in driver.send("x", "=secret", "ENTER", "=123456", "ENTER")
    assert codes == ["123456"]


def test_unsent_message_is_kept(driver, partners):
    from odooterm.ui.chatter import ChatterScreen
    driver.app.push(ChatterScreen(driver.app, "res.partner", partners[0], "Test"))
    driver.send("F7", "=half a letter", "F2", "ESC")  # goes back at the question whether to send it
    assert "half a letter" in driver.send("F6", "F2")  # the same text, now as a note
    assert driver.app.screen.unsent == ""


def test_formatting_of_a_note_stays(driver, session, partners):
    source = '<p>one <b>bold</b><br>two</p><table><tbody><tr><td>cell</td></tr></tbody></table><hr><ul><li>a</li></ul>'
    session.call("res.partner", "write", [partners[0]], {"comment": source})
    driver.do(lambda: driver.app.actions.run({"type": "ir.actions.act_window", "res_model": "res.partner", "res_id": partners[0],
                                              "views": [[False, "form"]]}))
    screen = driver.app.screen
    screen.pages = {id(item): next((i for i, page in enumerate(item.pages) if page.name == "internal_notes"), 0)
                    for item in screen.form.items if hasattr(item, "pages")}
    driver.send("IDLE")
    focus(driver, "comment")
    driver.auto_escape = True
    driver.send("ENTER", "END", "=er", "DOWN", "DOWN", "DOWN", "=x", "DOWN", "END", "ENTER", "=b", "ENTER", "ENTER", "=**end**", "F2", "F2")
    assert not screen.record.dirty
    text = session.call("res.partner", "read", [partners[0]], ["comment"])[0]["comment"]
    assert "one <b>bolder</b><br>two</p>" in text.replace("<br/>", "<br>") and "<td>cell</td>" in text
    assert text.replace("<hr/>", "<hr>").endswith("<hr><ul><li>a</li><li>b</li></ul><p><strong>end</strong></p>")


def test_find_records(driver, session, partners):
    name = session.call("res.partner", "read", [partners[0]], ["name"])[0]["name"]
    driver.auto_escape = True
    driver.send("^G", f"={name}", *["IDLE"] * 25)
    assert driver.shown[-1].count(name) > 1  # in the search line and as a result
    driver.auto_escape = False
    driver.send("^G", f"={name}", *["IDLE"] * 25, "ENTER")
    assert driver.app.screen.model == "res.partner" and driver.app.screen.record.id == partners[0]
    order = session.call("sale.order", "create", [{"partner_id": partners[0]}])[0]
    number = session.call("sale.order", "read", [order], ["name"])[0]["name"]
    driver.send("^G", f"={number}", "ENTER", "ENTER")  # faster than the search
    assert driver.app.screen.model == "sale.order" and driver.app.screen.record.id == order
    driver.send("^G", "=verkoop offertes", "ENTER")  # menus go first
    assert type(driver.app.screen).__name__ in ("ListScreen", "KanbanScreen") and len(driver.app.stack) == 2
    driver.auto_escape = True
    driver.send("^G", "=zzqqxx", "ENTER", "ENTER")
    assert "Niets gevonden" in driver.shown[-1]
    session.call("sale.order", "unlink", [order])


def test_two_screens(driver, session, partners):
    open_action(driver, "contacts.action_contacts")
    driver.send("F6", "=Zz half typed", "TAB")
    form = driver.app.screen
    assert "2/2" in driver.send("^Z") and driver.app.screen is not form
    open_action(driver, "crm.crm_lost_reason_action")
    other = driver.app.screen
    assert "1/2" in driver.send("^Z") and driver.app.screen is form and form.record.data["name"] == "Zz half typed"
    driver.send("^Z")
    assert driver.app.screen is other
    driver.send("F12", "ESC")  # to the main menu, and that closes it
    assert len(driver.app.desks) == 1 and driver.app.screen is form


def test_three_screens_and_logging_out(driver):
    open_action(driver, "contacts.action_contacts")
    driver.send("^Z")
    driver.do(lambda: driver.app.run_system("desk"))
    assert len(driver.app.desks) == 3 and driver.app.desk == 2
    driver.send("^Z", "ENTER")  # the one before is ready to choose
    assert driver.app.desk == 1
    driver.send("^Z", "HOME", "ENTER", "F6", "=Zz unsaved", "TAB", "^Z", "END", "ENTER")
    assert driver.app.desk == 2
    driver.send("^Q", "ENTER", "ESC")  # there is something that is not saved yet
    assert driver.app.session and driver.app.desk == 0 and driver.app.screen.record.data["name"] == "Zz unsaved"


def test_screens_wait_for_each_other(driver, session, partners):
    """A window that gives an answer to the screen below it cannot be left behind for another one of those."""
    from odooterm.ui.form import edit_record
    app, seen = driver.app, []

    def nested(partner, keys, then=None):
        driver.term.keys.extend(keys)
        edit_record(app, "res.partner", partner, {}, "Zz")
        seen.append(app.desk)
    opened = []
    original = app.new_desk

    def new_desk():
        original()
        opened.append(app.desk)
    app.new_desk = new_desk
    driver.do(lambda: nested(partners[0], ["^Z", "^Z", "^Z", "^Z", "F12"]))
    assert opened == [1] and seen == [0] and not app.waiting
    driver.do(lambda: (app.show_desk(1), app.waiting.append((app.stack[0], app.desks[0])), app.waiting.append((app.stack[0], app.desks[1]))))
    assert not app.show_desk(0) and "Sluit eerst" in app.status and app.desk == 1
    app.waiting.clear()


def test_attach_answer_edit_and_delete(driver, session, partners, tmp_path):
    from odooterm.ui.chatter import ChatterScreen
    first, second = tmp_path / "een brief.txt", tmp_path / "twee.txt"
    first.write_text("een")
    second.write_text("twee")
    driver.app.push(ChatterScreen(driver.app, "res.partner", partners[0], "Test"))
    read = lambda: session.call("mail.message", "search_read", [["model", "=", "res.partner"], ["res_id", "=", partners[0]],
                                                                 ["message_type", "=", "comment"]],
                                ["body", "attachment_ids", "partner_ids", "subtype_id"])
    # paths as a terminal types them for a file that is dropped on it
    text = driver.send("F6", "=Zie @", "=Marc Demo", "ENTER", "F6", f"='{first}'", "ENTER", "F6", "ENTER", f"=file://{second}",
                       "ENTER", "F2")
    assert "een brief.txt, twee.txt" in text and not driver.app.screen.files
    note = read()[0]
    names = session.call("ir.attachment", "search_read", [["res_model", "=", "res.partner"], ["res_id", "=", partners[0]]], ["name"])
    assert len(note["attachment_ids"]) == 2 and {row["name"] for row in names} == {"een brief.txt", "twee.txt"}
    text = driver.send("ENTER", "=wijz", "ENTER", "END", "=en meer", "F6", "=twee", "ENTER", "F2")
    changed = read()[0]
    assert "(bewerkt)" in text and "en meer" in changed["body"] and "data-oe-id" in changed["body"]
    assert len(changed["attachment_ids"]) == 1 and changed["partner_ids"] == note["partner_ids"]
    driver.send("ENTER", "=beantw", "ENTER", "=mijn antwoord", "F2")
    answer = read()[0]
    assert "mijn antwoord" in answer["body"] and answer["subtype_id"] == note["subtype_id"]  # a note gets a note
    driver.send("DOWN", "ENTER", "=verwijd", "ENTER", "RIGHT", "ENTER")
    assert driver.app.screen.message["id"] == note["id"] and driver.app.screen.message["empty"]
    assert not read()[1]["attachment_ids"] and "Zie" not in read()[1]["body"]
    items = driver.send("ENTER")
    assert "Wijzigen" not in items


def test_answer_mentions_the_author(driver, session, partners, colleague):
    from odooterm.ui.chatter import ChatterScreen
    colleague.jsonrpc("/mail/message/post", {"thread_model": "res.partner", "thread_id": partners[0], "context": {}, "post_data": {
        "body": "<p>Can you call?</p>", "message_type": "comment", "subtype_xmlid": "mail.mt_note"}})
    driver.app.push(ChatterScreen(driver.app, "res.partner", partners[0], "Test"))
    driver.send("ENTER", "ENTER", "=done", "F2")
    message = driver.app.screen.messages[0]
    assert message["text"] == "@Zz Colleague done"
    assert session.call("mail.message", "read", [message["id"]], ["partner_ids"])[0]["partner_ids"] == [colleague.info["partner_id"]]


def test_long_message_scrolls(driver, session, partners):
    from odooterm.ui.chatter import ChatterScreen
    for text in ("oud", "<br/>".join(f"regel {n}" for n in range(40)), "nieuw"):
        session.jsonrpc("/mail/message/post", {"thread_model": "res.partner", "thread_id": partners[0], "context": session.context,
                                               "post_data": {"body": f"<p>{text}</p>", "message_type": "comment",
                                                             "subtype_xmlid": "mail.mt_note"}})
    driver.app.push(ChatterScreen(driver.app, "res.partner", partners[0], "Test"))
    screen = driver.app.screen
    driver.send("IDLE")
    driver.send("DOWN")
    assert screen.index == 1 and "regel 39" not in driver.send("DOWN") and screen.index == 1
    text = driver.send(*["DOWN"] * 40)
    assert "oud" in text and screen.index > 1
    driver.send(*["UP"] * 60)
    assert screen.index == 0 and screen.top == 0
    driver.send(*["PGDN"] * 6)
    assert screen.index == len(screen.messages) - 1


def test_search_panel(driver, session):
    screen = open_action(driver, "account.action_account_form")
    driver.send("IDLE")
    assert not screen.side and "P" in dict(screen.keys())
    text = driver.send("P")
    assert screen.on_panel and "(*)" in text and "│" in text
    total = screen.total
    driver.send("DOWN", " ")
    assert screen.total == total  # space only selects
    driver.send("ENTER")
    assert not screen.on_panel and 0 < screen.total < total
    driver.term.resize(130, 30)
    assert "(*)" in driver.send("IDLE")  # room enough to show it always


def test_export_of_linked_fields_and_templates(driver, session, partners, tmp_path):
    session.call("ir.exports", "unlink", session.call("ir.exports", "search", [["name", "=", "Testsjabloon"]]))
    country = session.call("res.country", "search", [["code", "=", "NL"]])
    session.call("res.partner", "write", partners, {"country_id": country[0]})
    screen = open_action(driver, "contacts.action_contacts")
    screen.marked = dict.fromkeys(partners[:2])
    target = tmp_path / "uit.csv"
    driver.send("^E", "=land", "RIGHT", "DOWN", " ", "F4", "=bewaren", "ENTER", "=Testsjabloon", "ENTER",
                "F6", "ENTER", "^U", f"={target}", "ENTER")
    assert len(target.read_text(encoding="utf-8-sig").splitlines()) == 3  # the heading and the two marked lines
    saved = session.call("ir.exports", "search_read", [["name", "=", "Testsjabloon"]], ["export_fields"])
    assert len(saved) == 1 and saved[0]["export_fields"]
    session.call("ir.exports", "unlink", [saved[0]["id"]])
    target = tmp_path / "uit.xlsx"
    driver.send("^E", "F6", "ENTER", "^U", f"={target}", "ENTER")
    assert target.read_bytes().startswith(b"PK")


def test_mention_someone(driver, session, partners):
    from odooterm.ui.chatter import ChatterScreen
    driver.app.push(ChatterScreen(driver.app, "res.partner", partners[0], "Test"))
    driver.send("F6", "=Hallo @", "=Marc Demo", "ENTER", "=kijk naar a@b.nl", "F2")
    message = session.call("mail.message", "search_read", [["model", "=", "res.partner"], ["res_id", "=", partners[0]],
                                                           ["message_type", "=", "comment"]], ["body", "partner_ids"], limit=1)[0]
    name = session.call("res.partner", "read", message["partner_ids"], ["name"])
    assert [row["name"] for row in name] == ["Marc Demo"] and "@Marc Demo</a> kijk naar a@b.nl" in message["body"]


def test_order_of_lines(driver, session):
    screen = open_action(driver, "crm.crm_stage_action")
    driver.send("IDLE")
    before = [row.data["id"] for row in screen.rows]
    driver.send("^V")
    assert [row.data["id"] for row in screen.rows] == [before[1], before[0], *before[2:]] and screen.index == 1
    assert not driver.app.status
    driver.send("^P")
    assert [row.data["id"] for row in screen.rows] == before and screen.index == 0
    screen = open_action(driver, "contacts.action_contacts")
    assert "niet" in driver.send("IDLE", "^V") and not screen.can_order


def test_kanban_order_and_bar(driver, session):
    screen = open_action(driver, "project.action_view_all_task")
    driver.do(lambda: driver.app.actions.switch(screen, "kanban"))
    screen = driver.app.screen
    text = driver.send("IDLE")
    assert screen.bar_field == "state" and "░" in text
    ids = [row.data["id"] for row in screen.rows[:2]]
    driver.send("^V")
    assert [row.data["id"] for row in screen.rows[:2]] == ids[::-1] and screen.index == 1
    driver.send("^P")
    assert [row.data["id"] for row in screen.rows[:2]] == ids and screen.index == 0


def test_activity_overview(driver, session, board):
    lead = board[2]
    kind = session.call("mail.activity.type", "search_read", [["res_model", "=", False]], ["name"], limit=1)[0]
    values = {"res_model_id": session.call("ir.model", "search", [["model", "=", "crm.lead"]])[0], "res_id": lead,
              "activity_type_id": kind["id"], "date_deadline": "2020-01-02"}
    session.call("mail.activity", "create", [values, {**values, "date_deadline": "2090-01-02"}])
    driver.send("F11", "=activiteiten", "ENTER")
    screen = driver.app.screen
    assert type(screen).__name__ == "ActivityScreen" and [row["id"] for row in screen.rows] == [lead]
    text = driver.send("RIGHT")
    assert "(2)" in text and "█" in text and "▒" in text
    driver.send("ENTER", "ENTER", "=afronden", "ENTER", "ENTER")
    driver.send("F12")
    assert "(2)" not in driver.send("IDLE") and "2090" in driver.send("IDLE")
    driver.send("F8")
    assert driver.app.screen.record.data["activity_type_id"]["id"] == kind["id"]


def test_translate_and_default_value(driver, session):
    from odooterm.ui.form import FormScreen
    stage = session.call("crm.stage", "create", {"name": "Proeffase", "sequence": 999})
    languages = session.call("res.lang", "get_installed")
    try:
        driver.app.push(FormScreen(driver.app, "crm.stage", stage))
        driver.send("IDLE")
        form = driver.app.screen
        form.focus = next(c.item for c in form.cells if c.kind == "field" and c.item.info.name == "name")
        if len(languages) > 1:
            driver.send("F9", "=vertalen", "ENTER", "=english", "ENTER", "^U", "=Trial stage", "ENTER", "ESC")
            terms = session.call("crm.stage", "get_field_translations", [stage], "name")[0]
            assert {t["lang"]: t["value"] for t in terms}["en_US"] == "Trial stage"
        find = lambda: session.call("ir.default", "search_read", [["field_id.model", "=", "crm.stage"], ["field_id.name", "=", "name"]],
                                    ["json_value", "user_id"])
        driver.send("F9", "=standaardw", "ENTER", "=alleen", "ENTER")
        assert [row["user_id"][0] for row in find()] == [session.uid]
        driver.send("F9", "=standaardw", "ENTER", "=wissen", "ENTER")
        assert not find()
    finally:
        session.call("crm.stage", "unlink", [stage])


def test_change_cells_in_the_list(driver, session, partners):
    session.call("res.partner", "write", partners, {"name": "Celtest"})
    screen = open_action(driver, "contacts.action_contacts")
    driver.send("F7", "=Celtest", "ENTER")
    first, second = (row.data["id"] for row in screen.rows[:2])
    read = lambda field: [row[field] for row in session.call("res.partner", "read", [first, second], [field])]
    driver.send("e")
    names = [column.name for column in screen.visible_columns()]
    screen.editor.column = names.index("email")
    assert "a@example.com" in driver.send("=a@example.com") and not read("email")[0]
    driver.send("ENTER")
    assert screen.editor.column > names.index("email") and not read("email")[0]  # not saved while on the line
    screen.editor.column = names.index("phone")
    driver.send("DOWN")
    assert read("email") == ["a@example.com", False] and screen.index == 1
    driver.send("=0612", "ESC", "ESC")  # forget the typed text, then stop
    assert screen.editor is None and read("phone") == [False, False]
    driver.send("e", "=weg@example.com", "ENTER", "ESC", "RIGHT", "ENTER")  # changed, forget it
    assert screen.editor and not read("email")[1]
    screen.editor.column = names.index("email")
    driver.send("=blijft@example.com", "F5")  # another command comes after saving
    assert read("email")[1] == "blijft@example.com" and screen.editor is None
    driver.send("e", "=vraag@example.com", "UP")
    screen.editor.column = names.index("phone")
    driver.send("=0699")
    driver.app.term.keys.extend(["ENTER"])  # closing the list asks what to do; the first choice saves
    driver.do(driver.app.home)
    assert "0699" in read("phone")[0] and driver.app.screen is not screen


def test_new_lines_in_the_list(driver, session):
    screen = open_action(driver, "crm.crm_lost_reason_action")
    driver.send("e", "F6", "=Celreden een", "ENTER", "=Celreden twee", "ENTER", "ESC")
    ids = session.call("crm.lost.reason", "search", [["name", "like", "Celreden"]])
    count = session.call("crm.lost.reason", "search_count", [])
    session.call("crm.lost.reason", "unlink", ids)
    assert len(ids) == 2 and screen.editor is None and screen.total == count == len(screen.rows)


def test_list_that_cannot_be_changed(driver):
    screen = open_action(driver, "sale.action_orders")
    if not screen.can_edit_cells:
        assert "niet direct" in driver.send("e") and "E" not in dict(screen.keys())


def test_import_with_a_trial(driver, session, tmp_path):
    source = tmp_path / "relaties.csv"
    source.write_text("Naam;Land;Labels;Extra\nProefimport 1;Nederland;Proeflabel;x\nProefimport 2;Nergensland;Proeflabel;y\n",
                      encoding="utf-8")
    open_action(driver, "contacts.action_contacts")
    count = lambda: session.call("res.partner", "search_count", [["name", "like", "Proefimport"]])
    driver.send("F9", "=import", "ENTER", f"={source}", "ENTER")
    screen = driver.app.screen
    if screen.columns[0].path != "name":  # the names of the fields are in another language
        for column, path in zip(screen.columns, ("name", "country_id", "category_id", "")):
            column.path = path
    assert screen.lines == 2
    text = driver.send("F2")
    assert "Regel 3" in text and "Nergensland" in " ".join(screen.messages) and not count()
    driver.send("DOWN", "DEL", "DOWN", "n", "F2", "RIGHT", "ENTER")
    assert driver.app.screen is not screen and "2 records" in driver.app.status and count() == 2
    session.call("res.partner", "unlink", session.call("res.partner", "search", [["name", "like", "Proefimport"]]))
    session.call("res.partner.category", "unlink", session.call("res.partner.category", "search", [["name", "=", "Proeflabel"]]))


def test_import_of_an_exported_excel_file(driver, session, partners, tmp_path):
    screen = open_action(driver, "contacts.action_contacts")
    screen.marked = dict.fromkeys(partners[:2])
    target = tmp_path / "terug.xlsx"
    driver.app.export_format = "xlsx"
    driver.send("^E", "F8", "ENTER", "^U", f"={target}", "ENTER", "F9", "=import", "ENTER", f"={target}", "ENTER", "t")
    assert driver.app.screen.lines == 2 and driver.app.screen.verdict[1] == "good"


@pytest.fixture
def scanned(session):
    """Two products with a barcode."""
    stamp = str(dt.datetime.now().timestamp()).replace(".", "")[-9:].zfill(9)
    codes = [f"29{stamp}{number}{number}" for number in (1, 2)]
    ids = [session.call("product.product", "create", {"name": f"Scan {code}", "barcode": code, "is_storable": True}) for code in codes]
    yield codes, ids
    session.call("product.product", "write", ids, {"barcode": False, "active": False})


def test_scan_products_on_an_order(driver, session, scanned):
    from odooterm.ui.form import FormScreen
    codes, ids = scanned
    partner = session.call("res.partner", "search", [["is_company", "=", True]], limit=1)[0]
    order = session.call("sale.order", "create", {"partner_id": partner})
    driver.app.push(FormScreen(driver.app, "sale.order", order))
    driver.send("IDLE")
    driver.shown.clear()
    driver.send("^X", f"={codes[0]}", "ENTER", f"={codes[1]}", "TAB", f"=(01)0{codes[0]}(10)LOT", "ENTER", "=bestaatniet", "ENTER", "ESC", "F2")
    lines = session.call("sale.order.line", "search_read", [["order_id", "=", order]], ["product_id", "product_uom_qty"])
    assert {line["product_id"][0]: line["product_uom_qty"] for line in lines} == {ids[0]: 2, ids[1]: 1}
    session.call("sale.order", "unlink", [order])


def test_scan_a_receipt(driver, session, scanned):
    codes, ids = scanned
    kind = session.call("stock.picking.type", "search_read", [["code", "=", "incoming"]], ["default_location_dest_id"], limit=1)[0]
    places = {"location_id": session.call("stock.location", "search", [["usage", "=", "supplier"]], limit=1)[0],
              "location_dest_id": kind["default_location_dest_id"][0]}
    move = {"product_id": ids[0], "product_uom_qty": 5, **places, **({"name": "Scan"} if session.major < 19 else {})}
    receipt = session.call("stock.picking", "create", {"picking_type_id": kind["id"], **places, "move_ids": [[0, 0, move]]})
    session.call("stock.picking", "action_confirm", [receipt])
    driver.send("^X", f"={session.call('stock.picking', 'read', [receipt], ['name'])[0]['name']}", "ENTER")
    assert driver.app.screen.model == "stock.picking" and driver.app.screen.record.id == receipt
    driver.send("IDLE")
    # the second product was not expected, so there is a question first
    driver.send("^X", f"={codes[0]}", "ENTER", f"={codes[0]}", "ENTER", f"={codes[1]}", "ENTER", "ENTER", "ESC", "F2")
    moves = session.call("stock.move", "search_read", [["picking_id", "=", receipt]], ["product_id", "quantity", "picked"])
    assert [(m["product_id"][0], m["quantity"], m["picked"]) for m in moves] == [(ids[0], 2, True)]
    session.call("stock.picking", "action_cancel", [receipt])


def test_scan_opens_a_product(driver, scanned):
    codes, ids = scanned
    driver.send("^X", f"={codes[1]}", "ENTER")
    assert driver.app.screen.model == "product.product" and driver.app.screen.record.id == ids[1]


def test_forms_of_a_barcode():
    from odooterm.ui.scanner import variants
    assert "5412345000013" in variants("(01)05412345000013(10)LOT") and "5412345000013" in variants("]C10105412345000013")
    assert "012345678905" in variants("0012345678905") and "0012345678905" in variants("012345678905")
    assert variants("wh/in/1") == ["wh/in/1", "WH/IN/1"]


def test_several_measures_in_a_pivot(driver, tmp_path):
    screen = open_action(driver, "sale.action_order_report_all")
    if screen.mode != "pivot":
        driver.send("g")
    screen.measures, screen.cols_by = ["price_total"], []
    driver.send("m", "HOME", " ", "ENTER")  # count is the first in the list
    assert screen.measures == ["price_total", "__count"]
    total = screen.table[-1][2]["values"]
    assert set(total) == {("__total", "price_total"), ("__total", "__count")} and total["__total", "__count"] > 0
    screen.cols_by = ["state"]
    driver.do(screen.reload)
    for size in ((110, 30), (80, 24), (50, 16)):
        driver.term.resize(*size)
        assert "Aantal" in driver.send("RIGHT", "RIGHT", "RIGHT", "LEFT", "LEFT", "LEFT")
    figures = len(screen.headers) * 2
    assert len(screen._figures()) == figures and all(len(row) == figures + 1 for row in screen._rows(screen._format))
    assert screen._settings()["pivot_measures"] == ["price_total", "__count"]
    driver.send("g")
    assert screen.measure == "price_total" and "Meetwaarde" in dict(map(reversed, screen.keys()))
    driver.send("m", "HOME", "ENTER")
    assert screen.measure == "__count"


def test_columns_of_a_board(driver, session):
    screen = open_action(driver, "crm.crm_lead_action_pipeline")
    driver.send("IDLE")
    before = [lane.key for lane in screen.lanes]
    driver.send("c", "ENTER", "=Kolomtest", "ENTER")
    stage = session.call("crm.stage", "search", [["name", "=", "Kolomtest"]])
    try:
        assert [lane.key for lane in screen.lanes] == [*before, str(stage[0])] and screen.lanes[screen.lane].label == "Kolomtest"
        driver.send("c", "=links", "ENTER")
        assert [lane.key for lane in screen.lanes] == [*before[:-1], str(stage[0]), before[-1]]
        assert screen.lanes[screen.lane].label == "Kolomtest"  # the cursor goes along
        driver.send("c", "=rechts", "ENTER", "c", "=inklappen", "ENTER")
        assert screen.lanes[-1].folded and [lane.key for lane in screen.lanes][:-1] == before
        driver.send("c", "=wijzigen", "ENTER")
        assert driver.app.screen.model == "crm.stage" and driver.app.screen.record.id == stage[0]
        driver.send("ESC")
        driver.send("c", "=verwijderen", "ENTER", "RIGHT", "ENTER")
        assert [lane.key for lane in screen.lanes] == before and not session.call("crm.stage", "search", [["id", "=", stage[0]]])
    finally:
        session.call("crm.stage", "unlink", session.call("crm.stage", "search", [["name", "=", "Kolomtest"]]))
    screen.search.group_by = ["user_id"]  # colleagues are not made or deleted here
    driver.do(screen.reload)
    text = driver.send("c")
    assert "Nieuwe kolom" not in text and "Verwijderen" not in text


def test_columns_of_a_project(driver, session):
    stages = [session.call("project.task.type", "create", [{"name": name, "sequence": i}])[0] for i, name in enumerate(("Zz een", "Zz twee"))]
    project = session.call("project.project", "create", [{"name": "Zz bord", "type_ids": [[6, 0, stages]]}])[0]
    driver.do(lambda: driver.app.actions.run("project.act_project_project_2_project_task_all", {
        "active_id": project, "active_ids": [project], "active_model": "project.project"}))
    driver.send("IDLE")
    screen = driver.app.screen
    names = lambda: [lane.label for lane in screen.lanes]
    try:
        assert names() == ["Zz een", "Zz twee"]  # also without tasks
        driver.send("c", "ENTER", "=Zz drie", "ENTER")
        assert names() == ["Zz een", "Zz twee", "Zz drie"]
        text = driver.send("c", "=verwijderen", "ENTER", "IDLE")  # Odoo has its own window for this
        assert driver.app.screen is not screen and "[ ? ]" not in text
        driver.send("F2", "IDLE")
        assert driver.app.screen is screen and names() == ["Zz een", "Zz twee"]
    finally:
        session.call("project.project", "unlink", [project])
        session.call("project.task.type", "unlink", session.call("project.task.type", "search", [["name", "like", "Zz "]]))


def test_copy_to_the_clipboard(driver, session, partners, tmp_path, monkeypatch):
    session.call("res.partner", "write", partners, {"name": "Klembord"})
    screen = open_action(driver, "contacts.action_contacts")
    driver.send("F7", "=Klembord", "ENTER", " ")
    name = screen._cells(screen.current, screen.visible_columns())[0]
    driver.send("^K", "ENTER")
    assert driver.term.copied == name and "klembord" in driver.app.status
    driver.send(" ", "^K", "=gemarkeerd", "ENTER")
    lines = driver.term.copied.splitlines()
    assert len(lines) == len(screen.marked) + 1 > 1 and len({line.count("\t") for line in lines}) == 1
    driver.send("^K", "=link", "ENTER")
    assert driver.term.copied == f"{session.url}/odoo/res.partner/{screen.current.data['id']}"
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "wl-copy").write_text(f"#!/bin/sh\ncat > {tmp_path}/copied\n")
    (folder / "wl-copy").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("WAYLAND_DISPLAY", "none")
    order = new_order(driver)
    driver.send("^K", "=link", "ENTER")
    assert (tmp_path / "copied").read_text() == f"{session.url}/odoo/sale.order/{order.id}" and "Gekopieerd" in driver.app.status


def test_terminal_without_a_clipboard(driver, monkeypatch):
    open_action(driver, "contacts.action_contacts")
    monkeypatch.setenv("TERM", "linux")
    driver.send("^K", "ENTER")
    assert "geen klembord" in driver.app.status and not hasattr(driver.term, "copied")


def test_pivot_keeps_customers_with_the_same_name_apart(driver, session):
    people = session.call("res.partner", "create", [{"name": "Zz Jan"}, {"name": "Zz Jan"}])
    leads = session.call("crm.lead", "create", [
        {"name": "Zz kans", "type": "opportunity", "partner_id": person, "expected_revenue": amount} for person, amount in zip(people, (100, 40))])
    try:
        driver.do(lambda: driver.app.actions.run({
            "type": "ir.actions.act_window", "res_model": "crm.lead", "name": "Zz", "views": [[False, "pivot"], [False, "list"]],
            "domain": [["id", "in", leads]], "context": {"pivot_measures": ["expected_revenue"], "pivot_row_groupby": ["partner_id"],
                                                         "pivot_column_groupby": []}}))
        screen = driver.app.screen
        driver.send("IDLE")
        figures = lambda: [entry["values"].get(("__total", "expected_revenue")) for _, _, entry in screen.table]
        assert sorted(figures()) == [40, 100, 140] and [label for _, label, _ in screen.table[:-1]] == ["Zz Jan"] * 2
        for index in range(2):
            screen.index = index
            amount = figures()[index]
            driver.send("ENTER", "IDLE")
            shown = session.call("crm.lead", "read", [row.data["id"] for row in driver.app.screen.rows], ["expected_revenue"])
            assert [row["expected_revenue"] for row in shown] == [amount]
            driver.send("F12")
        screen.rows_by, screen.cols_by = ["type"], ["partner_id"]
        driver.do(screen.reload)
        assert [screen._header(header) for header in screen.headers] == ["Zz Jan", "Zz Jan", "Totaal"]
        assert sorted(screen.table[0][2]["values"].values()) == [40, 100, 140]
    finally:
        session.call("crm.lead", "unlink", leads)
        session.call("res.partner", "unlink", people)


@pytest.fixture
def long_import(driver, session, tmp_path, monkeypatch):
    """A file of five lines, imported two at a time."""
    from odooterm.ui import importer
    monkeypatch.setattr(importer, "LIMIT", 2)
    source = tmp_path / "vijf.csv"
    source.write_text("name;ref\n" + "".join(f"Zz blok {n};{n}\n" for n in range(1, 6)), encoding="utf-8")
    open_action(driver, "contacts.action_contacts")
    driver.send("F9", "=import", "ENTER", f"={source}", "ENTER")
    screen = driver.app.screen
    for column, path in zip(screen.columns, ("name", "ref")):
        column.path = path
    screen.references = lambda: sorted(row["ref"] for row in session.call("res.partner", "search_read", [["name", "like", "Zz blok"]], ["ref"]))
    yield screen
    session.call("res.partner", "unlink", session.call("res.partner", "search", [["name", "like", "Zz blok"]]))


def test_import_goes_on_after_a_warning(driver, session, long_import, monkeypatch):
    call = session.call

    def warn(model, method, *args, **kwargs):
        answer = call(model, method, *args, **kwargs)
        if method == "execute_import":
            answer["messages"] = [{"type": "warning", "message": "Zomaar"}]
        return answer
    monkeypatch.setattr(session, "call", warn)
    driver.send("F2", "RIGHT", "ENTER")
    assert driver.app.screen is not long_import and long_import.references() == list("12345") and "5 records" in driver.app.status


def test_import_goes_on_where_it_stopped(driver, session, long_import, monkeypatch):
    call, broken = session.call, [True]

    def refuse(model, method, *args, **kwargs):
        if method == "execute_import" and not kwargs["dryrun"] and args[3]["skip"] == 2 and broken:
            broken.clear()
            return {"ids": False, "messages": [{"type": "error", "message": "Kapot"}]}
        return call(model, method, *args, **kwargs)
    monkeypatch.setattr(session, "call", refuse)
    text = driver.send("F2", "RIGHT", "ENTER")
    assert driver.app.screen is long_import and long_import.references() == ["1", "2"]
    assert "de eerste 2 zijn al" in text and "2 records zijn wel" in text
    driver.send("F2", "RIGHT", "ENTER")
    assert driver.app.screen is not long_import and long_import.references() == list("12345")


def test_import_keeps_the_fields_with_other_headings(driver, long_import):
    driver.send("HOME", "DEL", "F8", "ENTER")
    assert [column.path for column in long_import.columns] == ["", "ref"] and long_import.lines == 6


def test_button_on_a_line_after_saving(driver, session, monkeypatch):
    from odooterm.ui.form import LineScreen
    partner = session.call("res.partner", "search", [["is_company", "=", True]], limit=1)[0]
    order = session.call("sale.order", "create", {"partner_id": partner, "order_line": [
        [0, 0, {"display_type": "line_note", "name": f"Zz {n}", "sequence": 50 - n}] for n in range(3)]})
    from odooterm.ui.form import FormScreen
    driver.app.push(FormScreen(driver.app, "sale.order", order))
    driver.send("IDLE")
    screen, pressed = driver.app.screen, []
    monkeypatch.setattr(screen, "_execute", lambda node, model, ids, names: pressed.append(names["sequence"]))
    lines = screen.record.data["order_line"]
    lines.ensure()

    def press(line):
        driver.app.push(LineScreen(driver.app, screen, line, screen.record.snapshot()))
        driver.do(lambda: driver.app.screen.press(None))
    try:
        lines.records[0].set("name", "Zz gewijzigd", onchange=False)
        press(lines.records[0])
        assert pressed == [48]
        lines = screen.record.data["order_line"]
        lines.ensure()
        lines.new({})  # stays empty and is left out
        for number in range(2):
            new = lines.new({"default_display_type": "line_note"})
            new.set("name", f"Zz nieuw {number}", onchange=False)
            new.set("sequence", 5 - number, onchange=False)
        press(lines.records[-2])
        assert pressed == [48, 5]
    finally:
        session.call("sale.order", "unlink", [order])


def test_favourite_keeps_the_formula(driver, session):
    screen = open_action(driver, "sale.action_orders")
    state = screen.search
    mine = next(item for item in state.search.filters if "uid" in str(item.domain) and not item.date)
    dated = next(item for item in state.search.filters if item.date)
    try:
        for period in ("today", "week"):
            state.clear()
            state.toggle(mine)
            state.toggle_period(dated, period)
            domain = state.domain()
            driver.send("F7", "RIGHT", "RIGHT", "END", *["DOWN"] * len(state.favorites), "ENTER", f"=Zz {period}", "ENTER", "ENTER")
            saved = session.call("ir.filters", "search_read", [["name", "=", f"Zz {period}"]], ["domain"])[0]["domain"]
            assert "uid" in saved and "context_today()" in saved
            state.use_favorite(next(f for f in state.favorites if f["name"] == f"Zz {period}"))
            assert sorted(map(str, state.domain())) == sorted(map(str, domain))
    finally:
        session.call("ir.filters", "unlink", session.call("ir.filters", "search", [["name", "like", "Zz "]]))


def test_typed_text_does_not_disappear(driver, session):
    from odooterm.ui.dialogs import TextEditor
    answers = []
    driver.do(lambda: driver.term.keys.extend(["x", "ESC", "ENTER", "y", "F2"]) or answers.append(driver.app.dialog(TextEditor("T", ""))))
    assert answers == ["xy"]
    driver.do(lambda: driver.term.keys.extend(["x", "ESC", "RIGHT", "ENTER"]) or answers.append(driver.app.dialog(TextEditor("T", ""))))
    driver.do(lambda: driver.term.keys.extend(["ESC"]) or answers.append(driver.app.dialog(TextEditor("T", "oud"))))
    assert answers == ["xy", None, None]


def test_delete_shows_names_and_copy_follows_the_view(driver, session, partners):
    screen = partner_list(driver, partners)
    driver.shown.clear()
    driver.auto_escape = True
    driver.send("4", "4", "ENTER")
    assert "Zz test 0" in "".join(driver.shown) and "Zz test 1" in "".join(driver.shown) and "Zz test 2" not in driver.shown[-1].split("definitief")[1].split("└")[0]
    driver.auto_escape = False
    assert session.call("res.partner", "search_count", [["id", "in", partners]]) == 3
    screen.root.attrs["duplicate"] = "0"
    driver.send("HOME", "3", "ENTER")
    assert "niets kopiëren" in driver.app.status


def test_password_in_a_list(driver, partners, session):
    session.call("res.partner", "write", partners, {"ref": "geheim"})
    screen = partner_list(driver, partners)
    column = screen.visible_columns()[0]
    assert "Zz test 0" in screen._cell(screen.rows[0].data, column)
    column.node.attrs["password"] = "1"
    assert screen._cell(screen.rows[0].data, column) == "********"
    assert "Zz test 0" not in "".join(text for _, text in screen.copies() if "\t" in text)


def test_secret_in_a_widget_of_another_module(driver, session, partners):
    from odooterm import arch
    session.call("res.partner", "write", partners, {"ref": "oudgeheim"})
    view = session.call("ir.ui.view", "create", [{"name": "zz", "model": "res.partner", "type": "form", "arch":
                                                  '<form><field name="ref" widget="vault"/><field name="name"/></form>'}])[0]
    try:
        seen = []
        for widgets in (set(), {"vault"}):
            arch.hide_widgets(widgets)
            driver.do(lambda: driver.app.actions.run({"type": "ir.actions.act_window", "res_model": "res.partner", "res_id": partners[0],
                                                      "views": [[view, "form"]]}))
            seen.append(driver.send("IDLE") + str(driver.app.screen.copies()))
        assert "oudgeheim" in seen[0] and "oudgeheim" not in seen[1] and "********" in seen[1]
    finally:
        arch.hide_widgets(set())
        session.call("ir.ui.view", "unlink", [view])


def test_password_for_several_lines(driver, session, partners):
    session.call("res.partner", "write", partners[:1], {"email": "oudgeheim"})
    screen = partner_list(driver, partners)
    column = next(column for column in screen.columns if column.name == "email")
    column.node.attrs["password"] = screen.fields["email"].node.attrs["password"] = "1"
    end, frames = driver.term.end, []
    driver.term.end = lambda: frames.append(driver.term.text) or end()
    driver.send("A", "F2", f"={column.label}", "ENTER", "=nieuwgeheim", "ENTER", "RIGHT", "ENTER")
    assert {row["email"] for row in session.call("res.partner", "read", partners, ["email"])} == {"nieuwgeheim"}
    seen = "\n".join(frames)
    assert "geheim" not in seen and "***********" in seen


def test_scanner_after_an_error(driver, session, scanned, monkeypatch):
    from odooterm.rpc import ServerError
    from odooterm.ui.scanner import Scanner
    codes, ids = scanned
    scanner, call = Scanner(driver.app), session.call
    monkeypatch.setattr(session, "call", lambda *args, **kwargs: (_ for _ in ()).throw(ServerError("busy", "psycopg2.OperationalError")))
    with pytest.raises(ServerError):
        scanner.products(codes[0])
    monkeypatch.setattr(session, "call", call)
    assert [product.id for product in scanner.products(codes[0])] == [ids[0]]


def test_calendar_tells_what_is_missing(driver, session, monkeypatch):
    from odooterm.ui import agenda
    monkeypatch.setattr(agenda, "LIMIT", 1)
    events = session.call("calendar.event", "create", [
        {"name": f"Zz afspraak {n}", "start": "2031-03-05 10:00:00", "stop": "2031-03-05 11:00:00"} for n in range(3)])
    try:
        screen = open_action(driver, "calendar.action_calendar_event")
        screen.day = dt.date(2031, 3, 5)
        driver.do(screen.reload)
        assert "2 niet getoond" in driver.send("IDLE")
    finally:
        session.call("calendar.event", "unlink", events)


def test_endless_actions_are_reported(driver, session, monkeypatch):
    monkeypatch.setattr(session, "run_action", lambda *args: {"type": "ir.actions.server", "id": 1})
    driver.do(lambda: driver.app.actions.run({"type": "ir.actions.server", "id": 1}))
    assert "vervolgacties" in driver.app.status


@pytest.fixture
def sleeper(driver, monkeypatch):
    """The keys LATE and SLEPT stand for an hour without a key, and for one that comes after the computer was asleep."""
    from odooterm.ui import app
    now, read, frames = [1000.0], driver.term.key, []
    monkeypatch.setattr(app, "clock", lambda: now[0])

    def key(timeout=-1):
        frames.append(driver.term.text)
        found = read(timeout)
        if found in ("LATE", "SLEPT"):
            assert timeout > 0
            now[0] += 3600
            return "" if found == "LATE" else "F12"
        return found
    driver.term.key = key
    driver.app.config.lock_minutes = 15
    driver.app.typed_at = now[0]
    return driver, frames


@pytest.mark.parametrize("late", ["LATE", "SLEPT"])
def test_lock_keeps_what_was_typed(sleeper, session, partners, late):
    driver, frames = sleeper
    driver.do(lambda: driver.app.actions.run({"type": "ir.actions.act_window", "res_model": "res.partner", "res_id": partners[0],
                                              "views": [[False, "form"]]}))
    driver.app.screen.record.set("ref", "not saved")
    screen, companies, cookies = driver.app.screen, session.company_ids, {c.name: c.value for c in session.jar}
    text = driver.send("IDLE", late, "=wrong", "ENTER", "=admin", "ENTER", "IDLE")
    locked = [frame for frame in frames if "Vergrendeld" in frame]
    assert locked and not any("Zz test" in frame or "admin@" in frame or "wrong" in frame for frame in locked)
    assert "Aanmelden mislukt" in " ".join(locked[-1].split())
    assert driver.app.screen is screen and screen.record.data["ref"] == "not saved" and "Zz test" in text
    assert session.uid and session.company_ids == companies and {c.name: c.value for c in session.jar} != cookies


def test_lock_from_a_dialog(sleeper):
    driver, frames = sleeper
    text = driver.send("^G", "=sale", "LATE", "=admin", "ENTER")
    assert any("Vergrendeld" in frame for frame in frames) and "Vergrendeld" not in text and "sale" in text


def test_stop_while_locked(sleeper, session):
    driver, frames = sleeper
    driver.send("^G", "LATE", "ESC", "ENTER", "ESC", "RIGHT", "ENTER")  # the first time the answer is no
    assert not driver.app.running and not session.uid
    session.login("admin", "admin")


def test_keys_postpone_the_lock(sleeper, monkeypatch):
    driver, frames = sleeper
    driver.app.config.lock_minutes = 61
    driver.send("LATE", "DOWN", "LATE", "DOWN")
    assert not any("Vergrendeld" in frame for frame in frames)
    driver.send("LATE", "LATE")
    assert any("Vergrendeld" in frame for frame in frames)
