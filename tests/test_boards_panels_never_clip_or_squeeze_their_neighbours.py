# SPDX-License-Identifier: AGPL-3.0-or-later
"""Boards' panels hold their shape: nothing clipped, nothing pushed, no stray press.

The owner, 2026-12-10, with a picture of a card's "Hand it to Apollo" panel cut
off through its Lead field: "kanban visual glitch. Need alignment passes on
EVERYTHING - varius levers pulled, text expanding other boxes etc... Make it
*not* bugged out."

The cause in the picture: the card's drawer is a column of fixed height that
scrolls, and a flex column shrinks its children to fit before it scrolls. The
goal panel hides what overflows it (for its rounded glow), so its minimum
height was 0 and it was squeezed to a sliver with its field cut through.
Checked here:
  * every column that scrolls (the drawer, a dialog's body, the board view)
    keeps its children at their own height, so it scrolls instead;
  * a field, a button's words, a lane's name, a label chip, a comment's
    author, a link row and a branch name each wrap or trim inside its own box,
    and an input beside a button takes the room that is left, not more;
  * a row of words and a button (the assignee and its Let go) is not a
    <label>, because a label passes every click inside it to its first
    control: a click on the name pressed Let go.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")
VIEW = (ROOT / "static" / "js" / "boardsView.js").read_text(encoding="utf-8")


def _rules(selector_part: str) -> list[str]:
    """The declarations of every rule whose selector list names `selector_part`."""
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS):
        sels = [s.strip() for s in m.group(1).split(",")]
        if any(s.endswith(selector_part) for s in sels):
            out.append(m.group(2))
    return out


def _has(selector_part: str, decl: str) -> bool:
    want = decl.replace(" ", "")
    return any(want in body.replace(" ", "") for body in _rules(selector_part))


def test_the_drawer_scrolls_rather_than_squeezing_the_goal_panel():
    assert _has(".bd-drawer", "overflow-y:auto") and _has(".bd-drawer", "height:100dvh")
    assert _has(".bd-drawer[open]", "flex-direction:column")
    # the goal panel hides its overflow, which is what let it be squeezed to 0
    assert _has(".bd-goal", "overflow:hidden")
    assert _has(".bd-drawer[open] > *", "flex-shrink:0")


def test_every_other_column_that_scrolls_keeps_its_children_whole():
    assert _has(".bd-dlg-b > *", "flex-shrink:0")
    assert _has(".bd-dlg > *", "flex-shrink:0")
    # the dialog's body is the one part that gives, and it scrolls
    assert _has(".bd-dlg > .bd-dlg-b", "flex-shrink:1") and _has(".bd-dlg > .bd-dlg-b", "min-height:0")
    assert _has(".bd-dlg-b", "overflow-y:auto")
    assert _has(".bd-view > :not(.bd-lanes)", "flex-shrink:0")


def test_long_words_stay_inside_their_own_box():
    for sel in (".bd-btn-t", ".bd-lane-t", ".bd-label", ".bd-comment-a"):
        assert _has(sel, "text-overflow:ellipsis"), sel
        assert _has(sel, "overflow:hidden"), sel
    for sel in (".bd-goal-p", ".bd-goal-plan", ".bd-ask-q", ".bd-pre-t", ".bd-acc-t", ".bd-own-t",
                ".bd-goal-lead", ".bd-act", ".bd-goal-t", ".bd-dlg-t"):
        assert _has(sel, "overflow-wrap:anywhere"), sel
    assert _has(".bd-btn", "max-width:100%") and _has(".bd-btn", "min-width:0")
    assert _has(".bd-kv-v", "min-width:0") and _has(".bd-kv", "flex-wrap:wrap")
    assert _has(".bd-tools", "flex-wrap:wrap")
    assert _has(".bd-btn.bd-rel-row", "width:100%")


def test_an_input_beside_a_button_takes_only_the_room_that_is_left():
    for row in (".bd-ask-f", ".bd-comment-f", ".bd-acc-add"):
        assert _has(f"{row} > .bd-input", "min-width:0"), row
        assert _has(f"{row} > .bd-input", "flex:1 1 auto"), row
        assert _has(f"{row} > .bd-btn", "flex:0 0 auto"), row
    for grid in (".bd-link-f > *", ".bd-set-row > *", ".bd-dr-facts > *"):
        assert _has(grid, "min-width:0"), grid


def test_a_row_with_a_button_in_it_is_not_a_label():
    m = re.search(r"function _field\(labelText, control, cls = ''\) \{(.*?)\n\}", VIEW, re.S)
    assert m, "_field moved"
    body = m.group(1)
    assert "control.matches('input, select, textarea')" in body
    assert "_el(one ? 'label' : 'div'" in body
    # the assignee row is words and a button, so it goes through that test
    assert "facts.appendChild(_field('Assignee', own, 'is-wide'));" in VIEW


def test_a_long_board_name_in_the_sidebar_trims_and_its_count_stays_whole():
    assert _has(".boards-side-name", "text-overflow:ellipsis") and _has(".boards-side-name", "min-width:0")
    assert _has(".boards-side-count", "flex:0 0 auto") and _has(".boards-side-key", "flex:0 0 auto")
    # the priority chip on a card keeps its words on one line beside a long ref
    assert _has(".bd-card-top > .bd-pri", "flex:0 0 auto")


def test_a_long_repository_address_wraps_in_the_issues_panel():
    assert _has(".bd-iss-facts dd", "overflow-wrap:anywhere") and _has(".bd-iss-facts dd", "min-width:0")
    assert _has(".bd-iss-problem", "overflow-wrap:anywhere")
    # the issue chip beside the board's name keeps "Issue #123" on one line
    assert _has(".bd-dr-issue", "flex:0 0 auto") and _has(".bd-dr-issue", "white-space:nowrap")
