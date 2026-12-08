# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P30 (`B2449`): in a narrow agent panel the chat tabs were cut in
half under Bring a goal here, the chat menu shrank to its arrow, and the agent
and model menus were cut. The owner, 2026-12-08: "Visual bug: screenshot
attached. This is in the IDE."
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
CHAT = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")


def _rule(sel):
    m = re.search(r"(?m)^" + re.escape(sel) + r" \{([^}]*)\}", CSS)
    assert m, sel
    return m.group(1)


def test_only_the_logs_give_way_in_the_agent_column():
    # The tab strip scrolls sideways, so a flex row could squeeze it to a sliver.
    assert "flex-shrink: 0" in _rule(".cde-chat > *")
    assert "flex-shrink: 1" in _rule(".cde-chat > :is(.cde-chat-log, .cde-acp)")
    assert "flex: none" in _rule(".cde-lanes-strip")
    assert "flex: none" in _rule(".cde-presence")
    # The logs are the column's only rows that scroll up and down.
    assert "min-height: 0" in _rule(".cde-chat-log") and "min-height: 0" in _rule(".cde-acp")


def test_the_head_wraps_and_each_menu_keeps_a_readable_width():
    assert "flex-wrap: wrap" in _rule(".cde-chat-head")
    assert "flex-wrap: wrap" in _rule(".cde-chat-route")
    for sel, px in ((".cde-chat-pick", 120), (".cde-chat-agent", 140), (".cde-chat-model", 200)):
        body = _rule(sel)
        assert f"min-width: min({px}px, 100%)" in body, sel
    assert "max-width: 40%" not in _rule(".cde-chat-agent")


def test_the_menus_and_buttons_are_still_where_they_were():
    assert "head.append(pick, seg, undoBtn, redoBtn, reviewBtn, hideBtn);" in CHAT
    assert "route.append(agentSel, modelSel, effortSel, reviewTick, untilTick, ctxMeter);" in CHAT
