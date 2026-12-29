# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2538`. Deep Research's heavy mode: k runs merged and verified (`DR-8`).

Plan item 32: *"Heavy mode: k runs merged and verified, opt-in."* (Tongyi's
Heavy mode, k trajectories aggregated, 43.4 to 58.3 on BrowseComp.) For a
question that matters the person picks Heavy (2 to 4 runs). The run plans once
(and is reviewed, if asked); then that many independent runs search it, each
from its own angle, with their own searches, pages and stop decisions; their
ledgers merge into one as each finishes, a claim found by more than one run is
kept once with the runs named, and the one report is written from the merged
ledger and checked against its quotes whatever the verification setting. The
runs go at once only when the run may have a team (`DR-3`'s switch), so a
local model under Auto runs them one after another in the time left.
"""

import asyncio
import inspect
import time
from pathlib import Path

import pytest

from src import deep_research as dr
from src.deep_research import DeepResearcher
from src.research_evidence import EvidenceLedger

LOCAL = "http://192.168.1.22:1234/v1/chat/completions"
ROOT = Path(__file__).resolve().parents[1]


# ── The ledger merge ─────────────────────────────────────────────────────────

def test_runs_merge_into_one_ledger_and_shared_claims_name_their_runs():
    base = EvidenceLedger()
    base.add(claim="The library says the bridge opened in 1932.", quote="q", url="lib://doc", sq=0)
    one = [dict(base.entries[0]),
           {"id": "E2", "claim": "Ferries run hourly in summer.", "quote": "hourly", "url": "https://a.example/x", "sq": 0},
           {"id": "E3", "claim": "Tickets cost twelve dollars.", "quote": "$12", "url": "https://b.example/y", "sq": 1}]
    two = [dict(base.entries[0]),
           {"id": "E2", "claim": "Ferries run hourly in summer.", "quote": "hourly", "url": "https://a.example/x/", "sq": 0},
           {"id": "E3", "claim": "Winter service stops in November.", "quote": "Nov", "url": "https://c.example/z", "sq": 1}]
    assert base.merge(one, run=1) == 2
    assert base.merge(two, run=2) == 1
    assert len(base) == 4
    assert [e["id"] for e in base.entries] == ["E1", "E2", "E3", "E4"]
    assert "runs" not in base.entries[0], "a claim held before the runs is left as it was"
    hourly = next(e for e in base.entries if "hourly" in e["claim"])
    assert hourly["runs"] == [1, 2]
    assert "[found by 2 runs]" in base.compact()
    assert base.merge(one, run=1) == 0, "merging the same run again adds nothing"
    assert hourly["runs"] == [1, 2]


# ── Driving a heavy run ──────────────────────────────────────────────────────

SHARED = "The ferry terminal is on Pier 4."


def _drive(monkeypatch, team=1, live=None):
    """research() with its model steps stubbed at the class, so the runs a
    heavy run spawns are stubbed too. Each run finds one claim of its own and
    the shared one."""
    seen = {"plans": 0, "runs": [], "active": 0, "most": 0}

    async def nothing(self, *a, **k):
        return None

    async def plan(self, question):
        seen["plans"] += 1
        self.sub_questions = ["Where?"]
        return "plan"

    async def plan_team(self):
        self.workers_planned = team if self.parallel != "off" else 1

    async def run_round(self, question, report, round_num):
        seen["runs"].append(self)
        seen["active"] += 1
        seen["most"] = max(seen["most"], seen["active"])
        await asyncio.sleep(0.01)
        seen["active"] -= 1
        if self.angle:
            self.ledger.add(claim=SHARED, quote="Pier 4", url="https://port.example/ferry", sq=0)
            self.ledger.add(claim=f"From the angle {self.angle}, a finding.", quote="x",
                            url=f"https://{len(self.angle)}.example/{round_num}", sq=0)
        return 1, [{"url": "https://port.example/ferry", "content": "x"}]

    async def synth(self, question, findings, report):
        return report

    async def no(self, *a, **k):
        return False

    async def write(self, question):
        seen["verify"] = self.verify_report
        return "REPORT"

    # `_first_look` (`B3080`): no engine in a test.
    for name, fn in (("_start_meter", nothing), ("_first_look", nothing), ("_create_plan", plan), ("_classify_category", nothing),
                     ("_plan_team", plan_team), ("_run_round", run_round), ("_synthesize", synth),
                     ("_should_stop", no), ("_write_from_ledger", write), ("_final_report", nothing)):
        monkeypatch.setattr(DeepResearcher, name, fn)
    monkeypatch.setattr(DeepResearcher, "_covered", lambda self: False)
    return seen


def _heavy(k, parallel="off", **kw):
    return DeepResearcher(LOCAL, "m", None, max_rounds=2, max_time=60, heavy=k,
                          parallel=parallel, verify_report=False, **kw)


def test_a_heavy_run_plans_once_runs_k_angles_and_writes_one_verified_report(monkeypatch):
    seen = _drive(monkeypatch)
    saved = []
    events = []
    r = _heavy(3, checkpoint=saved.append, progress_callback=events.append)
    out = asyncio.run(r.research("ferry times"))
    assert out == "REPORT"
    assert seen["plans"] == 1, "one plan, shared by every run"
    runs = {id(c) for c in seen["runs"]}
    assert len(runs) == 3
    children = [c for c in seen["runs"] if c is not r]
    assert len(children) == len(seen["runs"]), "the heavy run does no rounds of its own"
    assert {c.angle for c in children} == set(dr.HEAVY_ANGLES[:3])
    assert all(c.rounds_only and c.parallel == "off" and not c.use_library
               and c._checkpoint is None and c._meter is r._meter for c in children)
    assert seen["verify"] is True, "verified whatever the setting"
    shared = [e for e in r.ledger.entries if e["claim"] == SHARED]
    assert len(shared) == 1 and shared[0]["runs"] == [1, 2, 3]
    assert len(r.ledger) == 1 + 3 * 2, "the shared claim once, and two rounds of its own from each run"
    assert r.agreed() == 1
    stats = r.get_stats()
    assert stats["Runs"] == 3 and stats["Agreed"] == 1
    assert len(saved) == 3, "saved as each run is merged"
    heavy = [e for e in events if e.get("phase") == "heavy"]
    assert heavy and len(heavy[-1]["runs"]) == 3
    assert all(t["state"] == "done" for t in heavy[-1]["runs"])


def test_without_a_team_the_runs_go_one_after_another_in_the_time_left(monkeypatch):
    seen = _drive(monkeypatch)
    r = _heavy(2)
    asyncio.run(r.research("q"))
    assert seen["most"] == 1
    children = {id(c): c for c in seen["runs"]}.values()
    assert all(c.max_time <= 30 for c in children), "60 s split between two runs"


def test_with_a_team_the_runs_go_at_once(monkeypatch):
    seen = _drive(monkeypatch, team=3)
    r = _heavy(3, parallel="3")
    asyncio.run(r.research("q"))
    assert seen["most"] == 3
    children = {id(c): c for c in seen["runs"]}.values()
    assert all(c.max_time > 50 for c in children)


def test_cancel_and_steering_reach_every_run():
    r = _heavy(2)
    r.trajectories = [{"n": 1, "state": "searching", "round": 0, "claims": 0, "angle": "a"}]
    child = r._trajectory(0, r.state(), 30)
    r.steer("only 2026")
    assert child.steering == ["only 2026"]
    r.cancel()
    assert child._cancelled


def test_heavy_is_opt_in_and_capped():
    assert DeepResearcher(LOCAL, "m").heavy == 1
    assert _heavy(9).heavy == dr.HEAVY_MAX == 4
    assert _heavy("x").heavy == 1


def test_a_stopped_heavy_run_carries_on_as_one_run(monkeypatch):
    seen = _drive(monkeypatch)
    r = _heavy(2, resume_state={"sub_questions": ["Where?"], "rounds": 2, "evidence": []})
    asyncio.run(r.research("q"))
    assert seen["plans"] == 0
    assert all(c is r for c in seen["runs"])


# ── Routing ──────────────────────────────────────────────────────────────────

def test_heavy_is_routed_from_the_panel_to_the_researcher():
    from routes.research import research_routes
    from src.research_handler import ResearchHandler
    assert "heavy" in inspect.signature(ResearchHandler.start_research).parameters
    assert "heavy" in inspect.signature(ResearchHandler.call_research_service).parameters
    handler_src = inspect.getsource(ResearchHandler)
    assert "heavy=heavy," in handler_src and "heavy=heavy or 1," in handler_src
    routes_src = inspect.getsource(research_routes)
    assert "heavy: Optional[int] = Field(default=None, ge=1, le=4)" in routes_src
    assert "heavy=body.heavy or 1," in routes_src
    panel = (ROOT / "static/js/research/panel.js").read_text(encoding="utf-8")
    assert 'id="research-heavy"' in panel and "settings.heavy = heavyRuns" in panel
    jobs = (ROOT / "static/js/research/jobs.js").read_text(encoding="utf-8")
    assert "case 'heavy':" in jobs
