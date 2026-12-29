# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2537`. A Deep Research run takes the person's hand (`DR-7`).

Plan item 31: *"Clarify step, editable plan, mid-run steering, resumable runs
from the ledger."* A run went from the question to the report with no way in:
the plan was the model's alone, a note half way through meant cancelling and
starting over, and a run that stopped (cancelled, out of time, a restart) lost
every page it had read. Now:

  * with Review plan on, the plan is shown before any search, with the one
    question the planner would ask; the person edits the sub-questions or adds
    a note, and the run goes on by itself if nobody answers;
  * a note sent while it runs steers the searches, the stop decision and the
    report;
  * each round saves the run's state (its ledger, plan and searches, never a
    key or an endpoint) beside the Library, and a stopped run carries on from
    it under the same session, counting its rounds on.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

import src.llm_core as llm_core
import src.research_workers as rw
from src import deep_research as dr
from src.deep_research import PLAN_REVIEW_SCHEMA, PLAN_SCHEMA, DeepResearcher

LOCAL = "http://192.168.1.22:1234/v1/chat/completions"


def _researcher(**kw):
    return DeepResearcher(LOCAL, "m", {"Authorization": "Bearer sk-secret"},
                          max_rounds=kw.pop("max_rounds", 3), max_time=60, **kw)


def _model(monkeypatch, replies):
    sent = []
    replies = list(replies)

    async def fake(url, model, messages, **kw):
        sent.append({"messages": messages, **kw})
        return replies.pop(0) if replies else "NO"

    monkeypatch.setattr(llm_core, "llm_call_async", fake)
    monkeypatch.setattr(rw, "is_local", lambda url: "192.168" in (url or ""))
    return sent


def _events(r):
    seen = []
    r._progress = seen.append
    return seen


# ── Steering ─────────────────────────────────────────────────────────────────

def test_a_note_reaches_the_searches_and_the_stop_decision(monkeypatch):
    sent = _model(monkeypatch, [json.dumps(["q one"]), "NO"])
    r = _researcher()
    events = _events(r)
    assert r.steer("  only   sources from 2026 ")
    asyncio.run(r._generate_queries("q", "", 1))
    asyncio.run(r._should_stop("q", "report", 2))
    assert "only sources from 2026" in sent[0]["messages"][-1]["content"]
    assert "only sources from 2026" in sent[1]["messages"][-1]["content"]
    steered = [e for e in events if e.get("phase") == "steered"]
    assert steered and steered[0]["steering"] == ["only sources from 2026"]


def test_the_writer_is_given_the_note_too():
    import inspect
    src = inspect.getsource(DeepResearcher._write_from_ledger)
    assert "self._steering_text()" in src


def test_notes_are_capped_and_the_newest_kept():
    r = _researcher()
    assert not r.steer("   ")
    for i in range(8):
        r.steer(f"note {i} " + "x" * 600)
    assert len(r.steering) == dr.STEER_NOTES_KEPT
    assert r.steering[-1].startswith("note 7")
    assert all(len(n) <= dr.STEER_NOTE_MAX for n in r.steering)


# ── The plan review ──────────────────────────────────────────────────────────

def test_the_planner_asks_its_question_only_when_the_plan_is_reviewed(monkeypatch):
    sent = _model(monkeypatch, [
        json.dumps({"sub_questions": ["A?"]}),
        json.dumps({"sub_questions": ["A?"], "clarify": "Which country?"}),
    ])
    plain = _researcher()
    asyncio.run(plain._create_plan("tax rules"))
    reviewed = _researcher(review_plan=True)
    asyncio.run(reviewed._create_plan("tax rules"))
    assert sent[0]["json_schema"] == PLAN_SCHEMA
    assert '"clarify"' not in sent[0]["messages"][-1]["content"]
    assert sent[1]["json_schema"] == PLAN_REVIEW_SCHEMA
    assert '"clarify"' in sent[1]["messages"][-1]["content"]
    assert reviewed.clarify == "Which country?"
    assert plain.clarify == ""


def test_the_person_edits_the_plan_and_their_answer_steers(monkeypatch):
    r = _researcher(review_plan=True)
    r.sub_questions = ["Old one?", "Old two?"]
    r.research_plan = "Strategy\nSub-questions: Old one?; Old two?"
    events = _events(r)

    async def run():
        waiting = asyncio.create_task(r._await_plan_review())
        await asyncio.sleep(0)
        assert events[-1]["phase"] == "plan_review"
        assert events[-1]["sub_questions"] == ["Old one?", "Old two?"]
        assert r.confirm_plan(["  New one? ", "", "Old two?"], "Alaska")
        await asyncio.wait_for(waiting, 1)

    asyncio.run(run())
    assert r.sub_questions == ["New one?", "Old two?"]
    assert "New one?" in r.research_plan
    assert r.steering == ["Alaska"]
    assert not r.confirm_plan(["again"], ""), "answered once"


