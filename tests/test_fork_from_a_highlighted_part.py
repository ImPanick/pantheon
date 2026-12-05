# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2263`. Fork from a highlighted part of a message.

Panick (2026-12-03), after `B2260`–`B2262` let a highlight be replied to:
*"add highlight to fork as well"*.

What it was: selecting words in a message offered Reply alone. Forking meant
finding the reply's own Fork in its footer (`B1986`), and the fork opened with
an empty box, so the words that prompted it had to be selected again there.

What it is: a Fork pill sits beside Reply. It forks the chat through the
exchange the highlight sits in, which is the reply holding it, or the reply
that answered the person's own message holding it, and the fork opens with the
highlighted words already in its reply-to tray.

These cases run the shipped `static/js/replyQuotes.js` and `chat.js`'s
`forkFrom` on the suite's DOM shim (`Law 14`), as the `B1986` fork cases do:
which reply a highlight forks through, the pill pressed from a real selection
event, and the fork opening with the words in its tray after the chat switch
that empties a tray.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_one_typed_message_is_trimmed_by_identity_js import CHAT, REACTIONS, _PRE, _cut

ROOT = Path(__file__).resolve().parents[1]
REPLY_QUOTES = ROOT / "static" / "js" / "replyQuotes.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


@pytest.fixture(scope="module")
def dom_dir(tmp_path_factory):
    """The suite's DOM shim, with the tree walks a selection needs:
    `nextElementSibling` (which reply follows a message), and `nodeType`,
    `closest` and `contains` (which message a selection sits in), as a browser
    has them."""
    import test_tool_effect_surfaces_js as harness

    directory = tmp_path_factory.mktemp("highlightfork")
    (directory / "dom.js").write_text(harness._DOM)
    (directory / "shim.js").write_text(
        "import { installDom, Node } from './dom.js';\n"
        "export const document = installDom();\n"
        "const sib = (step) => function () {\n"
        "  const kids = this.parentNode ? this.parentNode.children : [];\n"
        "  const at = kids.indexOf(this) + step;\n"
        "  return at >= 0 && at < kids.length ? kids[at] : null;\n"
        "};\n"
        "Object.defineProperty(Node.prototype, 'previousElementSibling', { get: sib(-1) });\n"
        "Object.defineProperty(Node.prototype, 'nextElementSibling', { get: sib(1) });\n"
        "Node.prototype.closest = function (sel) {\n"
        "  for (let n = this; n && n.tagName !== '#DOCUMENT'; n = n.parentNode) if (n.matches(sel)) return n;\n"
        "  return null;\n"
        "};\n"
        "Object.defineProperty(Node.prototype, 'nodeType', { get() { return this.tagName === '#TEXT' ? 3 : 1; } });\n"
        "Object.defineProperty(Node.prototype, 'parentElement', { get() { return this.parentNode; } });\n"
        "Node.prototype.contains = function (other) {\n"
        "  for (let n = other; n; n = n.parentNode) if (n === this) return true;\n"
        "  return false;\n"
        "};\n")
    return directory


_FORK = ((CHAT, "async function forkFrom("), (REACTIONS, "function replyIdFor("))
_QUOTES = ("const replyQuotes = (await import(%s)).default;\n"
           % json.dumps(REPLY_QUOTES.as_uri()))


