"""Changing formatted text: what is not touched has to stay as it was."""

import pytest

from odooterm.richtext import Document, Rich

NOTE = ('<h1>Head</h1><p style="color:red">one <strong>bold</strong> and <a href="x">link</a> &amp; more<br>two</p>'
        '<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul><table><tbody><tr><td>1</td><td><p>2</p></td></tr></tbody></table>'
        '<p><img src="q"> photo</p><hr><ul class="o_checklist"><li>x</li><li class="o_checked">y</li></ul>')
LIST = "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul><p>end</p>"
TABLE = '<table><tbody><tr><td>1</td><td><p>2</p></td></tr><tr><td>3</td><td></td></tr></tbody></table><p>after</p>'


def changed(source, work):
    document = Document(source)
    lines = list(document.lines)
    return document.html(work(lines) or lines)


def test_reading():
    assert [str(line) for line in Document(NOTE).lines] == [
        "Head", "one bold and link & more", "two", "- a", "  - b", "- c", "1", "2", "▣ photo", "─" * 20, "[ ] x", "[x] y"]
    assert Document("").lines == [""]


def test_nothing_changes_by_itself():
    assert changed(NOTE, lambda lines: None) == NOTE
    # also if every line is written again
    assert changed(NOTE, lambda lines: [line if line.locked else Rich(str(line), line.marks, line.leaf, line.soft) for line in lines]) == NOTE


def test_typing_keeps_the_formatting():
    def work(lines):
        lines[1] = lines[1].insert(6, "XX").insert(0, "now ")
        lines[2] = lines[2].insert(3, " **three** < 4")
    assert changed(NOTE, work).startswith(
        '<h1>Head</h1><p style="color:red">now one <strong>boXXld</strong> and <a href="x">link</a> &amp; more<br>'
        'two <strong>three</strong> &lt; 4</p><ul>')


def test_a_link_does_not_grow():
    source = '<p>see <a href="x">link</a></p>'
    assert changed(source, lambda lines: [lines[0].insert(8, "s")]) == '<p>see <a href="x">link</a>s</p>'
    assert changed(source, lambda lines: [lines[0].insert(6, "s")]) == '<p>see <a href="x">lisnk</a></p>'


def test_enter_and_join():
    assert changed('<p class="q">one <b>bold</b></p>', lambda lines: lines[0].split(6)) == \
        '<p class="q">one <b>bo</b></p><p class="q"><b>ld</b></p>'
    assert changed("<p>a</p><p><i>b</i></p>", lambda lines: [lines[0] + lines[1]]) == "<p>a<i>b</i></p>"


@pytest.mark.parametrize("place, new, expected", [
    (0, "- n", "<ul><li>a</li><li>n<ul><li>b</li></ul></li><li>c</li></ul><p>end</p>"),
    (1, "  - n", "<ul><li>a<ul><li>b</li><li>n</li></ul></li><li>c</li></ul><p>end</p>"),
    (1, "- n", "<ul><li>a<ul><li>b</li></ul></li><li>n</li><li>c</li></ul><p>end</p>"),
    (1, "n", "<ul><li>a<ul><li>b</li></ul></li></ul><p>n</p><ul><li>c</li></ul><p>end</p>"),
    (2, "  - n", "<ul><li>a<ul><li>b</li></ul></li><li>c<ul><li>n</li></ul></li></ul><p>end</p>"),
    (2, "1. n", "<ul><li>a<ul><li>b</li></ul></li><li>c</li></ul><ol><li>n</li></ol><p>end</p>"),
])
def test_new_line_in_a_list(place, new, expected):
    assert changed(LIST, lambda lines: lines.insert(place + 1, Rich(new))) == expected


def test_in_and_out_of_a_list():
    assert changed(LIST, lambda lines: [*lines[:3], Rich("- ") + lines[3]]).endswith("<li>c</li><li>end</li></ul>") 
    assert changed(LIST, lambda lines: [*lines[:2], lines[2][2:], lines[3]]).endswith("</ul><p>c</p><p>end</p>")
    assert changed("<p>- 5 degrees</p>", lambda lines: [lines[0].insert(3, ".0")]) == "<p>- 5.0 degrees</p>"


def test_enter_in_a_list():
    assert Rich("- one").split(5) == ["- one", "- "] and Rich("- ").split(2) == [""]
    assert Rich("  9. nine").split(9)[1] == "  10. " and Rich("[x] done").split(8)[1] == "[ ] "


def test_checklist():
    source = '<ul class="o_checklist"><li id="a">x</li><li class="o_checked">y</li></ul>'
    assert changed(source, lambda lines: [Rich("[x] x", (), lines[0].leaf), Rich("[ ] y", (), lines[1].leaf)]) == \
        '<ul class="o_checklist"><li class="o_checked" id="a">x</li><li>y</li></ul>'


def test_table_keeps_its_cells():
    assert changed(TABLE, lambda lines: lines[1:]).startswith("<table><tbody><tr><td></td><td><p>2</p></td></tr>")
    assert changed(TABLE, lambda lines: lines[2:]).startswith("<table><tbody><tr><td>3</td>")
    assert changed(TABLE, lambda lines: lines[3:]) == "<p>after</p>"
    assert "<td><ul><li>1</li></ul></td>" in changed(TABLE, lambda lines: [Rich("- ") + lines[0], *lines[1:]])


def test_mail_template():
    source = ("""<p>Dear <t t-out="object.name">Ann</t>,<br/><t t-if="a">one<br/>two</t><t t-else="">three</t><t t-out="b"/></p>""")
    lines = Document(source).lines
    assert lines == ["Dear Ann,", "one", "twothree▣"]
    assert changed(source, lambda lines: [lines[0].insert(4, "est"), *lines[1:]]) == source.replace("Dear", "Dearest")
    # a condition stays in one piece
    assert changed(source, lambda lines: [*lines[:2], *lines[2].split(1)]) == source.replace("two", "t<br>wo")


def test_new_text():
    lines = ["one", "- two", "  - three", "1. four", "", "**bold**  a < b"]
    assert Document("").html([Rich(line) for line in lines]) == (
        "<p>one</p><ul><li>two<ul><li>three</li></ul></li></ul><ol><li>four</li></ol><p><br></p>"
        "<p><strong>bold</strong> &nbsp;a &lt; b</p>")
    assert Document("<p>x</p>").html([Rich(" ")]) == ""