def test_nobody_answering_lets_the_run_go_on():
    r = _researcher(review_plan=True)
    r.plan_review_timeout = 0.05
    r._start_time = 100.0
    asyncio.run(asyncio.wait_for(r._await_plan_review(), 2))
    assert r._plan_gate.is_set()
    assert r._start_time > 100.0, "the wait is not research time"


def test_cancel_releases_a_run_waiting_on_its_plan():
    r = _researcher(review_plan=True)

    async def run():
        waiting = asyncio.create_task(r._await_plan_review())
        await asyncio.sleep(0)
        r.cancel()
        await asyncio.wait_for(waiting, 1)

    asyncio.run(run())


# ── Saved state and carrying on ──────────────────────────────────────────────

def _drive(r, monkeypatch, rounds_with_findings=2):
    """research() with its model steps stubbed: each round finds something."""
    calls = {"plan": 0}

    async def nothing(*a, **k):
        return None

    async def plan(question):
        calls["plan"] += 1
        r.sub_questions = ["A?"]
        return "plan"

    async def run_round(question, report, round_num):
        r.ledger.entries.append({"claim": f"c{round_num}", "quote": "q", "url": "https://a.example", "sq": 0})
        return ["q"], [{"url": f"https://a.example/{round_num}", "content": "x"}]

    async def synth(question, findings, report):
        return report + "x"

    async def final(question, report):
        return "REPORT"

    async def no(*a, **k):
        return False

    monkeypatch.setattr(r, "_start_meter", nothing)
    monkeypatch.setattr(r, "_first_look", nothing)   # `B3080`: no engine in a test
    monkeypatch.setattr(r, "_create_plan", plan)
    monkeypatch.setattr(r, "_classify_category", nothing)
    monkeypatch.setattr(r, "_plan_team", nothing)
    monkeypatch.setattr(r, "_run_round", run_round)
    monkeypatch.setattr(r, "_synthesize", synth)
    monkeypatch.setattr(r, "_should_stop", no)
    monkeypatch.setattr(r, "_covered", lambda: False)
    monkeypatch.setattr(r, "_write_from_ledger", lambda q: final(q, ""))
    monkeypatch.setattr(r, "_final_report", final)
    return calls


def test_each_round_saves_the_runs_state_with_no_key(monkeypatch):
    saved = []
    r = _researcher(max_rounds=2, checkpoint=saved.append)
    calls = _drive(r, monkeypatch)
    asyncio.run(r.research("q"))
    assert calls["plan"] == 1
    assert [s["rounds"] for s in saved] == [1, 2]
    assert [e["claim"] for e in saved[-1]["evidence"]] == ["c1", "c2"]
    assert saved[-1]["sub_questions"] == ["A?"]
    blob = json.dumps(saved)
    assert "sk-secret" not in blob and "192.168" not in blob


def test_a_stopped_run_carries_on_from_its_state(monkeypatch):
    first = []
    r = _researcher(max_rounds=2, checkpoint=first.append)
    _drive(r, monkeypatch)
    r.steer("keep it short")
    asyncio.run(r.research("q"))
    state = first[-1]

    again = []
    r2 = _researcher(max_rounds=2, resume_state=state, checkpoint=again.append)
    calls = _drive(r2, monkeypatch)
    events = _events(r2)
    asyncio.run(r2.research("q", prior_evidence=state["evidence"],
                            prior_urls=set(state["urls_fetched"])))
    assert calls["plan"] == 0, "no second plan"
    assert any(e.get("phase") == "resuming" for e in events)
    assert [s["rounds"] for s in again] == [3, 4], "the rounds count on"
    assert [e["claim"] for e in again[-1]["evidence"]] == ["c1", "c2", "c3", "c4"]
    assert r2.steering == ["keep it short"]


# ── The handler and the routes ───────────────────────────────────────────────

@pytest.fixture
def research_dir(tmp_path, monkeypatch):
    d = tmp_path / "deep_research"
    d.mkdir()
    monkeypatch.setattr("src.research_handler.RESEARCH_DATA_DIR", d)
    monkeypatch.setattr("routes.research.research_routes.DEEP_RESEARCH_DIR", str(d))
    return d


def _ckpt(handler, sid, owner, rounds=2):
    handler._write_checkpoint(sid, {
        "query": "ferries", "owner": owner, "by": "you", "options": {"max_rounds": 4},
        "state": {"rounds": rounds, "evidence": [{"claim": "c"}]}, "saved_at": rounds,
    })


def test_only_the_owners_stopped_runs_are_listed(research_dir):
    from src.research_handler import ResearchHandler
    h = ResearchHandler()
    _ckpt(h, "res-alice1", "alice", 1)
    _ckpt(h, "res-alice2", "alice", 3)
    _ckpt(h, "res-bob", "bob")
    _ckpt(h, "res-running", "alice")
    h._active_tasks["res-running"] = {"status": "running", "owner": "alice"}
    rows = h.resumable("alice")
    assert [r["session_id"] for r in rows] == ["res-alice2", "res-alice1"]
    assert rows[0]["claims"] == 1 and rows[0]["rounds"] == 3
    assert h.load_checkpoint("res-bob", "alice") is None
    assert h.load_checkpoint("../etc", "alice") is None


