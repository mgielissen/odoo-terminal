"""Editing formatted text line by line without losing the formatting.

``Document(html).lines`` are strings of which every character knows its formatting. The editor cuts and pastes those
strings, and ``Document.html(lines)`` puts them back in the original text. Whatever was not touched stays as it was,
to the letter: tables, images, colours, classes and everything else this program knows nothing about.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any, Iterator

BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "ul", "ol", "li", "table", "thead", "tbody", "tfoot",
          "tr", "td", "th", "caption", "section", "article", "header", "footer", "main", "aside", "figure", "figcaption",
          "address", "dl", "dt", "dd", "center", "details", "summary", "form", "fieldset"}
VOID = {"br", "hr", "img", "input", "wbr", "col", "area", "base", "embed", "link", "meta", "param", "source", "track"}
#: shown as one line that cannot be changed
CLOSED = {"hr", "pre", "video", "iframe", "svg", "style", "script", "object", "canvas", "audio", "select", "textarea"}
LISTS = ("ul", "ol")
STYLES = ("b", "strong", "i", "em", "u", "s", "del", "span", "font", "code", "mark", "small")
CELLS = ("td", "th")
OBJECT = "▣"  #: stands for an image or icon in the text
PREFIX = re.compile(r"( *)(- |\d{1,3}[.] |\[[ xX]?\] )")
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")


class Node:
    """An element, a piece of text, or a comment (``tag`` is empty for the last two)."""

    def __init__(self, tag: str = "", start: str = "", end: str = "") -> None:
        self.tag, self.start, self.end = tag, start, end
        self.children: list[Node] = []
        self.parent: Node | None = None

    def add(self, *nodes: "Node", at: int | None = None) -> None:
        at = len(self.children) if at is None else at
        self.children[at:at] = nodes
        for node in nodes:
            node.parent = self

    def after(self, node: "Node") -> None:
        """Put a node behind this one."""
        self.parent.add(node, at=self.place + 1)

    @property
    def place(self) -> int:
        return next(i for i, node in enumerate(self.parent.children) if node is self)

    def above(self, *tags: str) -> "Node | None":
        """The nearest element of this kind around this one."""
        node = self.parent
        while node is not None and node.tag not in tags:
            node = node.parent
        return node

    def attribute(self, name: str) -> str:
        found = re.search(rf"""\s{name}\s*=\s*("[^"]*"|'[^']*')""", self.start)
        return html.unescape(found[1][1:-1]) if found else ""

    def copy(self) -> "Node":
        """An empty element of the same kind; what has to be unique is left out."""
        return Node(self.tag, re.sub(r"""\s(id|data-last-history-steps)\s*=\s*("[^"]*"|'[^']*')""", "", self.start), self.end)

    @property
    def html(self) -> str:
        return self.start + "".join(child.html for child in self.children) + self.end


class Thing(Node):
    """Something in the text that is not text itself, such as an image, as one character."""

    def __init__(self, node: Node) -> None:
        super().__init__("", node.html)


def element(tag: str, extra: str = "") -> Node:
    return Node(tag, f"<{tag}{extra}>", f"</{tag}>")


