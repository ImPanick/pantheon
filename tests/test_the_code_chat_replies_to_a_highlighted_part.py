# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2437` — reply to a highlighted part, in the Code window's agent.

Panick (2026-12-06): "the IDE's 'click to highlight' reply-to needs to be a
thing". The main chat has had it since `B2260`–`B2263`: select words in a
message, Reply puts them in the box's tray, and the next message carries them
as a quote the model reads; Fork copies the chat through that exchange and
opens it with the words waiting.

What it was: selecting words in the Code chat did nothing. The main chat's
tray and pills were one per page, tied to `#chat-history` and `#message`.

What it is: the same module, made so any chat can have its own
(`createQuoteTray`, `createQuoteBar`); the main chat runs on them unchanged,
and the Code chat has a tray in its box and pills over its log. A message
goes with the passages folded in the main chat's words, its bubble draws
them as cards, and Fork goes through the reply the highlight sits in (or
that answered it) into a new chat of the project's.

Pinned here: the trays keep apart; the main chat's functions still drive one
tray; the Code chat's turns carry the row ids a fork names, and which reply a
highlight forks through (run under node); and the Code chat's wiring (read).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
CHAT = (JS / "codeChat.js").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
globalThis.document = { getElementById: () => null };
const fired = [];
globalThis.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } };
globalThis.window = { dispatchEvent: (e) => fired.push([e.type, e.detail.count]) };
const q = (await import('./replyQuotes.js')).default;
const M = await import('./codeChatModel.js');
const out = {};

const changes = [];
const a = q.createQuoteTray({ onChange: (n) => changes.push(n) });
const b = q.createQuoteTray();
out.addA = a.add('assistant', '  Build the tree  ');
out.repeat = a.add('assistant', 'Build the tree');
out.addUser = a.add('user', 'my own words');
out.empty = a.add('assistant', '   ');
b.add('assistant', 'only in b');
out.a = a.list();
out.b = b.list();
out.changes = [...changes];
let full = q.createQuoteTray();
for (let i = 0; i < q.MAX_QUOTES + 2; i += 1) full.add('assistant', 'p' + i);
out.fullCount = full.count();
a.remove(0);
out.afterRemove = a.list();
a.restore([{ role: 'assistant', text: 'x' }, { role: 'user', text: 'y' }]);
out.restored = a.list();
a.clear();
out.cleared = a.count();
// The main chat's tray: the module's own functions, apart from the others,
// still telling the page how many wait.
out.mainAdd = q.add('assistant', 'main passage');
out.mainList = q.list();
out.bAfterMain = b.count();
q.clear();
out.mainCleared = q.count();
out.fired = fired;
// What the Code chat sends with a tray, and reads back.
out.sent = q.withQuotes('Why this way?', [{ role: 'assistant', text: 'Build the tree' }]);
out.back = q.splitQuotes(out.sent);