def _run(dom_dir: Path, script: str, extra=()) -> dict:
    body = _PRE.replace("__SOURCE__", _cut(extra)) + _QUOTES + script
    out = subprocess.run(["node", "--input-type=module"], input=body, capture_output=True,
                         text=True, cwd=dom_dir, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


# ── which reply a highlight forks through ──────────────────────────────────

def test_a_highlight_forks_through_the_whole_exchange_it_sits_in(dom_dir):
    """Two agent turns as the browser draws them (each reply a holder and the
    step its footer sits under), then a question still being answered."""
    out = _run(dom_dir, """
        const u1 = bubble('msg msg-user', 'first question');
        const h1 = bubble('msg msg-ai');
        const s1 = bubble('msg msg-ai msg-continuation', 'first answer');
        const u2 = bubble('msg msg-user', 'second question');
        const h2 = bubble('msg msg-ai');
        const u3 = bubble('msg msg-user', 'third question');
        bubble('msg msg-ai streaming', 'half an answer');
        const u4 = bubble('msg msg-user', 'a question with no answer yet');
        const name = (el) => (el === s1 ? 's1' : el === h2 ? 'h2' : el === null ? null : 'other');
        console.log(JSON.stringify({
          inReplyHolder: name(replyQuotes.forkTarget(h1)),
          inReplyStep: name(replyQuotes.forkTarget(s1)),
          inOwnMessage: name(replyQuotes.forkTarget(u1)),
          inSecondMessage: name(replyQuotes.forkTarget(u2)),
          answerStillStreaming: name(replyQuotes.forkTarget(u3)),
          noAnswerYet: name(replyQuotes.forkTarget(u4)),
        }));
    """)
    # A highlight in a reply forks through that whole reply, not the part of
    # it the highlight happens to sit in, and never into the next question.
    assert out["inReplyHolder"] == "s1"
    assert out["inReplyStep"] == "s1"
    # A highlight in the person's own message forks through the reply to it.
    assert out["inOwnMessage"] == "s1"
    assert out["inSecondMessage"] == "h2"
    # Nothing to fork through while the reply is written, or before it starts.
    assert out["answerStillStreaming"] is None
    assert out["noAnswerYet"] is None


# ── the pill, from a real selection ────────────────────────────────────────

_SELECT = r"""
globalThis.addEventListener = () => {};
globalThis.innerWidth = 1280;
globalThis.innerHeight = 860;
globalThis.matchMedia = () => ({ matches: false });
const tray = document.createElement('div');
tray.id = 'reply-quotes';
document.body.appendChild(tray);
document.getElementById = (id) => (id === 'chat-history' ? box : id === 'reply-quotes' ? tray : null);
let selection = null;
let cleared = 0;
document.getSelection = () => selection;
/** Select a bubble's words as a drag does, and wait for the pills. */
async function select(el, words) {
  const body = el.querySelector('.body');
  selection = {
    isCollapsed: false, rangeCount: 1,
    toString: () => words,
    getRangeAt: () => ({ commonAncestorContainer: body,
      getBoundingClientRect: () => ({ top: 300, bottom: 320, left: 200, width: 120, height: 20 }) }),
    removeAllRanges: () => { cleared += 1; selection = null; },
  };
  document.dispatchEvent(new Event('selectionchange'));
  await new Promise((r) => setTimeout(r, 250));
}
const forked = [];
window.chatModule = { forkFrom: (el, opts) => { forked.push({ el, opts }); } };
replyQuotes.initReplyQuotes(document);
const bar = document.body.querySelector('.reply-quote-bar');
// The shim reads no `:not()`: Reply is the pill that is not Fork.
const pill = (which) => bar.querySelectorAll('.reply-quote-pop')
  .find((b) => b.classList.contains('reply-quote-fork') === (which === 'fork'));
const pills = () => ({ bar: !bar.hidden, reply: !pill('reply').hidden, fork: !pill('fork').hidden });
const press = (which) => (pill(which).listeners.click || [])
  .forEach((fn) => fn({ preventDefault() {}, stopPropagation() {} }));
"""


def test_the_fork_pill_sits_beside_reply_and_forks_with_the_words(dom_dir):
    out = _run(dom_dir, _SELECT + """
        const u1 = bubble('msg msg-user', 'Help me plan a parser');
        bubble('msg msg-ai');
        const answer = bubble('msg msg-ai msg-continuation', 'Build the tree from those tokens.');
        const later = bubble('msg msg-user', 'Thanks');
        const out = { before: pills() };
        await select(answer, 'Build the tree');
        out.onReply = pills();
        press('fork');
        out.afterFork = pills();
        out.forkedThrough = forked.map((f) => (f.el === answer ? 'answer' : 'other'));
        out.quote = forked[0] && forked[0].opts.quote;
        out.cleared = cleared;
        // The person's own message forks through the reply that answered it.
        await select(u1, 'plan a parser');
        out.onOwn = pills();
        press('fork');
        out.ownThrough = forked[1].el === answer;
        out.ownQuote = forked[1].opts.quote;
        // The tray is untouched by a fork: the words go to the fork's own tray.
        out.trayHere = replyQuotes.list();
        // The newest message, unanswered: Reply, and no Fork to offer.
        bubble('msg msg-ai', 'You are welcome.');
        const last = bubble('msg msg-user', 'One more thing');
        await select(last, 'One more');
        out.onUnanswered = pills();
        console.log(JSON.stringify(out));
    """)
    assert out["before"]["bar"] is False
    assert out["onReply"] == {"bar": True, "reply": True, "fork": True}
    assert out["afterFork"]["bar"] is False
    assert out["forkedThrough"] == ["answer"]
    assert out["quote"] == {"role": "assistant", "text": "Build the tree"}
    assert out["cleared"] == 1, "the selection is let go once the fork starts"
    assert out["onOwn"] == {"bar": True, "reply": True, "fork": True}
    assert out["ownThrough"] is True
    assert out["ownQuote"] == {"role": "user", "text": "plan a parser"}
    assert out["trayHere"] == []
    assert out["onUnanswered"] == {"bar": True, "reply": True, "fork": False}


def test_reply_still_puts_the_words_in_this_chats_tray(dom_dir):
    """`B2260` unchanged beside the new pill: Reply forks nothing."""
    out = _run(dom_dir, _SELECT + """
        bubble('msg msg-user', 'Help me plan a parser');
        const answer = bubble('msg msg-ai', 'Build the tree from those tokens.');
        await select(answer, 'Build the tree');
        press('reply');
        console.log(JSON.stringify({ tray: replyQuotes.list(), forked: forked.length, bar: !bar.hidden }));
    """)
    assert out == {"tray": [{"role": "assistant", "text": "Build the tree"}], "forked": 0, "bar": False}


# ── the fork opens with the words in its tray ──────────────────────────────

_FORKED = ("reply = { ok: true, status: 200, json: async () => ({ id: 'fork-1', name: 'Fork: Parser' }) };\n"
           # A chat change empties the tray (`pantheon:session-changed`), as
           # opening the fork does in the app.
           "sessionModule.selectSession = async (id) => { opened.push(id); replyQuotes.clear(); };\n"
           "globalThis.matchMedia = () => ({ matches: false });\n")


def test_the_fork_opens_with_the_highlight_in_its_tray(dom_dir):
    out = _run(dom_dir, _FORKED + """
        replyQuotes.add('assistant', 'a quote left in the old chat');
        bubble('msg msg-user', 'Help me plan a parser').dataset.dbId = 'row-0';
        const answer = bubble('msg msg-ai', 'Build the tree from those tokens.');
        answer.dataset.dbId = 'row-1';
        await forkFrom(answer, { quote: { role: 'assistant', text: 'Build the tree' } });
        console.log(JSON.stringify({ posted, opened, toasts, tray: replyQuotes.list() }));
    """, extra=_FORK)
    assert [p["body"] for p in out["posted"]] == [{"through_msg_id": "row-1"}]
    assert out["opened"] == ["fork-1"]
    assert out["toasts"] == ["Forked → Parser"]
    # The fork's tray holds the highlight, and only it.
    assert out["tray"] == [{"role": "assistant", "text": "Build the tree"}]


def test_a_refused_fork_leaves_the_tray_alone(dom_dir):
    out = _run(dom_dir, """
        reply = { ok: false, status: 404, sentence: 'That message is no longer in this chat — reload and try again.' };
        bubble('msg msg-user', 'a question').dataset.dbId = 'row-0';
        const answer = bubble('msg msg-ai', 'an answer');
        answer.dataset.dbId = 'row-1';
        await forkFrom(answer, { quote: { role: 'assistant', text: 'an answer' } });
        console.log(JSON.stringify({ shown, opened, tray: replyQuotes.list() }));
    """, extra=_FORK)
    assert out["shown"] == ["That message is no longer in this chat — reload and try again."]
    assert out["opened"] == []
    assert out["tray"] == []


def test_a_reply_s_own_fork_still_opens_an_empty_tray(dom_dir):
    """`B1986`'s Fork in a reply's footer passes no quote."""
    out = _run(dom_dir, _FORKED + """
        bubble('msg msg-user', 'a question').dataset.dbId = 'row-0';
        const answer = bubble('msg msg-ai', 'an answer');
        answer.dataset.dbId = 'row-1';
        await forkFrom(answer);
        console.log(JSON.stringify({ opened, tray: replyQuotes.list() }));
    """, extra=_FORK)
    assert out == {"opened": ["fork-1"], "tray": []}
