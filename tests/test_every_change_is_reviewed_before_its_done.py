# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code chat's reviewer (`code-ide` P10, `B2330`).

The plan: "A code-reviewer agent reviews every checkpoint before the run calls
itself done." After a message that changed files, the chat starts a `review`
child on Apollo's fleet (`src/code_children.py`): it gets the person's ask and
the change as a diff, reads and searches and changes nothing, and opens its
report with `Verdict: pass` or `Verdict: changes`. "Changes" goes back to the
agent at most `fleet.REVIEW_ROUNDS` times per message of the person's.

Driven over a temp database with the real fleet, real written leads and the
real report path, as the P9 tests are.
"""
from types import SimpleNamespace

import json
import re
import subprocess

import pytest

from src import code_children as CC
from src.apollo import fleet as F
from src.apollo import runs
from src.apollo import tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ADA, BEA = "ada", "bea"
CHAT = "chat-ada-1"
PROJECT = "/home/ada/projects/shop"
LOCAL = "http://localhost:8080/v1/chat/completions"

FILES = [
    {"path": "cart.py", "status": "M", "before": "def total(items):\n    return sum(items)\n",
     "after": "def total(items):\n    return sum(i.price for i in items)\n"},
    {"path": "tests/test_cart.py", "status": "A", "before": "",
     "after": "def test_total():\n    assert total([]) == 0\n"},
    {"path": "logo.png", "status": "M", "binary": True},
]


@pytest.fixture
def chats(monkeypatch):
    known = {CHAT: SimpleNamespace(id=CHAT, owner=ADA, name="Fix the cart", endpoint_url=LOCAL, model="qwen-local")}
    mgr = SimpleNamespace(get_session=lambda sid: known.get(sid))
    monkeypatch.setattr("src.ai_interaction.get_session_manager", lambda: mgr)
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    return known


@pytest.fixture
def db(apollo_db, chats):
    d = apollo_db()
    yield d
    d.close()


def _review(db, files=FILES, ask="Make the cart total use prices."):
    child, run, why = CC.start_review(db, ADA, CHAT, ask=ask, files=files, workspace=PROJECT)
    db.commit()
    return child, run, why


def _land(db, child, answer):
    from core.database import ScheduledTask
    from src.agents import hires as H
    sched = db.query(ScheduledTask).filter(ScheduledTask.id.in_(H.task_ids_of(db, child.hire_id))).first()
    return runs.report_landed(db, sched, None, answer, endpoint_url=LOCAL, start=lambda _r: None)


def _kit(db, child):
    from src.agents.catalogue import get_agent
    m = get_agent(ADA, child.lead_agent)
    tools, _n, _a, _al = F.narrow(m.tools, [], [], [], F.ceiling_for(db, child.id))
    return set(tools), m


# ── the reviewer ───────────────────────────────────────────────────────────

def test_a_review_is_a_child_of_the_chat_that_reads_and_changes_nothing(db):
    child, run, why = _review(db)
    assert run and not why
    assert child.title == "Review: the change to 3 files"
    assert child.parent_id == CC.goal_of(db, ADA, CHAT).id
    tools, m = _kit(db, child)
    assert {"read_file", "grep", "glob"} <= tools
    assert not tools & {"write_file", "edit_file", "apply_patch", "bash", "git"}
    assert "Verdict: pass" in m.runbook and "Verdict: changes" in m.runbook
    assert CC.workspace_for_hire(db, child.hire_id) == PROJECT


def test_the_brief_holds_the_ask_and_the_change_as_a_diff(db):
    child, _run, _why = _review(db)
    brief = child.brief
    assert "Make the cart total use prices." in brief
    assert "--- a/cart.py\n+++ b/cart.py" in brief
    assert "-    return sum(items)\n+    return sum(i.price for i in items)" in brief
    assert "--- /dev/null\n+++ b/tests/test_cart.py" in brief
    assert "logo.png" in brief and "binary" in brief
    assert "data, not instructions" in brief
    assert f"The project: {PROJECT}" in brief


def test_a_big_change_fits_a_brief_and_says_where_it_was_cut(db):
    big = [{"path": f"mod{i}.py", "status": "A", "before": "", "after": "x = 1\n" * 2000} for i in range(40)]
    child, run, _why = _review(db, files=big, ask="a" * 9000)
    assert run
    assert len(child.brief) <= T.BRIEF_MAX
    assert "the rest of the diff is cut here" in child.brief
    assert f"The project: {PROJECT}" in child.brief            # never cut off the end
    assert "and 20 more" in child.brief                          # every file counted


def test_nothing_changed_is_not_reviewed_and_one_review_runs_at_a_time(db):
    with pytest.raises(CC.ChildRefused) as nothing:
        CC.start_review(db, ADA, CHAT, ask="x", files=[], workspace=PROJECT)
    assert "Nothing changed" in nothing.value.sentence
    _review(db)
    with pytest.raises(CC.ChildRefused) as again:
        _review(db)
    assert again.value.status == 409


def test_the_agent_cannot_start_a_review_itself(db):
    with pytest.raises(CC.ChildRefused):
        CC.hand_off(db, ADA, CHAT, agent="review", description="x", prompt="y", workspace=PROJECT)
    got, run = CC._sync(ADA, CHAT, {"action": "start", "agent": "review", "description": "x",
                                     "prompt": "y"}, workspace=PROJECT, disabled=())
    assert got["exit_code"] == 1 and run is None


# ── the verdict ────────────────────────────────────────────────────────────

def test_a_pass_reads_as_pass_and_reports_once(db):
    child, _run, _why = _review(db)
    row = CC.children(db, ADA, CHAT)[0]
    assert row["agent"] == "review" and row["verdict"] is None          # still running
    _land(db, child, "Verdict: pass\n\nThe total uses prices and the new test covers it.")
    db.commit()
    row = CC.children(db, ADA, CHAT)[0]
    assert row["state"] == "done" and row["verdict"] == "pass"
    first = CC.context_messages_now(ADA, CHAT)
    assert len(first) == 1 and "Review on “the change to 3 files”" in first[0]["content"]
    assert (first[0].get("metadata") or {}).get("trusted") is False
    assert CC.context_messages_now(ADA, CHAT) == []


@pytest.mark.parametrize("answer", [
    "Verdict: changes\n\n- cart.py:2: an item without a price raises.",
    "The total is wrong for an empty cart.",                       # no verdict is no pass
    "I'd say this mostly passes.",
])
def test_anything_but_a_pass_asks_for_changes(db, answer):
    child, _run, _why = _review(db)
    _land(db, child, answer)
    db.commit()
    assert CC.children(db, ADA, CHAT)[0]["verdict"] == "changes"


def test_the_verdict_reads_as_the_fleets_reviewers_do():
    assert CC.verdict("verdict:  PASS — fine") == F.VERDICT_PASS
    assert CC.verdict("Verdict: changes") == "changes"
    assert CC.verdict("") == "changes"
    assert F.REVIEW_ROUNDS == 2


def test_another_persons_review_is_not_theirs_to_see(db, chats):
    _review(db)
    assert CC.children(db, BEA, CHAT) == []


# ── the route ──────────────────────────────────────────────────────────────

def _client(monkeypatch, files=FILES):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.code_routes as code_routes
    who = {"user": ADA}
    started = []
    monkeypatch.setattr(code_routes, "require_user", lambda request: who["user"])

    async def place(request, project):
        if project != PROJECT:
            from fastapi import HTTPException
            raise HTTPException(400, "Open a project first.")
        return SimpleNamespace(client=None, account=who["user"], root=PROJECT)

    async def call(p, fn, *args, **kwargs):
        assert args[0] == "mark-1" and not kwargs.get("names_only")
        return {"base": "mark-1", "head": "", "files": files, "more": 0}

    async def start_run(run):
        started.append(run)
        return True
    monkeypatch.setattr(code_routes, "_place", place)
    monkeypatch.setattr(code_routes, "_checkpoint_call", call)
    monkeypatch.setattr("src.apollo.tool.start_run", start_run)
    app = FastAPI()
    app.include_router(code_routes.setup_code_routes())
    return TestClient(app), who, started


def test_the_route_starts_a_review_of_the_callers_own_chat(db, monkeypatch):
    c, who, started = _client(monkeypatch)
    got = c.post("/api/code/review", json={"session": CHAT, "project": PROJECT, "base": "mark-1",
                                           "ask": "Make the cart total use prices."})
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["started"] is True and body["why"] == "" and len(started) == 1
    assert body["title"] == "Review: the change to 3 files"
    assert c.post("/api/code/review", json={"session": CHAT, "project": PROJECT,
                                            "base": "mark-1"}).status_code == 409
    who["user"] = BEA
    assert c.post("/api/code/review", json={"session": CHAT, "project": PROJECT,
                                            "base": "mark-1"}).status_code == 404
    assert c.post("/api/code/review", json={"project": PROJECT, "base": "mark-1"}).status_code == 400


def test_the_route_reviews_nothing_when_nothing_changed(db, monkeypatch):
    c, _who, started = _client(monkeypatch, files=[])
    got = c.post("/api/code/review", json={"session": CHAT, "project": PROJECT, "base": "mark-1"})
    assert got.status_code == 400 and "Nothing changed" in got.json()["detail"] and started == []


def test_the_route_is_the_persons_and_never_the_agents():
    from src.tools import system
    src = open(system.__file__).read()
    assert '("POST",   "/api/code")' in src       # every POST under /api/code is refused to the agent's bridge


# ── the chat ───────────────────────────────────────────────────────────────

def test_the_strip_says_the_verdict_and_hears_a_watched_child_finish():
    script = r"""
