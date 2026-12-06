# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2435` — the Code chat's next step, "continue until complete", and the
context meter.

Panick: the agent's next step should be "the next best recommended move as
well so the user can just tab-enter and keep it rolling", and "Continue until
complete" should go "until it literally cannot continue", waiting through a
compaction and carrying on. Then: "the compaction is going to be necessary
because we can't see how much context is used etc. in the IDE."

Driven under node (`static/js/codeChatModel.js`), not read. Pinned:

  * every workspace turn is asked to end with `Next step: …` or
    `Next step: none`, and the chat reads that line back the ways a model
    writes it (bold, a bullet, quotes), with `none` meaning done;
  * "continue until complete" and its everyday wordings start a chain, and
    a message that only mentions finishing does not;
  * a chain goes on after the step limit, the tool budget, a reply that is
    not the end, and a dropped connection (by reattaching, not resending);
    it stops when the agent says done, asks the person, the person presses
    Stop, a run fails, two runs in a row get nothing done (a loop the server
    broke counts as nothing), or the run ceiling is reached;
  * the chain's own message is known again on reload and drawn as a line, the
    numbering of the person's messages unchanged;
  * context is read against the window the next request is held to, system
    prompt and tools included, and compacted at 70% — not again on a chat a
    compaction found too short until it has grown.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.agent_loop import _workspace_coding_rules

ROOT = Path(__file__).resolve().parents[1]
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import * as M from './codeChatModel.js';
const out = {};
out.steps = [
  'Done.\n\nNext step: Add tests for the parser',
  'ok\n**Next step:** `Run the build`',
  '- Next step — "Wire the route"',
  'Next step: none',
  'Next step: None.',
  'text with no step',
  'Next step: first\nmore\nNext step: second',
  'Next step:',
].map(M.nextStepOf);
out.until = ['Continue until complete', 'fix the parser and keep going until it is done',
  'go until done', 'Run until everything is finished', 'carry on until the task is complete',
  'is it done?', 'tell me when complete', 'continue', 'wait until it is done'].map(M.untilDone);
const S = (o) => M.shouldContinue(o);
const ok = { ok: true, done: true, stop: '', tools: 3, error: '' };
out.c = {
  more: S({ end: ok, step: { text: 'x', done: false } }),
  noStep: S({ end: ok, step: null }),
  done: S({ end: ok, step: { text: '', done: true } }),
  limit: S({ end: { ...ok, stop: 'rounds_exhausted' }, step: { text: '', done: true } }),
  budget: S({ end: { ...ok, stop: 'budget_exceeded', tools: 0 }, step: null }),
  lost: S({ end: { ...ok, done: false }, step: null }),
  stopped: S({ end: ok, stopped: true }),
  asked: S({ end: ok, asked: true }),
  failed: S({ end: { ok: false, done: false, error: 'model unreachable' } }),
  errored: S({ end: { ...ok, error: 'boom' }, step: null }),
  idle1: S({ end: { ...ok, tools: 0 }, idle: 0 }),
  idle2: S({ end: { ...ok, tools: 0 }, idle: 1 }),
  loop: S({ end: { ...ok, stop: 'loop_breaker_triggered' }, idle: 1 }),
  max: S({ end: ok, runs: 60 }),
};
out.cont = M.isContinuation(M.UNTIL_DONE_PROMPT);
out.typed = M.isContinuation('please continue until the task is complete.');
out.turns = M.turnsOf([
  { role: 'user', content: 'fix it, continue until complete' }, { role: 'assistant', content: 'a' },
  { role: 'user', content: M.UNTIL_DONE_PROMPT }, { role: 'assistant', content: 'b' },
  { role: 'assistant', content: '**Chat compacted** — 4 messages summarized, 2 kept.', metadata: { compacted: true } },
  { role: 'user', content: 'next' },
]);
out.ctx = M.contextOf({ used_tokens: 9000, window_tokens: 32768, window_known: true, context_percent: 27.5,
  breakdown: { used_tokens: 24000, context_percent: 73.2 } });
out.ctx0 = M.contextOf({ used_tokens: 0, window_tokens: 0 });
out.need = [M.needsCompact(out.ctx), M.needsCompact(out.ctx, { floor: 30000 }),
  M.needsCompact({ pct: 69.9, used: 5, window: 10 }), M.needsCompact(out.ctx0), M.needsCompact(null)];
