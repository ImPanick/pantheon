# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P18 (`B2432`) — the Code page lines up and uses its space.

The owner, 2026-12-05, with a screenshot of the Code page on a 2000px screen:
*"UI/UX audit-pass - alignment issues on buttons, screen space etc."* What the
screenshot showed, and what is held here so it does not come back:

  * the cockpit's generic window-button rule lit the transparent border of
    every Code icon button and the underline of every side tab, so the window
    is left out of it (and out of the 32px field floor), at the rule's old
    weight;
  * controls of four heights in one row: every Code button, field and the
    Plan/Build switch takes the window's one height, and the status bar's 24px;
  * undo, redo, review and hide squeezed to their glyph: icon buttons do not
    shrink;
  * six named side tabs ran past a 260px bar ("Testing"): each tab is its icon,
    the open one shows its name while the bar is wide enough, and every tab
    keeps its name for a screen reader;
  * the model menu read "192.168.1.71:": it shows the model, grouped under its
    server, and the agent's second row wraps rather than cutting its menus;
  * the chat menu was an empty box before a project opened;
  * the licence's Source tag sat on the pane's corner;
  * the side bar grows with a wide screen, and the welcome page lists the
    workstation's projects when there is no project and nothing recent.

A layout cannot be measured without a browser, so these read the rules that
make it; the owner's screenshot after a rebuild is the measurement.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
COCKPIT = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")
HAIRLINE = (ROOT / "static" / "hairline.css").read_text(encoding="utf-8")
WIN = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
CHAT = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")


def _rule(css: str, selector: str) -> str:
    """The bodies of every top-level rule whose selector list is exactly `selector`, joined."""
    found = re.findall(r"(?:^|\n)" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert found, f"no rule for {selector}"
    return "\n".join(found)


def test_the_generic_window_button_rule_leaves_the_code_window_alone():
    for sheet in (COCKPIT, HAIRLINE):
        rules = [ln for ln in sheet.splitlines() if ":is(button, .btn):not(.close-btn)" in ln]
        assert rules, "the generic window-button rule moved"
        for ln in rules:
            assert ":not(:where(.cde-content) *)" in ln, ln
    floor = [ln for ln in COCKPIT.splitlines() if "{ min-height: 32px; }" in ln and ".research-pane) :is(input" in ln]
    assert floor and all(":not(:where(.cde-content) *)" in ln for ln in floor)


def test_one_control_height():
    assert "--cde-ctl-h: 28px" in _rule(CSS, ".cde-content")
    assert "height: var(--cde-ctl-h)" in _rule(CSS, ".cde-btn")
    assert "height: var(--cde-ctl-h)" in _rule(CSS, '.cde-content :is(select, input:not([type="checkbox"]):not([type="radio"])).cde-input')
    seg = _rule(CSS, ".cde-seg")
    assert "height: var(--cde-ctl-h)" in seg and "align-items: stretch" in seg
    assert "height: auto" in _rule(CSS, ".cde-seg-b")
    ibtn = _rule(CSS, ".cde-ibtn")
    assert "height: 28px" in ibtn and "flex: none" in ibtn
    for sel in (".cde-bar-item", ".cde-bar-btn"):
        assert "height: 24px" in _rule(CSS, sel)
    assert "height: 24px" in _rule(CSS, ".cde-bar .cde-ibtn")


def test_the_side_tabs_fit_and_keep_their_names():
    for name, icon in (("Files", "files"), ("Search", "search"), ("Git", "branch"),
                       ("Problems", "problems"), ("Run", "play"), ("Testing", "flask"),
                       ("Languages", "packs")):
        assert re.search(rf"_sideTab\('{icon}', '{name}'", WIN), name
    for icon in ("problems", "flask"):
        assert re.search(rf"^  {icon}: '<path", WIN, re.M), icon
    tab = _rule(CSS, ".cde-side-tab")
    # `code-ide` P34: eight tabs, so each is at least 28px wide (250px as icons).
    assert "min-width: 28px" in tab and "height: 32px" in tab
    assert "container: cdeside / inline-size" in _rule(CSS, ".cde-side")
    hidden = _rule(CSS, ".cde-side-tab:not(.is-on) .cde-side-tab-l")
    assert "clip-path: inset(50%)" in hidden and "display: none" not in hidden
    assert "@container cdeside (max-width: 239px)" in CSS
    assert "@container cdeside (max-width: 249px) {\n  .cde-side-tabs { flex-wrap: wrap;" in CSS
    # the counts stay the tab's last child, where the window writes them
    assert "if (counted) b.appendChild(_el('span', 'cde-side-count', ''));\n  return b;" in WIN
    assert "_win.sideTabs.tests.lastChild.textContent" in WIN


def test_the_agent_rows_show_whole_menus():
    assert "const o = _el('option', '', m.model);" in CHAT
    assert "g = _el('optgroup');" in CHAT and "o.title = m.label;" in CHAT
    route = _rule(CSS, ".cde-chat-route")
    assert "flex-wrap: wrap" in route
    assert "flex: 0 0 auto" in _rule(CSS, ".cde-chat-effort")
    # the chat menu says "New chat" from the start, and waits for a project
    assert re.search(r"pick\.addEventListener\('change'[^\n]*\n(?:  //[^\n]*\n)*  _paintPick\(\);", CHAT)
    assert "pick.disabled = !_project;" in CHAT


def test_the_source_tag_has_its_own_gutter():
    assert re.search(r"html\.cockpit:has\(\.pan-source-offer\) #ck-ws-grid \{ padding-bottom: 20px; \}", COCKPIT)
    assert "html.code-paged:has(.pan-source-offer) #code-page .cde-bar { padding-right: 84px; }" in CSS


def test_the_page_uses_a_wide_screen():
    main = _rule(CSS, ".cde-main")
    assert "--cde-side-w: clamp(200px, 17%, 320px)" in main
    assert "minmax(180px, var(--cde-side-w)) 1fr" in main
    assert "minmax(180px, var(--cde-side-w)) 1fr auto" in _rule(CSS, ".cde-main.cde-chat-on")
    assert "_api('/api/code/projects').then(" in WIN and "'In your workstation'" in WIN
    assert "if (more.length && slot.isConnected)" in WIN
