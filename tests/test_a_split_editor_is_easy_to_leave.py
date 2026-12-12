# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2529` — a split editor is easy to leave.

Panick (2026-12-12): *"There's no easy way to get out of this weird split
editor."* The one way out was the same Split button pressed again, and a side
whose last file closed stayed open as a second welcome page. Pinned here, from
the module's source (no browser in this check):

  * each side of a split carries its own close control on its tab strip,
    named for its side, and closing it moves its files to the other side;
  * the last file closed on one side closes that side;
  * an empty side says so and offers to close itself, not a welcome page;
  * a palette command and a shortcut (Ctrl+Alt+\\, by the key's place) join
    the editors from anywhere; Ctrl+\\ alone still splits;
  * a split with nothing open is refused with a line rather than drawn;
  * the two sides share the width evenly and never outgrow the pane.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIN = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    start = WIN.index(f"function {name}(")
    nxt = re.search(r"\n(?:async )?function \w+\(", WIN[start + 10:])
    return WIN[start: start + 10 + (nxt.start() if nxt else len(WIN))]


def test_each_side_has_a_close_control_named_for_it():
    assert "Close the ${side} side (its files move to the other side)" in WIN
    assert "cde-tab-act cde-group-close" in WIN
    assert "cl.dataset.focus = 'close-side'" in WIN
    # Closing the left keeps the right's file on screen, and the other way round.
    assert "() => _join(gi === 0 ? 1 : 0)" in WIN


def test_join_keeps_every_file_and_shows_the_kept_side():
    join = _fn("_join")
    assert "for (const p of b.paths) if (!a.paths.includes(p)) a.paths.push(p);" in join
    assert "const wanted = (keep === 1 ? b.active : a.active)" in join
    assert "_groups = [a];" in join and "classList.remove('cde-split')" in join
    for call in ("_syncBar();", "_syncTitle();", "_saveTabs();", "_syncShown();"):
        assert call in join
    # Split pressed again is the same join, from the side in focus.
    assert "if (_groups.length > 1) { _join(_focus); return; }" in _fn("_split")


def test_the_last_file_closed_on_a_side_closes_the_side():
    close = _fn("_closeTab")
    assert "if (!g.paths.length && _groups.length > 1) {" in close
    assert "_join(gi === 0 ? 1 : 0);" in close


def test_an_empty_side_says_so_and_offers_to_close():
    pane = _fn("_emptyPane")
    assert "if (_groups.length < 2) { _emptyHost(g); return; }" in pane
    assert "Nothing open on this side." in pane and "Close this side" in pane
    assert "if (!g.paths.length) _emptyPane(g);" in WIN


def test_a_command_and_a_shortcut_join_the_editors():
    assert "['Join the editors (close the split)', 'Ctrl+Alt+\\\\', () => _join(_focus)]" in WIN
    assert "e.ctrlKey && e.altKey && !e.shiftKey && e.code === 'Backslash'" in WIN
    # Ctrl+\ splits only with no Alt, so AltGr (Ctrl+Alt) still types.
    assert "mod && !e.altKey && e.key === '\\\\'" in WIN
    assert "'Split the editor or join it'" in WIN


def test_a_split_with_nothing_open_is_refused_in_words():
    assert "Open a file first: the split shows it on both sides." in _fn("_split")


def test_the_two_sides_share_the_width_and_fit_the_pane():
    assert re.search(r"\.cde-groups \{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)", CSS)
    assert re.search(r"\.cde-groups\.cde-split \{[^}]*minmax\(0,\s*1fr\) minmax\(0,\s*1fr\)", CSS)
    assert re.search(r"\.cde-group-close \{[^}]*position:\s*sticky", CSS)
