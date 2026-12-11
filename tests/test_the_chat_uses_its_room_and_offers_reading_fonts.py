# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2519` — the chat uses its room, and its replies can be read in another
face.

The owner, 2026-12-11: *"can we elevate the chat interface itself a tad bit
more as well? Better usage of space, formatting, maybe different font
selections etc.."*

**Space.** A reply was held to 66ch as a whole, so a code block or a table in
it was squeezed to the width of a paragraph inside a 760px column, and the
Fullwidth Chat switch changed nothing in the cockpit theme: style.css's
`body.fullwidth-chat .chat-history` padding and cockpit.css's own padding are
the same specificity, both `!important`, and cockpit.css loads later. Now the
prose keeps its reading measure (`--ck-measure`) and a code block, table,
chart or diagram takes the column; the column is a little wider; Fullwidth
Chat widens it through the column's own variable, which the cockpit padding
reads, and lets the prose run longer.

**Fonts.** Font & Layout gains *Reply font* (the app's own, Inter, or a
reading serif from the system's faces: Iowan Old Style or Charter on Apple,
Sitka Text or Cambria on Windows, Georgia elsewhere; nothing downloaded) and
*Code font* (Geist Mono, Fira Code with its ligatures, or the system's
monospace). Each is kept in the browser, as Text size is.

These are claims about the cascade, so each finds its rule first and asserts
inside it (`tests/helpers/css_rules.py`, `Law 20` option 2).
"""
from pathlib import Path

from tests.helpers.css_rules import css_rules
from tests.helpers.source_text import blank

ROOT = Path(__file__).resolve().parents[1]
COCKPIT = ROOT / "static" / "cockpit.css"


def _rule(selector):
    rules = [body for sel, body in css_rules(blank(COCKPIT)) if sel.strip() == selector]
    assert rules, f"no rule for {selector!r} in cockpit.css"
    return " ".join(rules)


def test_a_reply_takes_the_column_and_its_prose_keeps_a_reading_measure():
    reply = _rule("html.cockpit .msg-ai")
    assert "66ch" not in reply and "max-width: none" in reply
    prose = _rule("html.cockpit .msg-ai .body > :is(p, ul, ol, dl, blockquote, h1, h2, h3, h4, h5, h6)")
    assert "max-width: var(--ck-measure)" in prose
    column = _rule("html.cockpit .chat-history")
    assert "--chat-max: 820px" in column and "--ck-measure: 72ch" in column


def test_fullwidth_chat_widens_the_cockpit_column():
    wide = _rule("html.cockpit body.fullwidth-chat .chat-history")
    assert "--chat-max:" in wide and "--ck-measure:" in wide
    # the padding that kept it narrow is drawn from the variable it now sets
    assert "calc((100% - var(--chat-max)) / 2)" in _rule("html.cockpit .chat-history")


def test_the_agents_steps_follow_the_same_measure():
    assert "max-width: var(--ck-measure)" in _rule("html.cockpit .agent-thread")


def test_reply_and_code_fonts_are_faces_the_cascade_reads():
    assert "font-family: var(--ck-font-reply)" in _rule(
        "html.cockpit :is(.msg-ai, .msg-user) .body")
    assert "--ck-font-reply: var(--ck-font-ui)" in _rule("html.cockpit")
    assert "'Inter'" in _rule("html.cockpit.reply-font-inter")
    reading = _rule("html.cockpit.reply-font-reading")
    for face in ('"Iowan Old Style"', '"Charter"', '"Sitka Text"', "Cambria", "Georgia"):
        assert face in reading, face
    assert "'Fira Code'" in _rule("html.cockpit.code-font-fira")
    assert "ui-monospace" in _rule("html.cockpit.code-font-system")


def test_the_font_choices_are_offered_and_kept():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    for sel, values in (("theme-reply-font-select", ("app", "inter", "reading")),
                        ("theme-code-font-select", ("geist-mono", "fira", "system"))):
        block = html[html.index(f'id="{sel}"'):]
        block = block[:block.index("</select>")]
        for v in values:
            assert f'value="{v}"' in block, (sel, v)
    theme = (ROOT / "static" / "js" / "theme.js").read_text(encoding="utf-8")
    for name in ("applyReplyFont", "applyCodeFont"):
        assert f"export function {name}(" in theme
    assert "'pantheon-reply-font'" in theme and "'pantheon-code-font'" in theme
    assert "_wireStoredSelect('theme-reply-font-select', REPLY_FONT_KEY, applyReplyFont" in theme
    assert "_wireStoredSelect('theme-code-font-select', CODE_FONT_KEY, applyCodeFont" in theme
