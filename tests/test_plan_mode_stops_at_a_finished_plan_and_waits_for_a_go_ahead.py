# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2446` — Plan mode and Until done hand a finished plan to the person.

Panick: "when the agent finalizes a plan, in plan mode... and "until done" is
ticked - the chat auto-sends the "continue until complete.." message but never
flips it into build mode to execute said plan." He asked for "I have reviewed
the plan and concur" or "Make changes", and then: "The model must run QA in
the VM as well with the mock deployment.. and on any imperfections or errors,
circle back and patch/fix them".

Driven under node (`static/js/codeChatModel.js`), and the chat's wiring read.
Pinned:

  * a reply with numbered steps under a Plan heading, or ending in
    `Next step: none` or a step that says to implement, is a finished plan;
    prose with no steps, or one stray step, is not;
  * a chain in Plan mode stops at a finished plan with `planned`, but not on a
    run that failed, dropped, or was cut at the step limit;
  * Plan mode's own continuation keeps planning and is drawn as a line like
    Build's; the go-ahead message says to execute, mock-deploy in the VM,
    inspect it visually, run QA, fix and re-run until clean, and ask only
    before a destructive or design-shifting step;
  * the chat shows the gate under a finished plan, the concur button switches
    to Build and runs the plan as a chain, and Make changes stays in Plan.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import * as M from './codeChatModel.js';
const out = {};
const R = (t) => M.planReady(t, M.nextStepOf(t));
out.ready = [
  '## Plan\n1. Add the route\n2. Wire the button\n3. Test it',
  '**Plan:**\n1) one\n2) two',
  'Here is what I found.\n\n1. Change a\n2. Change b\n\nNext step: none',
  '1. Change a\n2. Change b\n\nNext step: Implement step 1',
  'I read the files and need to look at the router next.\n\nNext step: Read routes.py',
  '## Plan\n1. Only one step',
  'No steps at all, just prose about a plan.',
  '',
].map(R);
const ok = { ok: true, done: true, stop: '', tools: 2, error: '' };
const step = { text: 'Implement step 1', done: false };
const S = (o) => M.shouldContinue(o);
out.c = {
  planned: S({ end: ok, step, planned: true }),
  notPlanned: S({ end: ok, step, planned: false }),
  failed: S({ end: { ok: false, done: true, error: 'boom' }, step, planned: true }),
  dropped: S({ end: { ok: true, done: false }, step, planned: true }),
  cut: S({ end: { ...ok, stop: 'rounds_exhausted' }, step, planned: true }),
  stopped: S({ end: ok, step, planned: true, stopped: true }),
};
out.cont = [M.UNTIL_PLAN_PROMPT, M.UNTIL_DONE_PROMPT, M.PLAN_GO_PROMPT].map(M.isContinuation);
out.planPrompt = M.UNTIL_PLAN_PROMPT;
out.go = M.PLAN_GO_PROMPT;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-chat-plan")
    shutil.copy(ROOT / "static" / "js" / "codeChatModel.js", d / "codeChatModel.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


@node
def test_a_finished_plan_is_told_from_work_in_progress(result):
    assert result["ready"] == [True, True, True, True, False, False, False, False]


@node
def test_a_plan_mode_chain_stops_at_the_plan_and_only_there(result):
    c = result["c"]
    assert c["planned"]["go"] is False and c["planned"]["planned"] is True
    assert c["notPlanned"]["go"] is True
    for k in ("failed", "dropped", "cut", "stopped"):
        assert not c[k].get("planned"), k
    assert c["dropped"]["go"] is True and c["dropped"]["resume"] is True
    assert c["cut"]["go"] is True


@node
def test_plan_mode_keeps_planning_and_the_go_ahead_runs_qa_in_the_vm(result):
    assert result["cont"] == [True, True, False]
    plan = result["planPrompt"].lower()
    assert "plan mode" in plan and "change nothing" in plan and "next step: none" in plan
    go = result["go"].lower()
    assert go.startswith("i've reviewed the plan and concur")
    for words in ("execute the plan to completion", "mock deployment in the vm", "visually",
                  "qa", "patch it", "again until", "destructive", "shifts the design"):
        assert words in go, words


def test_the_chat_gates_a_finished_plan_before_build():
    src = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
    assert "\"I've reviewed the plan and concur\"" in src and "'Make changes'" in src
    assert "planned: _plan && M.planReady(_replyOf(_turns), step)" in src
    keep = src[src.index("async function _keepGoing("):]
    assert "_plan ? M.UNTIL_PLAN_PROMPT : M.UNTIL_DONE_PROMPT" in keep
    assert keep.index("if (verdict.planned)") < keep.index("_paintGate();")
    approve = src[src.index("async function _approvePlan("):src.index("function _revisePlan(")]
    assert approve.index("_plan = false") < approve.index("_send(M.planGoPrompt(refs))")
    assert "_lsSet(PLAN_LS, false)" in approve and "_paintPlan()" in approve
    assert "_chain = { on: true" in approve
    revise = src[src.index("function _revisePlan("):]
    assert "_plan = false" not in revise[:400] and "input.focus()" in revise[:400]
    send = src[src.index("async function _send("):src.index("async function _afterRun(")]
    assert "planGate.hidden = true" in send
    assert "ask, planGate, changes" in src
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".cde-chat-plan-gate" in css and ".cde-chat-plan-gate[hidden]" in css