def test_a_finished_run_drops_its_saved_state(research_dir, monkeypatch):
    from src.research_handler import ResearchHandler
    h = ResearchHandler()

    async def service(query, *a, checkpoint=None, **kw):
        checkpoint({"rounds": 1, "evidence": []})
        assert (research_dir / "res-done.ckpt").exists()
        return "REPORT"

    monkeypatch.setattr(h, "call_research_service", service)
    monkeypatch.setattr(h, "_save_result", lambda sid, entry: None)

    async def run():
        h.start_research("res-done", "q", LOCAL, "m", owner="alice")
        await h._active_tasks["res-done"]["task"]

    asyncio.run(run())
    assert not (research_dir / "res-done.ckpt").exists()


def test_the_saved_state_is_not_a_library_report(research_dir):
    from src.research_handler import ResearchHandler
    _ckpt(ResearchHandler(), "res-stopped", "alice")
    assert list(research_dir.glob("*.json")) == []


def _route(handler, path, method):
    from routes.research.research_routes import setup_research_routes
    router = setup_research_routes(handler)
    return next(r.endpoint for r in router.routes
                if getattr(r, "path", "") == path and method in r.methods)


def _req(user="alice"):
    return SimpleNamespace(state=SimpleNamespace(current_user=user))


def test_another_person_cannot_steer_or_answer_a_run(research_dir):
    from fastapi import HTTPException
    from routes.research.research_routes import setup_research_routes
    from src.research_handler import ResearchHandler
    h = ResearchHandler()
    r = _researcher(review_plan=True)
    r._plan_gate = asyncio.Event()
    h._active_tasks["res-live"] = {"status": "running", "owner": "alice", "researcher": r}

    steer = _route(h, "/api/research/{session_id}/steer", "POST")
    plan = _route(h, "/api/research/{session_id}/plan", "POST")
    body = SimpleNamespace(note="only 2026", sub_questions=None)
    with pytest.raises(HTTPException) as e:
        asyncio.run(steer("res-live", body, _req("bob")))
    assert e.value.status_code == 404
    with pytest.raises(HTTPException):
        asyncio.run(plan("res-live", body, _req("bob")))
    assert r.steering == [] and not r._plan_gate.is_set()

    assert asyncio.run(steer("res-live", body, _req("alice"))) == {"steered": True}
    assert asyncio.run(plan("res-live", SimpleNamespace(note="", sub_questions=["A?"]),
                            _req("alice"))) == {"confirmed": True}
    assert r.sub_questions == ["A?"]


def test_carrying_on_needs_a_saved_state(research_dir, monkeypatch):
    from fastapi import HTTPException
    from src.research_handler import ResearchHandler
    monkeypatch.setattr("src.auth_helpers.require_privilege", lambda request, p: "alice")
    h = ResearchHandler()
    resume = _route(h, "/api/research/{session_id}/resume", "POST")
    with pytest.raises(HTTPException) as e:
        asyncio.run(resume("res-none", _req()))
    assert e.value.status_code == 404
    _ckpt(h, "res-bobs", "bob")
    with pytest.raises(HTTPException) as e:
        asyncio.run(resume("res-bobs", _req()))
    assert e.value.status_code == 404


def test_carrying_on_starts_the_same_session_from_its_state(research_dir, monkeypatch):
    import routes.research.research_routes as rr
    from src.research_handler import ResearchHandler
    monkeypatch.setattr("src.auth_helpers.require_privilege", lambda request, p: "alice")
    monkeypatch.setattr(rr, "resolve_endpoint", lambda role, owner=None: (LOCAL, "m", {}))
    h = ResearchHandler()
    _ckpt(h, "res-again", "alice", 2)
    started = {}
    monkeypatch.setattr(h, "start_research", lambda **kw: started.update(kw))
    resume = _route(h, "/api/research/{session_id}/resume", "POST")
    out = asyncio.run(resume("res-again", _req()))
    assert out["session_id"] == "res-again"
    assert started["session_id"] == "res-again"
    assert started["resume_state"]["rounds"] == 2
    assert started["prior_evidence"] == [{"claim": "c"}]
    assert started["max_rounds"] == 4


def test_the_panel_offers_the_review_the_steer_and_carrying_on():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "static" / "js" / "research"
    panel = (root / "panel.js").read_text(encoding="utf-8")
    jobs = (root / "jobs.js").read_text(encoding="utf-8")
    assert 'id="research-review-plan"' in panel and "settings.review_plan = true" in panel
    assert "jobs.answerPlan(" in panel and "jobs.steerJob(" in panel and "jobs.resumeJob(" in panel
    assert "research-job-input" in panel, "a card being typed into is not rebuilt"
    for route in ("/steer`", "/plan`", "/resume`", "/api/research/resumable"):
        assert route in jobs
