# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2611` / `B2612`: no `:has()` rule of a shape that made every change on the
page restyle the whole page.

The owner, 2026-12-19, on the Code page: highlighting a line was "EXTREMELY
laggy... very very choppy". The browser job (`tests/test_the_code_page_in_a_
browser.py`) timed the change an editor makes on each move with the page's
`:has()` rules switched on five at a time, both ways round: the cost stayed
near 3 ms until a rule of one shape came in, then jumped to 60 ms. That shape
is a `:has()` asked of an ancestor while the rule itself ends on any element
(`X:has(…) > *`, `… > :not(.y)`) or on a common tag (`> span`), and, near it,
`:has()` asked of a bare `div`. Each one makes the browser ask its question
again at every change anywhere and restyle all it might reach.

Those rules now read a class (`static/js/hasBridge.js`, `backStack.js`,
`gallery.js`). This holds both stylesheets to it: a rule with `:has()` before
its last part ends on a class, an id or an attribute, and a rule never ends on
`:has()` asked of a bare `div`, `span` or `*`.
"""
import re
from pathlib import Path

from tests.helpers.css_rules import css_rules
from tests.helpers.source_text import blank

ROOT = Path(__file__).resolve().parents[1]
SHEETS = [ROOT / "static" / "style.css", ROOT / "static" / "cockpit.css"]
BARE = {"div", "span", "*", ""}


def _split(sel: str, seps: str) -> list:
    out, depth, cur = [], 0, ""
    for ch in sel:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if depth == 0 and ch in seps:
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _outside_calls(compound: str) -> str:
    """The compound with every `:not()`, `:is()`, `:has()`... taken out."""
    out, i = "", 0
    while i < len(compound):
        m = re.match(r":[\w-]+\(", compound[i:])
        if m:
            j, depth = i + len(m.group(0)), 1
            while depth:
                depth += {"(": 1, ")": -1}.get(compound[j], 0)
                j += 1
            i = j
            continue
        out += compound[i]
        i += 1
    return out


def _named(compound: str) -> bool:
    """A class, an id or an attribute: what the browser files a rule under."""
    return bool(re.search(r"[.#][\w-]|\[", _outside_calls(compound)))


def _tag(compound: str) -> str:
    m = re.match(r"[a-zA-Z][\w-]*|\*", _outside_calls(compound))
    return m.group(0) if m else ""


def _has_selectors(css: str, parent: str = ""):
    # The shared walker follows at-rules. Native nesting stays in the body:
    # declarations can precede the first child, and even a child without
    # :has() inherits the ancestor's invalidation scope.
    for selector, body in css_rules(css):
        relative = selector.rsplit("{ ", 1)[-1]
        if parent:
            relative = relative.rsplit(";", 1)[-1].strip()
        for one in _split(relative, ","):
            if parent:
                one = one.replace("&", parent) if "&" in one else f"{parent} {one}"
            if ":has(" in one:
                yield one
            if "{" in body:
                yield from _has_selectors(body, one)


def _selectors():
    for sheet in SHEETS:
        for one in _has_selectors(blank(sheet)):
            yield sheet.name, one


def test_a_nested_rule_keeps_its_ancestors_has():
    css = """@container work (min-width: 385px) {
        #work:has(.empty) { display: grid; & > span:has(.action), & .tab > svg:first-child { color: inherit; } }
    }"""
    assert list(_has_selectors(css)) == [
        "#work:has(.empty)",
        "#work:has(.empty) > span:has(.action)",
        "#work:has(.empty) .tab > svg:first-child",
    ]


def test_the_scan_sees_the_sheets_has_rules():
    found = list(_selectors())
    assert len(found) > 100, len(found)


def test_a_rule_with_has_before_its_end_ends_on_a_class_or_an_id():
    bad = []
    for name, sel in _selectors():
        parts = _split(sel, " >+~")
        if len(parts) > 1 and any(":has(" in p for p in parts[:-1]) and not _named(parts[-1]):
            bad.append(f"{name}: {sel}")
    assert not bad, ("a `:has()` asked of an ancestor in a rule that ends on any element or a bare "
                     "tag restyles the page at every change; read a class (`hasBridge.js`):\n"
                     + "\n".join(bad))


def test_has_is_never_asked_of_a_bare_div_span_or_star():
    """Where the rule ends: there the browser tries it on every element of that
    tag. (Before the end it is tried only on the ancestors of what the rule
    ends on, which is named.)"""
    bad = []
    for name, sel in _selectors():
        last = _split(sel, " >+~")[-1]
        if ":has(" in last and not _named(last) and _tag(last) in BARE:
            bad.append(f"{name}: {sel}")
    assert not bad, ("`div:has()` is asked of every div on the page, an editor's lines included, "
                     "at every change; read a class (`hasBridge.js`):\n" + "\n".join(bad))


def test_the_bridge_covers_every_class_the_sheets_read_from_it():
    bridge = (ROOT / "static" / "js" / "hasBridge.js").read_text()
    made = set(re.findall(r"cls: '([\w-]+)'", bridge))
    css = "".join(blank(s) for s in SHEETS)
    for cls in made:
        assert f".{cls}" in css, f"{cls} is set by the bridge but read by no rule"
    for cls in ("has-card-expanded", "has-chat-expanded", "has-run-panel", "has-photo-editor",
                "has-close-group", "has-heading-buttons", "has-number-field", "has-server-add"):
        assert cls in made, cls
    index = (ROOT / "static" / "index.html").read_text()
    assert '/static/js/hasBridge.js' in index