const history = [
  { role: 'user', content: 'Make a parser', metadata: { _db_id: 11 } },
  { role: 'assistant', content: 'Step one', metadata: { _db_id: 12 } },
  { role: 'assistant', content: 'Step two', metadata: { _db_id: 13 } },
  { role: 'user', content: 'Now tests', metadata: { _db_id: 14 } },
  { role: 'assistant', content: 'Writing', metadata: {} },
  { role: 'user', content: 'And docs', metadata: { _db_id: 16 } },
];
const turns = M.turnsOf(history);
out.ids = turns.map((t) => t.id || '');
out.fork = [0, 1, 2, 3, 4, 5, -1, 9, 'x'].map((i) => M.forkThrough(turns, i));
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-chat-quotes")
    shutil.copy(JS / "replyQuotes.js", d / "replyQuotes.js")
    shutil.copy(JS / "codeChatModel.js", d / "codeChatModel.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    got = subprocess.run([shutil.which("node"), "run.mjs"], cwd=d, capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


@node
def test_each_chat_keeps_its_own_tray(result):
    r = result
    assert r["addA"] is True and r["repeat"] is False and r["addUser"] is True and r["empty"] is False
    assert r["a"] == [{"role": "assistant", "text": "Build the tree"}, {"role": "user", "text": "my own words"}]
    assert r["b"] == [{"role": "assistant", "text": "only in b"}]
    assert r["changes"] == [1, 2]
    assert r["fullCount"] == 6
    assert r["afterRemove"] == [{"role": "user", "text": "my own words"}]
    assert r["restored"] == [{"role": "assistant", "text": "x"}, {"role": "user", "text": "y"}]
    assert r["cleared"] == 0


@node
def test_the_main_chat_still_drives_one_tray_of_its_own(result):
    r = result
    assert r["mainAdd"] is True
    assert r["mainList"] == [{"role": "assistant", "text": "main passage"}]
    assert r["bAfterMain"] == 1, "the main chat's tray is not another chat's"
    assert r["mainCleared"] == 0
    # Only the main chat's tray tells the page; a Code chat's tray says nothing there.
    assert r["fired"] == [["pantheon:reply-quotes", 1], ["pantheon:reply-quotes", 0]]


@node
def test_a_message_carries_its_passages_and_reads_back(result):
    r = result
    assert r["sent"].startswith("↪ Replying to this part of your reply:\n> Build the tree\n\n")
    assert r["sent"].endswith("Why this way?")
    assert r["back"] == {"quotes": [{"role": "assistant", "text": "Build the tree"}], "body": "Why this way?"}


@node
def test_a_highlight_forks_through_the_reply_it_sits_in_or_that_answered_it(result):
    r = result
    assert r["ids"] == ["11", "12", "13", "14", "", "16"]
    # In the person's message: the reply that answered it (its last part).
    # In a reply: through that reply, all of its parts. A reply not saved yet,
    # or a message nothing has answered: no fork.
    assert r["fork"] == ["13", "13", "13", "", "", "", "", "", ""]


def test_the_code_chat_has_a_tray_and_pills_of_its_own():
    assert re.search(r"import \{[^}]*createQuoteTray[^}]*createQuoteBar[^}]*\} from './replyQuotes\.js'", CHAT)
    assert "createQuoteTray({ tray: quoteBox, input })" in CHAT
    assert "form.append(complete, nextRow, quoteBox, input, row)" in CHAT
    bar = CHAT[CHAT.index("createQuoteBar(document, {"):]
    bar = bar[:bar.index("});") + 3]
    assert "pick: _quoteTarget" in bar and "scrollers: [log]" in bar
    assert "canFork: (t) => !_busy && !!M.forkThrough(_turns, t.at)" in bar
    pick = CHAT[CHAT.index("function _quoteTarget"):CHAT.index("async function _forkAt")]
    # Only this chat's log, only a finished message's words, never the tools list.
    assert "log.contains(el)" in pick and "cde-msg-live" in pick and ".cde-tools" in pick
    assert "node.hidden" in pick


def test_a_message_goes_with_the_passages_and_a_command_leaves_them():
    sub = CHAT[CHAT.index("form.addEventListener('submit'"):CHAT.index("/* ── reply to a highlighted part")]
    assert "intent.kind === 'message'" in sub
    assert "withQuotes(intent.text, quotes.list())" in sub and "quotes.clear()" in sub
    assert "_send(folded, folded)" in sub
    # The person's own words name the chat, label the checkpoint and decide
    # "until done"; a quoted reply that says "continue until complete" does not.
    send = CHAT[CHAT.index("async function _send"):CHAT.index("async function _afterRun")]
    assert "const words = splitQuotes(intent.text).body;" in send
    assert "M.untilDone(words)" in send and "M.untilDone(intent.text)" not in send
    # @references are read from what was typed, not from a quoted passage.
    assert "M.parseRefs(splitQuotes(text).body)" in CHAT


def test_the_bubble_draws_the_passages_and_the_queue_names_them():
    draw = CHAT[CHAT.index("function _drawTurn"):CHAT.index("function _drawAll")]
    assert "splitQuotes(shown)" in draw and "renderQuoteCards(split.quotes)" in draw
    assert "b.dataset.turn = String(at)" in draw
    assert "`Next: ${queueLabel(q)}`" in CHAT


def test_fork_opens_a_new_chat_of_the_project_with_the_words_waiting():
    fork = CHAT[CHAT.index("async function _forkAt"):CHAT.index("createQuoteBar(document, {")]
    assert "/fork`, { method: 'POST', body: { through_msg_id: through } }" in fork
    assert fork.index("await _switchTo(got.id)") < fork.index("quotes.add(target.role, target.text)"), \
        "the switch empties the tray, so the words go in after it"
    assert "_saveChats(c)" in fork
    # A tray belongs to its chat and its project.
    switch = CHAT[CHAT.index("async function _switchTo"):CHAT.index("async function _newSession")]
    assert "quotes.clear()" in switch
    proj = CHAT[CHAT.index("async function setProject"):CHAT.index("async function _loadAgents")]
    assert "quotes.clear()" in proj


def test_the_cards_are_drawn_in_the_code_chat_as_in_the_main_one():
    css = (ROOT / "static" / "cockpit.css").read_text(encoding="utf-8")
    for part in (".reply-quote-cards", ".reply-quote", ".reply-quote-who", ".reply-quote-text"):
        assert f"html.cockpit .cde-msg-user {part}" in css
    assert "html.cockpit .cde-chat .reply-quotes.cde-chat-quotes" in css