out.line = M.contextLine(out.ctx);
out.compacted = M.compactedLine({ summarized: 12, kept: 4, before: 81, after: 9 });
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-chat-next")
    shutil.copy(ROOT / "static" / "js" / "codeChatModel.js", d / "codeChatModel.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_every_workspace_turn_is_asked_for_its_next_step():
    rules = _workspace_coding_rules("/work/app")
    assert "`Next step: none`" in rules
    assert "Next step: <the one move you recommend next" in rules
    # And told that "continue until complete" ends on `none`, not on an offer.
    assert "continue until complete" in rules
    assert _workspace_coding_rules("") == ""


@node
def test_the_next_step_is_read_as_models_write_it(result):
    s = result["steps"]
    assert s[0] == {"text": "Add tests for the parser", "done": False}
    assert s[1] == {"text": "Run the build", "done": False}
    assert s[2] == {"text": "Wire the route", "done": False}
    assert s[3] == {"text": "", "done": True} and s[4] == {"text": "", "done": True}
    assert s[5] is None and s[7] is None
    # The last line wins: an earlier quoted one is not the reply's own.
    assert s[6]["text"] == "second"


@node
def test_continue_until_complete_is_heard_and_a_mention_is_not(result):
    assert result["until"] == [True, True, True, True, True, False, False, False, False]


@node
def test_a_chain_goes_on_only_while_there_is_work_it_can_do(result):
    c = result["c"]
    assert c["more"]["go"] and c["noStep"]["go"]
    assert not c["done"]["go"] and c["done"]["complete"]
    # Cut short by the server, a "done" in a half-written reply is not believed.
    assert c["limit"]["go"] and c["budget"]["go"]
    # A dropped connection reattaches to the run rather than starting another.
    assert c["lost"]["go"] and c["lost"]["resume"]
    for key in ("stopped", "asked", "failed", "errored", "idle2", "loop", "max"):
        assert not c[key]["go"], key
    assert c["idle1"]["go"] and c["idle1"]["idle"] == 1
    assert "waiting on your answer" in c["asked"]["why"]
    assert "model unreachable" in c["failed"]["why"]


@node
def test_the_chains_own_message_is_a_line_and_numbering_holds(result):
    assert result["cont"] is True and result["typed"] is False
    t = result["turns"]
    assert [x.get("note") for x in t] == [None, None, "continued", None, "compacted", None]
    assert [x["n"] for x in t if x["role"] == "user"] == [1, 2, 3]


@node
def test_context_is_read_against_the_real_window_and_compacted_at_seventy(result):
    ctx = result["ctx"]
    # The system prompt and tools count: the breakdown's figure, not history's.
    assert ctx == {"pct": 73.2, "used": 24000, "window": 32768, "known": True}
    assert result["ctx0"]["window"] == 0
    assert result["need"] == [True, False, False, False, False]
    assert "24,000 of 32,768 tokens" in result["line"] and "70%" in result["line"]
    assert result["compacted"] == "Context compacted: 12 older messages summarized, 4 kept, 81% → 9% of the window."


def test_the_code_chat_wires_tab_the_chain_and_the_meter():
    src = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
    # Tab in an empty box takes the step; the completion list keeps Tab first.
    tab = src.index("e.key === 'Tab' && !e.shiftKey")
    assert src.index("_takeComplete(_completeAt)") < tab
    assert "_takeNext();" in src[tab:tab + 300]
    # Room is made before a message goes, and a 409 (run still finishing) is waited out.
    send = src[src.index("async function _send("):src.index("async function _afterRun(")]
    assert send.index("await _compactIfFull()") < send.index("_stream(_form({ message }))")
    assert "e.status === 409" in src
    # The stream says how it ended: `[DONE]`, the server's stops, compaction.
    assert r"data: \[DONE\]" in src
    for ev in ("rounds_exhausted", "budget_exceeded", "compacted", "loop_breaker_triggered"):
        assert f"'{ev}'" in src
    # Reattaching after a drop uses the run's resume route, and Stop ends the chain.
    assert "/api/chat/resume/" in src
    assert "_stopAsked = true" in src[src.index("async function stop()"):]
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for cls in (".cde-chat-next", ".cde-chat-ctx", ".cde-chat-untildone"):
        assert cls in css
