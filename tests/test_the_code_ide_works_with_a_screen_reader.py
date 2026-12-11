# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P31 (`B2522`): the Code page with only a keyboard and a screen
reader. Each test names what a person with NVDA or VoiceOver would meet; the
checks read the source, since the page needs a browser to run."""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
JS = REPO / "static" / "js"


def _src(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


def _fn(src: str, head: str) -> str:
    at = src.index(head)
    nxt = re.search(r"\n(?:async )?function |\n/\*\*", src[at + len(head):])
    return src[at:at + len(head) + (nxt.start() if nxt else len(src))]


def test_f6_moves_between_the_regions_and_says_which():
    win = _src("codeWindow.js")
    regions = _fn(win, "function _regions() {")
    for name in ("'Side bar'", "'Editor'", "'Terminal'", "'Agent'", "'Status bar'"):
        assert name in regions
    assert "_announce(name)" in _fn(win, "function _nextRegion(step) {")
    # While a debug session runs, F6 stays its pause key.
    assert "e.key === 'F6' && !mod && !e.altKey && !(_debug && _debug.running())" in win
    assert "running: () => !!_cur()" in _src("codeDebug.js")
    assert "['Focus the next region', 'F6', () => _nextRegion(1)]" in win
    assert "'Focus the previous region'" in win


def test_open_files_are_tabs_with_arrow_keys():
    win = _src("codeWindow.js")
    assert "tabs.setAttribute('aria-label', 'Open files')" in win
    assert "name.setAttribute('role', 'tab')" in win
    assert "name.setAttribute('aria-selected', String(path === g.active))" in win
    draw = _fn(win, "function _renderTabs(")
    assert "data-focus" in draw or "dataset.focus" in draw   # focus comes back after a redraw


def test_the_file_tree_row_is_the_treeitem():
    win = _src("codeWindow.js")
    assert "row.setAttribute('role', 'treeitem')" in win
    for attr in ("aria-level", "aria-setsize", "aria-posinset", "aria-selected"):
        assert f"row.setAttribute('{attr}'" in win, attr
    assert "a11y-visually-hidden" in win and ", unsaved" in win


def test_the_screen_reader_switch_reaches_the_terminal():
    from routes.code_routes import DEFAULT_SETTINGS, SETTING_SWITCHES
    assert DEFAULT_SETTINGS["screen_reader"] is False and "screen_reader" in SETTING_SWITCHES
    assert "screen_reader: false" in _src("codeEditor.js")
    term = _src("codeTerminal.js")
    assert "screenReaderMode: !!(opts.screenReader && opts.screenReader())" in term
    assert "s.term.options.screenReaderMode = !!on" in term
    win = _src("codeWindow.js")
    assert "_term.setScreenReader(!!_settings.screen_reader)" in win
    assert "flip('screen_reader')" in win


def test_the_agent_box_completion_is_a_combobox():
    chat = _src("codeChat.js")
    assert "aria-activedescendant" in chat and "aria-controls" in chat
    assert "aria-busy" in chat
    assert "aria-busy" in _src("codeAcp.js")


def test_status_is_spoken_not_only_coloured():
    assert "code.setAttribute('role', 'img')" in _src("codeScm.js")
    assert "st.setAttribute('role', 'img')" in _src("codeReview.js")
    assert "mark.setAttribute('role', 'img')" in _src("codeDebug.js")
    scm = _src("codeScm.js")
    assert "aria-live" not in scm   # counts are announced once, not re-read on each draw
    assert "opts.announce" in scm


def test_a_run_error_stays_until_it_is_read():
    runner = _src("codeRunner.js")
    assert "panel.setAttribute('role', 'status')" in runner
    assert "7000" not in runner


def test_dialogs_keep_tab_inside_and_give_focus_back():
    for name in ("codeWindow.js", "codePending.js", "codeInline.js"):
        src = _src(name)
        assert "function _trapTab(box, e)" in src, name
    for name in ("codePending.js", "codeInline.js"):
        src = _src(name)
        assert "aria-modal" in src and "returnTo" in src, name
