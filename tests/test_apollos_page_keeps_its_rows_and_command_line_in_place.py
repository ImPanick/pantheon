# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's page: the fixes from the owner's test of 2026-11-25, and what he
already approved held in place beside them.

His screenshot: a goal's second line spilled over the CHATS heading in the
control pane; the command line was cut off under the board; the bar said
"Apollo" twice (the name, then the space switcher's top layer). Fixed here,
and pinned: the deck's three columns, the control pane in the sidebar's place,
and the Chat / Apollo switch, which he approved and which these fixes must not
move ("no regression", 2026-11-25).

His test of 2026-12-02: "we have a chat mode but then the goals box above takes
up 90% of the real estate on screen". The deck took every pixel the command
line left, whatever it held, and the conversation was capped at 22% of the
window. Changed on purpose, and pinned as it is now: the deck is as tall as
what it holds, up to a share of the page the person may set with the handle
under it, and the conversation has the rest. The three columns, the pane in
the sidebar's place and the switch are where they were, and so is a phone:
its deck also holds the control pane, so the split it had is kept as it was.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.helpers.css_rules import css_rules
from tests.helpers.source_text import blank

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")
VIEW = (ROOT / "static" / "js" / "apolloView.js").read_text(encoding="utf-8")
SPACES = (ROOT / "static" / "js" / "apolloSpaces.js").read_text(encoding="utf-8")
SWITCH = (ROOT / "static" / "js" / "modeSwitch.js").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert m, f"no rule for {selector}"
    return m.group(1)


RULES = css_rules(blank(ROOT / "static" / "cockpit.css"))


def _inside(opener: str) -> list:
    """`(selector, body)` for every rule inside an at-rule. A rule in an
    at-rule nested in it keeps that one's prelude on its front, as
    `@media (min-width: 769px) { html.cockpit .apo-strip`. The walk is the
    suite's one (`tests/helpers/css_rules.py`), not a copy of it."""
    rules = [(sel[len(opener):].strip(), body) for sel, body in RULES if sel.startswith(opener + " ")]
    assert rules, f"no rules inside {opener}"
    return rules


def _block(opener: str) -> str:
    """The rules inside an at-rule as text, one `selector {body}` to a line."""
    return "\n".join(sel + " {" + body + "}" for sel, body in _inside(opener))


APOLLO = CSS[CSS.index("/* Apollo's deck (`static/js/apolloDeck.js`)"):]


def _phone() -> str:
    """The phone's own split: the media block that follows the handle's rules."""
    after = APOLLO.find("html.cockpit .apo-split.apo-split-idle")
    assert after >= 0, "no rule for the handle's grip where it has nothing to do"
    start = APOLLO.find("@media (max-width: 768px) {", after)
    assert start >= 0, "no block that keeps a phone's split as it was"
    return APOLLO[start:APOLLO.index("\n}\n", start) + 3]


def test_the_pane_rows_never_squeeze_into_the_next_heading():
    assert re.search(r"html\.cockpit \.apo-control > \*,[^{]*\.apo-deck-goals > \*,[^{]*"
                     r"\.apo-goal > \* \{ flex-shrink: 0; \}", CSS)


def test_the_command_line_keeps_its_room_under_the_deck():
    # The command line never gives way; the deck and the conversation do, the
    # deck first: with the same shrink factor as Earlier and the conversation
    # it shared the squeeze with them, and a three-row Earlier list was cut to
    # its heading while the board kept a thousand pixels.
    assert "flex: none !important" in _rule("html.cockpit.apollo-view .chat-container > .chat-input-bar")
    deck = _rule("html.cockpit.apollo-view .apo-deck")
    assert "flex: 0 9999 auto;" in deck and "min-height: 0;" in deck
    # The conversation's few lines are where it starts from, not a wall: a wall
    # pushed the command line's foot out of a short window with a long draft.
    floor = _rule("html.cockpit.apollo-view .chat-container:not(.welcome-active) .chat-history")
    assert "flex: 1 1 min(120px, 20%) !important;" in floor and "min-height" not in floor
    assert "min-height: 0;" in _rule("html.cockpit.apollo-view .chat-history")


def test_the_deck_is_as_tall_as_what_it_holds_and_the_conversation_has_the_rest():
    deck = _rule("html.cockpit.apollo-view .apo-deck")
    assert "max-height: max(96px, var(--apo-deck-cap, var(--apo-deck-auto)));" in deck and "--apo-deck-auto: 40%;" in deck, (
        "a share of the page, the person's or 40%, and never under 96px by a share saved in a taller window")
    assert "flex: 1 1 0" not in deck, "the deck took every pixel left over, whatever it held"
    thread = _rule("html.cockpit.apollo-view .chat-history")
    assert "flex: 1 1 0 !important;" in thread and "max-height" not in thread
    assert "max-height: 22vh" not in APOLLO.replace(_phone(), ""), "the conversation was capped at 22% of the window"
    # A few lines of conversation at least, once there is one.
    assert "min(120px, 20%)" in _rule("html.cockpit.apollo-view .chat-container:not(.welcome-active) .chat-history")
    # Nothing said yet: the deck may have the page, and the empty thread still
    # takes what is left, which keeps the command line at the foot.
    assert "max-height: none;" in _rule("html.cockpit.apollo-view .chat-container.welcome-active .apo-deck")
    assert ("html.cockpit.apollo-view .chat-container.welcome-active .chat-history { max-height: 0; }"
            not in APOLLO.replace(_phone(), ""))


def test_a_phone_keeps_the_split_it_had():
    """A phone's deck also holds the control pane, so it is never a strip, and
    a phone has no handle. Nothing about its page was asked to change, so the
    three rules it had are restored for it, after the desktop's so they win."""
    phone = _phone()
    assert "html.cockpit.apollo-view .apo-deck { flex: 1 1 0; max-height: none; }" in phone
    assert ("html.cockpit.apollo-view .chat-container:not(.welcome-active) .chat-history,\n"
            "  html.cockpit.apollo-view .chat-container.welcome-active .chat-history {\n"
            "    flex: 0 1 auto !important; max-height: 22vh; min-height: 0;\n  }") in phone
    assert "html.cockpit.apollo-view .chat-container.welcome-active .chat-history { max-height: 0; }" in phone
    desk = APOLLO.index("html.cockpit.apollo-view .chat-container:not(.welcome-active) .chat-history { flex:")
    assert APOLLO.index(phone) > desk > APOLLO.index("html.cockpit.apollo-view .apo-deck {")
    # No handle there.
    assert ".apo-split" not in phone
    # One column there, and the deck is the one thing that scrolls.
    narrow = _block("@container apollo (max-width: 719px) {")
    assert "grid-template-rows: max-content max-content max-content auto; overflow-y: auto;" in narrow
    # And Earlier is not given a box of its own there: that came with the new
    # split, and is for the pages that have it (review, 2026-12-03).
    box = "html.cockpit .apo-earlier { flex: 0 1 auto; min-height: 0; max-height: 34%; overflow-y: auto; scrollbar-width: thin; }"
    at = CSS.index(box)
    assert CSS.count(box) == 1 and CSS.rindex("@media (min-width: 769px) {", 0, at) > CSS.rindex("\n}\n", 0, at)
    assert "max-height" not in _rule("html.cockpit .apo-earlier") and "overflow" not in _rule("html.cockpit .apo-earlier")


def test_a_panel_is_as_tall_as_what_it_holds():
    """An idle board is a strip, not a column of empty glass. Only the deck's
    own children: the same rule on the control pane in the sidebar stopped it
    filling the sidebar and cut its rows off at the edge."""
    panels = _block("@container apollo (min-width: 720px) {")
    rule = ("html.cockpit .apo-deck > .apo-deck-rail, html.cockpit .apo-deck > .apo-deck-board, "
            "html.cockpit .apo-deck > .apo-deck-needs { align-self: start; max-height: 100%; }")
    assert rule in panels
    # Only where the deck itself is as tall as what it holds: a window 720 to
    # 768px wide keeps the phone's split, where the deck fills what the
    # conversation leaves, and short panels left 300px of it blank.
    assert "@media (min-width: 769px) { " + rule in panels and panels.count(rule) == 1
    assert not re.search(r"html\.cockpit \.apo-deck-rail,[^{]*\{[^}]*align-self: start", CSS)


def test_needs_you_is_capped_only_where_it_is_a_strip_over_the_board():
    wide = _block("@container apollo (max-width: 1099px) {")
    assert "html.cockpit .apo-deck:not(.rail-out) .apo-deck-needs { max-height: 168px; }" in wide
    assert "html.cockpit .apo-deck .apo-deck-needs { max-height: 168px; }" not in CSS
    # With the pane in the sidebar that band keeps the board and Needs you in one row.
    assert "html.cockpit.apollo-view .apo-deck.rail-out { grid-template-rows: minmax(0, 1fr) auto; }" in wide
    mid = _block("@container apollo (max-width: 899px) {")
    assert "html.cockpit .apo-deck.rail-out .apo-deck-needs { max-height: 168px; }" in mid
    # One column: shown whole, whichever of the two had capped it.
    narrow = _block("@container apollo (max-width: 719px) {")
    assert ("html.cockpit .apo-deck:not(.rail-out) .apo-deck-needs, html.cockpit .apo-deck.rail-out .apo-deck-needs "
            "{ max-height: none; overflow: visible; }") in narrow


def test_a_card_waiting_in_the_strip_does_not_take_the_boards_room():
    """Where Needs you is a strip over the board, a waiting card takes 168px of
    the deck before the board has any. At 40% of a 900px page that left the
    plan 65px under the goal's header. While something waits there the deck's
    own share is half the page; in one column, where the deck scrolls, it is
    40% again.

    Half, and not the 56% this first had (review, 2026-12-03): 56% of a 900px
    page is the deck the owner sent back, over a conversation 7px shorter than
    the one he complained of."""
    wide = _block("@container apollo (max-width: 1099px) {")
    assert "html.cockpit.apollo-view .apo-deck:not(.rail-out):has(.apo-deck-needs .apo-need) { --apo-deck-auto: 50%; }" in wide
    mid = _block("@container apollo (max-width: 899px) {")
    assert "html.cockpit.apollo-view .apo-deck.rail-out:has(.apo-deck-needs .apo-need) { --apo-deck-auto: 50%; }" in mid
    narrow = _block("@container apollo (max-width: 719px) {")
    assert ("html.cockpit.apollo-view .apo-deck:not(.rail-out):has(.apo-deck-needs .apo-need), "
            "html.cockpit.apollo-view .apo-deck.rail-out:has(.apo-deck-needs .apo-need) { --apo-deck-auto: 40%; }") in narrow
    # Only the person's own share, or one of these, ever sets the ceiling.
    assert CSS.count("--apo-deck-auto:") == 4
    # A card in Needs you, and no other: the open goal's lead chat draws its
    # own approval in the board with the same class, and with nothing waiting
    # in the strip that took a tenth of the page from the conversation
    # (review, 2026-12-03).
    assert ":has(.apo-need)" not in CSS


def test_the_handle_is_a_grip_on_a_desktop_once_there_is_a_conversation():
    assert "html.cockpit .apo-split { display: none; }" in CSS
    shown = "html.cockpit.apollo-view .chat-container:not(.welcome-active) > .apo-split"
    desk = CSS[CSS.index("html.cockpit .apo-split { display: none; }"):]
    desk = desk[desk.index("@media (min-width: 769px) {"):desk.index(shown) + 400]
    rule = desk[desk.index(shown):]
    assert "display: block;" in rule and "cursor: row-resize;" in rule and "touch-action: none;" in rule
    # A grip that lights under the pointer or the keyboard: no line, no blur,
    # no layer of its own, and the accent comes from the theme.
    grip = _rule("html.cockpit .apo-split::after")
    assert "background: var(--ck-edge);" in grip
    lit = _rule("html.cockpit .apo-split:hover::after, html.cockpit .apo-split:focus-visible::after, "
                "html.cockpit .apo-split.apo-splitting::after")
    assert "background: var(--ck-accent);" in lit
    for decl in ("z-index", "backdrop-filter", "border-top", "border-bottom"):
        assert decl not in rule and decl not in grip
    # Every row of its box is its own. The conversation paints over what lies
    # on it (its fade makes it a layer), so none of the handle does; and in one
    # column, where the deck's last rows are buttons and not padding, none of
    # it lies over the deck either.
    assert "margin: -6px 16px 0;" in rule
    narrow = _block("@container apollo (max-width: 719px) {")
    assert "html.cockpit.apollo-view #chat-container > .apo-split { margin-top: 0; }" in narrow
    # Where it could change nothing it is not offered, and it keeps its box so
    # nothing under it moves when it comes and goes.
    idle = _rule("html.cockpit .apo-split.apo-split-idle")
    assert idle.strip() == "visibility: hidden;"
    # A deck that shows all it holds cannot be dragged taller: the pointer says
    # up. Spelled as the rule that shows the handle is, or that rule's own
    # cursor wins.
    assert _rule(shown + ".apo-split-full").strip() == "cursor: n-resize;"
    # The keyboard's ring is the page's one ring (`P10-01`), round the handle's
    # whole box as it is round the other resize handles: nothing here turns it
    # off or draws another.
    rules = CSS[CSS.index("html.cockpit .apo-split { display: none; }"):CSS.index("/* A phone keeps the split it had.")]
    assert ".apo-split.apo-split-full" in rules and "outline" not in rules


def test_home_is_a_strip_and_a_goals_sections_take_two_columns_where_there_is_width():
    assert "container: apoboard / inline-size;" in _rule("html.cockpit .apo-deck-board")
    roomy = _block("@container apoboard (min-width: 560px) {")
    # From 769px of window, with the rest of the new split: narrower, a board
    # this wide is the page's one column (a small tablet upright), and it is as
    # it was (review, 2026-12-03).
    media = "@media (min-width: 769px) { "
    assert all(sel.startswith(media) for sel, _ in _inside("@container apoboard (min-width: 560px) {"))
    for sel in ("html.cockpit .apo-strip {", "html.cockpit .apo-board-secs {", "html.cockpit .apo-board-h {"):
        assert media + sel in roomy
    assert "grid-template-columns: minmax(200px, 1.15fr) minmax(0, 1fr) minmax(0, 1fr);" in roomy
    assert ("html.cockpit .apo-board-secs { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);"
            in roomy)
    # Beside the strip, with the pane in the sidebar, an empty Needs you ends on
    # the strip's line and its label starts on the strip's labels' line. While
    # the strip is a short band, and only where it is a row (review,
    # 2026-12-03): beside a Home with a third goal in one readout, or a strip
    # stacked in one column, the quiet line was stretched into the empty column
    # of glass the rule above it is there to prevent.
    beside = _block("@container apollo (min-width: 922px) {")
    assert ("html.cockpit .apo-deck.rail-out:has(.apo-strip):not(:has(.apo-strip .apo-row:nth-of-type(3))) "
            "> .apo-deck-needs:has(.apo-deck-none) { align-self: stretch; }") in beside
    assert CSS.count(".apo-deck-needs:has(.apo-deck-none) { align-self: stretch; }") == 1
    assert "html.cockpit .apo-deck-needs:has(.apo-deck-none) { align-self: start; }" in CSS
    assert "padding-top: 10px;" in roomy
    # Narrower, both are one column, in the order they always had.
    assert "flex-direction: column;" in _rule("html.cockpit .apo-strip")
    assert "flex-direction: column;" in _rule("html.cockpit .apo-board-secs, html.cockpit .apo-board-col")


def test_the_bar_names_apollo_once():
    assert "createSwitcher({ topLabel: 'All spaces' })" in VIEW
    assert "const top = topLabel || M.spaceLabel(null);" in SPACES
    assert "menu.appendChild(item(top, null, 0, false));" in SPACES


def test_what_he_approved_stays_where_it_is():
    deck = _rule("html.cockpit.apollo-view .apo-deck")
    assert "grid-template-columns: minmax(220px, 250px) minmax(0, 1fr) minmax(240px, 280px);" in deck
    assert 'grid-template-areas: "rail board needs" "status status status";' in deck
    assert "html.cockpit.apollo-view.apollo-docked .sidebar-inner { display: none !important; }" in CSS
    assert "_btn('chat', 'Chat'," in SWITCH and "_btn('apollo', 'Apollo'," in SWITCH
