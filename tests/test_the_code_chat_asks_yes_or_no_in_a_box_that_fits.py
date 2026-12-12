# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2526` — the Code chat asks for a write with Yes / No, in a box that fits.

His words (2026-12-12): "OH NO That was a permissions box that was completely
fucked because of the size! It showed *ALL* code... when asking for a
permission to modify a file - it needs to have just a Yes/No - we don't need
to show the code in the box... that's what the diffs are for in the IDE", and
"There were no other buttons".

Measured on `ee60d9ca`: `renderAskUserCard` printed the sealed write's whole
body (`aq.action.content`) into the card; `.cde-chat > *` cannot shrink, the
`.cde-main` grid's one row was `auto`, so the card grew the row past the
window, the buttons fell below the status bar, and the card's own focus scroll
slid the clipped pane up.

Driven: the real `renderAskUserCard` with `brief: true` in the card sandbox
of `tests/test_tool_effect_surfaces_js.py`. The layout rules are read from
`static/style.css` as written.
"""

import re
from pathlib import Path

from test_tool_effect_surfaces_js import _card, card_sandbox  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
BODY = "\n".join(f"<p>line {n}</p>" for n in range(400))

_CLICK = """
    const { Node } = await import('./dom.js');
    if (!Node.prototype.click) Node.prototype.click = function () {
      this.dispatchEvent({ type: 'click', target: this, currentTarget: this,
                           stopPropagation() {}, preventDefault() {} }); };
"""


def _brief(card_sandbox, content, tool="write_file"):
    return _card(_CLICK + """
        const seen = [];
        document.addEventListener('pantheon:tool-approval', (e) => seen.push(e.detail.decision));
        const card = renderAskUserCard(approvalPayload({
          effect_label: 'Can permanently delete or overwrite',
          action: { tool: %r, content: %r, digest: 'abc123' },
          options: [
            { label: 'Allow for this task', value: 'approve_task' },
            { label: 'Allow for this chat', value: 'approve' },
            { label: 'Deny', value: 'deny' },
          ],
        }), { root: root(), brief: true, focus: false, scroll: false });
        const buttons = card.querySelectorAll('.ask-user-option');
        const target = card.querySelector('.ask-user-target');
        const out = {
          question: card.querySelector('.ask-user-question').textContent,
          target: target ? target.textContent : null,
          buttons: buttons.map((b) => [b.textContent, b.dataset.decision]),
          dump: !!card.querySelector('.ask-user-option-desc'),
          effects: !!card.querySelector('.approval-effects'),
          other: !!card.querySelector('.ask-user-other'),
          words: card.textContent.length,
        };
        buttons[0].click();
        out.seen = seen;
        console.log(JSON.stringify(out));
    """ % (tool, content), card_sandbox)


def test_a_write_asks_yes_or_no_and_names_only_the_file(card_sandbox):
    o = _brief(card_sandbox, "home/keystone/index.html\n" + BODY)
    assert o["question"] == "Let it change index.html?"
    assert o["target"] == "write_file · home/keystone/index.html"
    assert o["buttons"] == [["Yes", "approve_task"], ["No", "deny"]]
    assert o["dump"] is False and o["effects"] is False and o["other"] is False
    assert "line 399" not in str(o) and o["words"] < 200, "the file's body is in the card"
    assert o["seen"] == ["approve_task"]


def test_a_json_write_names_its_path(card_sandbox):
    o = _brief(card_sandbox, '{"path": "src/app.py", "content": "print(1)\\n" }')
    assert o["question"] == "Let it change app.py?"
    assert o["target"] == "write_file · src/app.py"


def test_another_tool_names_its_first_line(card_sandbox):
    o = _brief(card_sandbox, "rm -rf build\necho done", tool="bash")
    assert o["question"] == "Let it run bash?"
    assert o["target"] == "bash · rm -rf build"
    assert o["buttons"] == [["Yes", "approve_task"], ["No", "deny"]]


def test_the_main_chat_keeps_its_full_card(card_sandbox):
    o = _card("""
        const card = renderAskUserCard(approvalPayload({ action: { tool: 'write_file', content: 'a.txt\\nbody' } }),
                                       { root: root(), focus: false, scroll: false });
        console.log(JSON.stringify({ dump: !!card.querySelector('.ask-user-option-desc'),
                                     brief: card.className.includes('brief') }));
    """, card_sandbox)
    assert o == {"dump": True, "brief": False}


def test_the_code_chat_asks_for_the_brief_card():
    src = (ROOT / "static/js/codeChat.js").read_text()
    body = src[src.index("function _drawAsk("):]
    body = body[: body.index("\n  }\n")]
    assert "brief: true" in body


def test_focus_never_scrolls_the_window():
    src = (ROOT / "static/js/chatRenderer.js").read_text()
    tail = src[src.index("function mountQuestionCard("):]
    tail = tail[: tail.index("\n}\n")]
    assert "card.focus({ preventScroll: true })" in tail
    assert "card.focus()" not in tail


def _rule(css, selector):
    m = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


def test_the_pane_keeps_one_row_the_window_high_and_the_question_inside_it():
    css = (ROOT / "static/style.css").read_text()
    assert "grid-template-rows: minmax(0, 1fr)" in _rule(css, ".cde-main")
    assert "overflow: hidden" in _rule(css, ".cde-chat")
    ask = _rule(css, ".cde-chat-ask")
    for part in ("flex-shrink: 1", "min-height: 0", "max-height: 50%", "overflow-y: auto"):
        assert part in ask, part
    card = _rule(css, ".cde-chat-ask .ask-user-card")
    assert "max-width: none" in card and "width: auto" in card
    # No later rule gives the pane its rows back.
    assert len(re.findall(r"\.cde-main[^{]*\{[^}]*grid-template-rows", css)) == 1