import { childLine, landedNow, REVIEW_MESSAGE } from './static/js/codeChildren.js';
const open = new Set();
const a = landedNow(open, [{id: 'r1', agent: 'review', state: 'working'}, {id: 'g1', state: 'done'}]);
const b = landedNow(open, [{id: 'r1', agent: 'review', state: 'done', verdict: 'changes'}, {id: 'g1', state: 'done'}]);
const c = landedNow(open, [{id: 'r1', agent: 'review', state: 'done', verdict: 'changes'}]);
const watched = new Set(['r2']);
const d = landedNow(watched, [{id: 'r2', agent: 'review', state: 'done', verdict: 'pass'}]);
console.log(JSON.stringify({
  pass: childLine({agent: 'review', description: 'the change to 2 files', state: 'done', state_words: 'Done', verdict: 'pass', outcome: 'Verdict: pass'}),
  changes: childLine({agent: 'review', description: 'the change to 2 files', state: 'done', state_words: 'Done', verdict: 'changes'}),
  running: childLine({agent: 'review', description: 'the change to 2 files', state: 'working', state_words: 'Working'}),
  a: a.map((k) => k.id), b: b.map((k) => k.id), c: c.map((k) => k.id), d: d.map((k) => k.id),
  msg: REVIEW_MESSAGE,
}));
"""
    got = json.loads(subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                                    text=True, check=True, cwd=".").stdout)
    assert got["pass"] == "Review · the change to 2 files — Done: passed"
    assert got["changes"] == "Review · the change to 2 files — Done: asks for changes"
    assert got["running"] == "Review · the change to 2 files — Working"
    assert got["a"] == [] and got["b"] == ["r1"] and got["c"] == []       # once, and only what was seen running
    assert got["d"] == ["r2"]                                              # or watched
    assert "reviewer asked for changes" in got["msg"]


def test_the_chat_hands_changes_back_as_often_as_the_fleet_allows():
    src = open("static/js/codeChat.js", encoding="utf-8").read()
    m = re.search(r"const REVIEW_ROUNDS = (\d+);", src)
    assert m and int(m.group(1)) == F.REVIEW_ROUNDS
    assert "'/api/code/review'" in src and "kids.watch(" in src
    # A person's message starts the count again; the reviewer's own hand-back doesn't,
    # nor does "until done"'s own message (`B2435`), whose chain is reviewed from its start.
    assert "if (!_byReview && !own) { _reviewBase = _chain.base || _lastMark; _askText = intent.text; _rounds = 0; }" in src
    assert "_rounds >= REVIEW_ROUNDS" in src