class _Reader(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self.root = self.current = Node()
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, self.get_starttag_text() or f"<{tag}>")
        self.current.add(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.current.add(Node(tag, self.get_starttag_text() or f"<{tag}/>"))

    def handle_endtag(self, tag):
        node = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:  # an end without a start is left out, as a browser does
            for unclosed in self._until(node):
                unclosed.end = f"</{unclosed.tag}>"
            self.current = node.parent

    def _until(self, node: Node) -> Iterator[Node]:
        inner = self.current
        while inner is not node.parent:
            yield inner
            inner = inner.parent

    def close(self):
        super().close()
        for unclosed in list(self._until(self.root)) if self.current is not self.root else []:
            unclosed.end = f"</{unclosed.tag}>" if unclosed.tag else ""

    def _text(self, text: str) -> None:
        last = self.current.children[-1] if self.current.children else None
        if last is not None and not last.tag and not last.start.startswith("<!"):
            last.start += text
        else:
            self.current.add(Node("", text))

    def handle_data(self, data):
        self._text(data)

    def handle_entityref(self, name):
        self._text(f"&{name};")

    def handle_charref(self, name):
        self._text(f"&#{name};")

    def handle_comment(self, data):
        self.current.add(Node("", f"<!--{data}-->"))

    def handle_decl(self, decl):
        self.current.add(Node("", f"<!{decl}>"))

    def handle_pi(self, data):
        self.current.add(Node("", f"<!--?{data}-->"))


class Leaf:
    """A stretch of text without blocks in it: the contents of ``node``, or some of its children."""

    def __init__(self, node: Node, parts: list[Node], whole: bool) -> None:
        self.node, self.parts, self.whole = node, parts, whole
        self.prefix = ""
        self.lines: list[Rich] = []
        self.locked = False  #: cannot be changed here, only taken away
        self.literal = False  #: a paragraph that just happens to start with a dash
        self.untouched = False
        self.target: Leaf = self  #: where its text went
        self.content: list[Rich] = []  #: the new text

    @property
    def item(self) -> Node | None:
        """The list item the text belongs to."""
        return self.node if self.node.tag == "li" else self.node.above("li")

    @property
    def last(self) -> Node:
        """The node that others can follow."""
        return self.node if self.whole or not self.parts else self.parts[-1]


class Rich(str):
    """A line of text with, for every character, the elements around it (from the outside in)."""

    marks: tuple[tuple[Node, ...], ...]
    leaf: Leaf | None
    soft: tuple[Node, ...]  #: the line break with which it goes on in the paragraph of the line before, and what is around that

    def __new__(cls, text: str = "", marks: tuple = (), leaf: Leaf | None = None, soft: tuple = ()) -> "Rich":
        line = super().__new__(cls, text)
        line.marks = marks or ((),) * len(text)
        line.leaf, line.soft = leaf, soft
        return line

    @property
    def locked(self) -> bool:
        return self.leaf is not None and self.leaf.locked

    def __getitem__(self, part: Any) -> str:
        if not isinstance(part, slice):
            return super().__getitem__(part)
        return Rich(super().__getitem__(part), self.marks[part], self.leaf, () if part.start else self.soft)

    def __add__(self, other: str) -> "Rich":
        if not isinstance(other, Rich):
            other = Rich(other)
        return Rich(str(self) + str(other), self.marks + other.marks, self.leaf if self.leaf is not None else other.leaf, self.soft)

    def insert(self, column: int, text: str) -> "Rich":
        """Typed text looks like the text before it; a link only goes on if the typing is inside it."""
        before = self.marks[column - 1] if column else ()
        after = self.marks[column] if column < len(self) else ()
        marks = tuple(node for node in before if node in after or node.tag in STYLES)
        return self[:column] + Rich(text, (marks,) * len(text)) + self[column:]

    @property
    def prefix(self) -> str:
        """The sign of a list item, with the spaces before it."""
        found = _kind(self)
        return found[3] if found else ""

    def split(self, column: int) -> list["Rich"]:
        """The two lines after Enter: a list goes on, and stops after an empty item."""
        sign = self.prefix
        left, right = self[:column], self[column:]
        if sign and column >= len(sign):
            if len(self) == len(sign):
                return [Rich("", (), self.leaf)]
            if "[" in sign:
                sign = sign.replace("x", " ").replace("X", " ")
            elif sign.strip()[0].isdigit():
                sign = re.sub(r"\d+", lambda found: str(int(found[0]) + 1), sign)
            return [left, Rich(sign, (), self.leaf) + right]
        inside = [node for node in (left.marks[-1] if left else ()) if right and node in right.marks[0]]
        if any(re.search(r"\st-(if|elif|else|foreach)\b", node.start) for node in inside):
            right.soft = (*inside, Node("br", "<br>"))  # a condition in a mail template has to stay in one piece
        return [left, right]


def _blocky(node: Node) -> bool:
    """Does the element hold more than running text?"""
    return node.tag in BLOCKS or node.tag in CLOSED or any(_blocky(child) for child in node.children)


def _has_text(node: Node) -> bool:
    if not node.tag:
        return not node.start.startswith("<!") and bool(html.unescape(node.start).strip(" \t\r\n"))
    return any(_has_text(child) for child in node.children)


def _shows(node: Node) -> bool:
    """Is there something to see, although it is not text?"""
    return node.tag in ("img", "input") or bool(re.search(r"\st-(out|esc|raw|field|call)=|[\s\"'](fa|oi)[\s\"']", node.start)) \
        or any(_shows(child) for child in node.children)


class Document:
    """Formatted text as lines to edit, and back."""

    def __init__(self, source: str) -> None:
        self.root = _Reader(source or "").root
        self.leaves: list[Leaf] = []
        self._collect(self.root)
        self.lines = [line for leaf in self.leaves for line in leaf.lines] or [Rich()]
        self.source = source or ""

    # Reading

    def _collect(self, node: Node) -> None:
        """Find the pieces of running text, in the order of the text."""
        run: list[Node] = []

        def finish(whole: bool = False) -> None:
            if whole or any(part.tag == "br" or _has_text(part) or _shows(part) for part in run):
                self._leaf(Leaf(node, list(run), whole))
            run.clear()

        if not any(_blocky(child) for child in node.children):
            run += node.children
            finish(whole=node.tag in ("p", "li", "h1", "h2", "h3", "h4", "h5", "h6"))  # these take a line, also when empty
            return
        for child in node.children:
            if child.tag in CLOSED or "o_editor_banner" in child.start or 'contenteditable="false"' in child.start:
                finish()
                self._closed(child)
            elif _blocky(child):
                finish()
                self._collect(child)
            else:
                run.append(child)
        finish()

    def _closed(self, node: Node) -> None:
        leaf = Leaf(node, [node], True)
        leaf.locked = True
        text = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", node.html)).split()) if node.tag not in ("style", "script", "svg") else ""
        leaf.lines = [Rich("─" * 20 if node.tag == "hr" else f"{OBJECT} {text or node.tag}", leaf=leaf)]
        if node.tag not in ("style", "script"):
            self.leaves.append(leaf)

    def _leaf(self, leaf: Leaf) -> None:
        text: list[str] = []
        marks: list[tuple[Node, ...]] = []

        def read(node: Node, around: tuple[Node, ...]) -> None:
            if not node.tag:
                if not node.start.startswith("<!"):
                    part = re.sub(r"[ \t\r\n]+", " ", html.unescape(node.start))
                    text.extend(part)
                    marks.extend([around] * len(part))
            elif node.tag == "br":
                text.append("\n")
                marks.append((*around, node))
            elif node.tag in VOID or not node.children or (_shows(node) and not _has_text(node)):
                if _shows(node) or " " in node.start:
                    text.append(OBJECT)
                    marks.append((*around, Thing(node)))
            else:
                for child in node.children:
                    read(child, (*around, node))

        for part in leaf.parts:
            read(part, ())
        lines: list[list] = [[]]
        breaks: list[tuple[Node, ...]] = [()]
        for char, mark in zip(text, marks):
            if char == "\n":
                lines.append([])
                breaks.append(mark)
            elif char != " " or (lines[-1] and lines[-1][-1][0] != " "):  # a browser shows one space
                lines[-1].append((char, mark))
        if len(lines) > 1 and not lines[-1]:
            lines.pop()  # the break at the end of a paragraph does not show
        item = leaf.item
        if item is not None and not any(other.item is item for other in self.leaves):
            leaf.prefix = self._prefix(item)
        for number, line in enumerate(lines):
            while line and line[-1][0] == " ":
                line.pop()
            prefix = leaf.prefix if not number else ""
            leaf.lines.append(Rich(prefix + "".join(char for char, _ in line), ((),) * len(prefix) + tuple(mark for _, mark in line),
                                   leaf, breaks[number]))
        leaf.literal = not leaf.prefix and bool(PREFIX.match(leaf.lines[0]))
        self.leaves.append(leaf)

    @staticmethod
    def _prefix(item: Node) -> str:
        depth, node = -1, item
        while node is not None:
            depth, node = depth + 1, node.above(*LISTS)
        around = item.above(*LISTS)
        if around is not None and around.tag == "ol":
            number = sum(1 for child in around.children[:item.place + 1] if child.tag == "li" and "oe-nested" not in child.start) \
                if item.parent is around else 1
            sign = f"{number}. "
        elif around is not None and "o_checklist" in around.attribute("class"):
            sign = "[x] " if "o_checked" in item.attribute("class") else "[ ] "
        else:
            sign = "- "
        return "  " * max(0, depth - 1) + sign

    # Writing

    def html(self, lines: list[str]) -> str:
        """The text with the changes in it. It can be asked for once: the document itself changes."""
        if len(lines) == len(self.lines) and all(a is b for a, b in zip(lines, self.lines)):
            return self.source
        if not any(line.strip() for line in lines):
            return ""
        kept = {id(line) for line in lines}
        seen: set[int] = set()
        previous: Leaf | None = None  #: where the last line went
        changed: list[Leaf] = []
        gone: list[Leaf] = []
        for text in lines:
            line = text if isinstance(text, Rich) else Rich(text)
            leaf = line.leaf
            if leaf is None:
                previous = self._new(previous, line)
            elif id(leaf) in seen:
                if line.soft and previous is leaf.target:
                    previous.content.append(line)
                elif not leaf.locked:
                    previous = leaf.target = self._new(previous, line)
            else:
                seen.add(id(leaf))
                if leaf.locked or all(id(own) in kept for own in leaf.lines):
                    leaf.untouched = True
                elif (_kind(line) or ())[:2] == (_kind(leaf.lines[0]) or ())[:2]:
                    leaf.content = [line]
                else:  # it became a list item, or it was one
                    leaf.target = self._new(previous if _kind(line) and self._together(previous, leaf) else leaf, line)
                    gone.append(leaf)
                previous = leaf.target
            if not changed or changed[-1] is not previous:
                changed.append(previous)
        for leaf in changed:
            if not leaf.untouched:
                self._fill(leaf)
        for leaf in [*gone, *(leaf for leaf in self.leaves if id(leaf) not in seen)]:
            self._remove(leaf)  # last, because an element that is still empty would go along
        return self.root.html

    @staticmethod
    def _together(previous: Leaf | None, leaf: Leaf) -> bool:
        """Can the text become the next item of the list that the previous line is in?"""
        if previous is None or previous.item is None:
            return False
        around = _outer(previous.item)
        return around.parent is leaf.node.parent or (leaf.item is not None and _outer(leaf.item) is around)

    @staticmethod
    def _fill(leaf: Leaf) -> None:
        """Replace the contents by the new text."""
        first = leaf.content[0]
        found = _kind(first)
        if found and found[1] == "check":
            _check(leaf.item, found[2])
        place = leaf.parts[0].place if leaf.parts else 0
        for part in leaf.parts:
            leaf.node.children.remove(part)
        leaf.parts = _inline([first[len(first.prefix):], *leaf.content[1:]])
        leaf.node.add(*leaf.parts, at=place)

    def _new(self, previous: Leaf | None, line: Rich) -> Leaf:
        """A new paragraph or list item after ``previous``."""
        found, source = _kind(line), line.leaf
        item = previous.item if previous is not None else None
        if found:
            leaf = Leaf(self._new_item(previous, item, found), [], True)
            leaf.whole = not leaf.node.children  # it can have taken over a list that is inside it
        else:
            model = source or previous
            node = model.node.copy() if model is not None and model.whole and model.node.tag in ("p", "div") else element("p")
            if item is not None and (source is None or source.item is not item or source.prefix):
                top = _outer(item)  # the list stops here, and goes on after it
                _split(previous.last, top)
                top.after(node)
            else:
                self._behind(previous, node)
            leaf = Leaf(node, [], True)
        leaf.content = [line]
        return leaf

    def _behind(self, previous: Leaf | None, node: Node) -> None:
        if previous is None:
            self.root.add(node, at=0)
        elif previous.whole and previous.node.tag not in (*CELLS, "li") and previous.node.parent is not None:
            previous.node.after(node)
        else:  # text directly in a cell or in the document
            previous.node.add(node, at=previous.parts[-1].place + 1 if previous.parts else None)

    def _new_item(self, previous: Leaf | None, item: Node | None, found: tuple) -> Node:
        level, kind, checked, _ = found
        new = element("li", ' class="o_checked"' if checked else "")
        make = lambda: element("ol") if kind == "number" else element("ul", ' class="o_checklist"' if kind == "check" else "")
        if item is None:
            around = make()
            self._behind(previous, around)
            around.add(new)
            return new
        path = [node for node in _around(item) if node.tag == "li" and "oe-nested" not in node.start]
        path.reverse()  # the items around the previous line, from the outside in
        if level >= len(path):
            around = make()
            previous.last.after(around) if previous.last is not item else item.add(around)
            around.add(new)
            return new
        target = path[level]
        around = target.parent
        if _list_kind(around) == kind:
            if target is item:
                rest = item.children[previous.last.place + 1:] if previous.last is not item else []
                if any(child.tag for child in rest):  # the list inside it now belongs to the new item
                    del item.children[-len(rest):]
                    new.add(*rest)
            else:
                _split(previous.last, target)
            target.after(new)
        else:  # another kind of list starts here
            _split(previous.last, around)
            other = make()
            around.after(other)
            other.add(new)
        return new

    @staticmethod
    def _remove(leaf: Leaf) -> None:
        """Take text away, with the elements that are empty because of it. A table keeps its cells."""
        for part in leaf.parts:
            _take(part)
        node = leaf.node
        while node.parent is not None and node.tag not in (*CELLS, "tr") and not any(
                child.tag or _has_text(child) for child in node.children):
            node = _take(node)
        if node.tag == "li" and node.children and all(child.tag in LISTS or not _has_text(child) for child in node.children):
            node.start = re.sub(r"^<li( class=\"[^\"]*)?\"?", lambda m: (m[0][:-1] + " " if m[1] else '<li class="') + 'oe-nested"', node.start)
        for tag in ("tr", "table"):  # unless nothing is left in the whole row
            around = node if node.tag == tag else node.above(tag)
            if around is not None and around.parent is not None and not _has_text(around) and not _shows(around):
                node = _take(around)


def _take(node: Node) -> Node:
    """Take an element away; returns what it was in. Texts before and after it do not become one line."""
    parent = node.parent
    if not any(child is node for child in parent.children):
        return parent
    place = node.place
    del parent.children[place]
    sides = [next((child for child in side if child.tag or _has_text(child)), None)
             for side in (reversed(parent.children[:place]), parent.children[place:])]
    if _blocky(node) and all(side is not None and not _blocky(side) for side in sides) and sides[0].tag != "br":
        parent.add(Node("br", "<br>"), at=place)
    return parent


def _list_kind(node: Node) -> str:
    return "number" if node.tag == "ol" else "check" if "o_checklist" in node.attribute("class") else "bullet"


def _around(node: Node) -> Iterator[Node]:
    """The node and all elements around it, from the inside out."""
    while node is not None:
        yield node
        node = node.parent


def _outer(item: Node) -> Node:
    """The outermost list that an item is in."""
    return [node for node in _around(item) if node.tag in LISTS or node is item][-1]


def _kind(line: Rich) -> tuple | None:
    """(level, kind, ticked, prefix) of a list item, ``None`` for a paragraph."""
    found = PREFIX.match(line)
    if not found or (line.leaf is not None and line.leaf.literal):
        return None
    sign = found[2]
    kind = "check" if sign[0] == "[" else "number" if sign[0].isdigit() else "bullet"
    return len(found[1]) // 2, kind, "x" in sign.lower(), found[0]


def _check(item: Node, ticked: bool) -> None:
    """Tick or untick an item of a checklist."""
    names = [name for name in item.attribute("class").split() if name != "o_checked"] + ["o_checked"] * ticked
    bare = re.sub(r"""\sclass\s*=\s*("[^"]*"|'[^']*')""", "", item.start)
    item.start = bare[:3] + (f' class="{html.escape(" ".join(names))}"' if names else "") + bare[3:]


def _split(node: Node, top: Node) -> None:
    """Move everything after ``node`` out of ``top``, to a copy of it that follows."""
    while node is not top:
        parent = node.parent
        rest = parent.children[node.place + 1:]
        if any(child.tag or _has_text(child) for child in rest):
            other = parent.copy()
            del parent.children[node.place + 1:]
            other.add(*rest)
            parent.after(other)
        node = parent


def _inline(lines: list[Rich]) -> list[Node]:
    """The nodes for the characters of a paragraph."""
    chars: list[tuple[str, tuple[Node, ...]]] = []
    for number, line in enumerate(lines):
        if number:
            chars.append(("", line.soft))
        chars += _characters(line)
    if not lines[-1]:  # a break at the end does not show, so one more
        chars.append(("", (Node("br", "<br>"),)))
    root = Node()
    path: list[tuple[Node, Node]] = []  # the original element and its new copy
    text = ""

    def flush() -> None:
        nonlocal text
        if text:
            (path[-1][1] if path else root).add(Node("", html.escape(text, quote=False).replace("\xa0", "&nbsp;")))
            text = ""

    for char, mark in chars:
        whole = mark[-1] if mark and (not char or isinstance(mark[-1], Thing)) else None
        around = mark if whole is None else mark[:-1]
        same = 0
        while same < min(len(path), len(around)) and path[same][0] is around[same]:
            same += 1
        if same < len(path) or same < len(around) or whole is not None:
            flush()
        del path[same:]
        for node in around[same:]:
            copy = Node(node.tag, node.start, node.end)
            (path[-1][1] if path else root).add(copy)
            path.append((node, copy))
        if whole is not None:
            (path[-1][1] if path else root).add(Node(whole.tag, whole.start))
        else:
            text += char
    flush()
    return root.children


def _characters(line: Rich) -> list[tuple[str, tuple[Node, ...]]]:
    """Every character with the elements around it; ``**text**`` becomes bold."""
    chars, marks = str(line), list(line.marks)
    if line.leaf is None or not any("**" in own for own in line.leaf.lines):  # typed just now
        for found in reversed(list(BOLD.finditer(chars))):
            bold = element("strong")
            for index in range(found.start(1), found.end(1)):
                marks[index] = (bold, *marks[index])
            for start, end in ((found.end(1), found.end()), (found.start(), found.start(1))):
                chars = chars[:start] + chars[end:]
                del marks[start:end]
    chars = re.sub(r"^ |(?<= ) | $", "\xa0", chars)  # a browser leaves out these spaces
    return list(zip(chars, marks))
