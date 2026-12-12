# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2540` and `B2541` — Stop stops, waiting messages can be steered, edited
and deleted, and the grey next step is always offered.

Panick (2026-12-12): *"Stop button doesn't work. Queued messages should be
able to be forced in order to 'Steer' convo/goal/context."* Then *"There
should be a way to delete select queued messages too"*, *"and edit"*. And:
the Code chat *"doesn't have the 'recommended next step' pre-filled prompt"*.

Found: the server's stop cancels the run (`B965`), but the Code chat sent the
next waiting message the moment the stopped run ended, so the work went on;
and a Stop pressed before the stream started aimed at the last run's id and
was lost. The next step showed only when the reply wrote a `Next step:` line,
which local models often leave out.

Driven under node (`static/js/codeChatModel.js`) for the rules, and read from
`static/js/codeChat.js` for where they are used.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import * as M from './codeChatModel.js';
const out = {};
const A = (o) => M.afterRunQueue(o).send;
out.after = {
  empty: A({ queued: 0 }), plain: A({ queued: 2 }), stopped: A({ queued: 2, stopped: true }),
  asked: A({ queued: 1, asked: true }), steered: A({ queued: 3, stopped: true, steered: true }),
  steeredEmpty: A({ queued: 0, steered: true }),
};
const q = ['one', 'two', 'three'];
out.take = M.queueTake(q, 1);
out.takeBad = M.queueTake(q, 7);
out.first = M.queueFirst(q, 2);
out.firstBad = M.queueFirst(q, -1);
out.edit = M.queueEdit(q, 0, 'ONE');
out.editEmpty = M.queueEdit(q, 1, '   ');
out.editBad = M.queueEdit(q, 9, 'x');
out.untouched = q;
const reply = [{ role: 'user', text: 'go' }, { role: 'assistant', text: 'Built it.' }];
const W = (o) => M.wantsNextStep(o);
out.wants = {
  none: W({ turns: reply }),
  hasStep: W({ turns: reply, step: { text: 'Run the tests', done: false } }),
  done: W({ turns: reply, step: { text: '', done: true } }),
  busy: W({ turns: reply, busy: true }),
  asked: W({ turns: reply, asked: true }),
  userLast: W({ turns: [{ role: 'user', text: 'hi' }] }),
  note: W({ turns: [{ role: 'assistant', text: 'Stopped.', note: true }] }),
  blank: W({ turns: [{ role: 'assistant', text: '  ' }] }),
  empty: W({ turns: [] }),
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-chat-queue")
    shutil.copy(ROOT / "static" / "js" / "codeChatModel.js", d / "codeChatModel.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def _fn(name: str) -> str:
    start = re.search(rf"\n  (?:async )?function {name}\(", CHAT).start()
    nxt = re.search(r"\n  (?:async )?function \w+\(", CHAT[start + 5:])
    return CHAT[start: start + 5 + (nxt.start() if nxt else len(CHAT))]


@node
def test_nothing_waiting_goes_out_behind_a_stop(result):
    a = result["after"]
    assert a["empty"] == -1
    assert a["plain"] == 0          # an ordinary end sends the next one
    assert a["stopped"] == -1       # a Stop holds the queue for the person
    assert a["asked"] == -1         # so does a question to them
    assert a["steered"] == 0        # a Steer's Stop sends the one it was for
    assert a["steeredEmpty"] == -1


@node
def test_waiting_messages_are_taken_put_first_and_edited(result):
    assert result["take"] == {"queue": ["one", "three"], "item": "two"}
    assert result["takeBad"] == {"queue": ["one", "two", "three"], "item": None}
    assert result["first"] == ["three", "one", "two"]
    assert result["firstBad"] == ["one", "two", "three"]
    assert result["edit"] == ["ONE", "two", "three"]
    assert result["editEmpty"] == ["one", "three"]   # edited to nothing: deleted
    assert result["editBad"] == ["one", "two", "three"]
    assert result["untouched"] == ["one", "two", "three"]   # never in place


@node
def test_the_next_step_is_asked_for_only_when_the_reply_named_none(result):
    w = result["wants"]
    assert w["none"] is True
    for key in ("hasStep", "done", "busy", "asked", "userLast", "note", "blank", "empty"):
        assert w[key] is False, key


def test_stop_holds_until_the_run_ends_and_is_not_lost_before_it_starts():
    stop = _fn("stop")
    assert "_stopPending = true;" in stop and "await _postStop();" in stop
    assert "stopBtn.textContent = 'Stopping…';" in stop
    post = _fn("_postStop")
    assert "if (!_sid || !_runId) return false;" in post
    assert "'X-Pantheon-Run-Id': _runId" in post
    stream = _fn("_streamOnce")
    assert "_runId = '';" in stream and "if (_stopPending) _postStop();" in stream
    assert "Stopped before the message went out." in CHAT


def test_a_stopped_run_sends_nothing_on_and_starts_no_review():
    after = _fn("_afterRun")
    assert "const stopped = _stopPending && !_steerAfterStop;" in after
    assert "if (!steered && _chain.on && await _keepGoing(step)) return;" in after
    i_stop, i_review = after.index("if (stopped) {"), after.index("await _startReview()")
    assert i_stop < i_review   # the return on a Stop comes before any review
    assert "Send now, Edit or Delete." in after
    assert "M.afterRunQueue({ queued: _queue.length, stopped: _queueHeld" in after


def test_each_waiting_message_has_steer_edit_and_delete():
    paint = _fn("_paintQueue")
    assert "_busy ? 'Steer' : 'Send now'" in paint
    assert "Stop the step the agent is on and send this message now" in paint
    assert "opts.btn('Edit'," in paint and "'cde-chat-q-edit'" in paint
    assert "Delete waiting message ${i + 1}" in paint
    assert "M.queueEdit(_queue, i, _editDraft)" in paint
    steer = _fn("_steerQueued")
    assert "_queue = M.queueFirst(_queue, i);" in steer
    assert "_steerAfterStop = true;" in steer and "await _postStop();" in steer
    for cls in (".cde-chat-q-n", ".cde-chat-q-act", ".cde-chat-q-del", ".cde-chat-q-edit"):
        assert cls + " {" in CSS


def test_a_reply_without_a_next_step_gets_one_from_the_chats_model():
    nxt = _fn("_paintNext")
    assert "M.wantsNextStep({ step, busy: _busy, asked: !!ask.firstChild, turns: _turns })" in nxt
    assert "opts.api('/api/chat/next-step', { method: 'POST', body: { session_id: sid } })" in nxt
    assert "ticket !== _nextAsk" in nxt          # an older answer is dropped
    assert "_suggested = { sid, after, text };" in nxt
    assert "_paintNext(step, { ask: !stopped });" in CHAT
