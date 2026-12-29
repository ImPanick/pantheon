# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2532`. Deep Research runs researchers in parallel, behind a switch (`DR-3`).

The owner's terms: parallel agents, "toggleable, as users may not have the
hardware to run too much parallel". So:

- Off is the serial run it always was: one researcher, one round at a time,
  every sub-question still searched.
- A team splits the open sub-questions between its researchers, who search at
  once under the run's one search bound and write into its one ledger.
- Auto is Off on a local model (its calls queue for one GPU anyway), sizes the
  team to the question on an API model, and never passes the room the agent
  limit leaves.
- A paid model's tokens are counted, and past the cap the team stops and the
  run finishes on one researcher. A local model is never counted.

Failing repro on 718fd9df: `DeepResearcher(..., parallel="3")` is a
TypeError, and a run searches one round's queries from one place only.
"""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src import research_workers as rw
from src.deep_research import DeepResearcher

ROOT = Path(__file__).resolve().parents[1]

SQS = ["What does it cost?", "How fast is it?", "Who supports it?", "What breaks it?"]


# ---------------------------------------------------------------------------
# The setting and the sizing rules
# ---------------------------------------------------------------------------

def test_the_setting_reads_off_auto_or_a_number():
    assert rw.parse("off") == ("off", 1)
    assert rw.parse("auto") == ("auto", 0)
    assert rw.parse("3") == ("fixed", 3)
    assert rw.parse(8) == ("fixed", 8)
    # A value nobody chose never multiplies a run.
    for junk in (None, True, "", "lots", "1", "0", "-2"):
        assert rw.parse(junk) == ("off", 1)
    assert rw.parse("99") == ("fixed", rw.MAX_WORKERS)
    assert rw.check(" Auto ") == "auto" and rw.check(4) == "4"
    with pytest.raises(ValueError):
        rw.check("5")


def test_auto_sizes_the_team_to_the_question():
    assert rw.effort(1, None, 4) == 1
    assert rw.effort(6, "comparison", 8) == 4
    assert rw.effort(3, "general", 4) == 3
    assert rw.effort(8, "general", 4) == 4


def test_auto_is_one_researcher_on_a_local_model():
    assert rw.resolve("auto", "http://localhost:1234/v1", 6, None, local=True, slots=8) == (1, "local model")
    # A number the person chose is kept on a local model: their hardware, their call.
    assert rw.resolve("3", "http://localhost:1234/v1", 6, None, local=True, slots=8)[0] == 3


def test_a_team_never_passes_the_agent_limit_or_the_sub_questions():
    assert rw.resolve("off", "https://api.example/v1", 6, None, local=False, slots=8) == (1, "off")
    assert rw.resolve("8", "https://api.example/v1", 3, None, local=False, slots=8)[0] == 3
    n, why = rw.resolve("auto", "https://api.example/v1", 6, None, local=False, slots=2)
    assert n == 2 and "agent limit" in why
    assert rw.resolve("4", "https://api.example/v1", 1, None, local=False, slots=8) == (1, "one sub-question")
    assert rw.resolve("4", "https://api.example/v1", 6, None, local=False, slots=0)[0] == 1


def test_sub_questions_are_dealt_round_robin_and_viewed_short():
    assert rw.split([0, 1, 2, 3, 4], 2) == [[0, 2, 4], [1, 3]]
    assert rw.split([0, 1], 4) == [[0], [1]]
    v = rw.view([{"n": 1, "sq": [0], "focus": ["x" * 200, "b", "c", "d"], "state": "searching",
                  "found": 2, "perspectives": ["p"]}])
    assert v == [{"n": 1, "focus": ["x" * 90, "b", "c"], "state": "searching", "found": 2}]


def test_the_settings_ship_auto_with_a_paid_cap():
    from src.settings import DEFAULT_SETTINGS, int_setting_ranges
    assert DEFAULT_SETTINGS["research_parallel"] == "auto"
    assert DEFAULT_SETTINGS["research_parallel_token_cap"] == rw.CAP_DEFAULT
    assert int_setting_ranges()[rw.CAP_SETTING] == rw.CAP_RANGE
    assert rw.token_cap({rw.CAP_SETTING: "oops"}) == rw.CAP_DEFAULT
    assert rw.token_cap({rw.CAP_SETTING: -5}) == 0


# ---------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------

class _Run(DeepResearcher):
    """A run with the model, search and pages faked: each round's searching
    records how many researchers were in it at once and which sub-questions
    each one asked about."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.inflight = 0
        self.peak = 0
        self.asked = []

    async def _llm(self, messages, **kw):
        p = messages[0]["content"]
        if "research strategist" in p:
            return json.dumps({"sub_questions": SQS})
        return "[]"

    async def _generate_queries(self, question, report, round_num, focus=None, perspectives=None):
        self.asked.append(list(focus or []))
        tag = ",".join(str(i) for i in (focus or [])) or "all"
        return [f"{question} [{tag}] r{round_num}"]

    async def _search(self, query):
        return []       # `B3080`: the look before the plan, with no engine in a test

    async def _search_and_extract(self, queries, question):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        await asyncio.sleep(0.05)
        self.inflight -= 1
        return [{"url": f"https://example.com/{q}", "summary": q} for q in queries]


def _team_room(monkeypatch, local=False):
    monkeypatch.setattr(rw, "free_agent_slots", lambda: 8)
    monkeypatch.setattr(rw, "is_local", lambda ep: local)
    monkeypatch.setattr(rw, "billed", lambda ep: not local)


def test_off_is_the_serial_run(monkeypatch):
    _team_room(monkeypatch)
    r = _Run("https://api.example/v1", "m", max_rounds=1, max_time=30, parallel="off",
             verify_report=False, category="general")
    asyncio.run(r.research("Is it worth it?"))
    assert r.peak == 1 and r.asked == [[]]
    assert r.workers_planned == 1 and "Researchers" not in r.get_stats()


def test_a_team_splits_the_sub_questions_and_searches_at_once(monkeypatch):
    _team_room(monkeypatch)
    events = []
    r = _Run("https://api.example/v1", "m", max_rounds=1, max_time=30, parallel="3",
             verify_report=False, category="general", progress_callback=events.append)
    asyncio.run(r.research("Is it worth it?"))
    assert r.workers_planned == 3
    assert r.peak == 3
    slices = r.asked
    assert len(slices) == 3 and all(slices)
    # Every sub-question is someone's, and nobody's twice.
    flat = sorted(i for s in slices for i in s)
    assert flat == [0, 1, 2, 3]
    assert r.get_stats()["Researchers"] == 3
    # The card can say what each researcher is doing.
    team = [e["workers"] for e in events if e.get("workers")]
    assert team and len(team[-1]) == 3
    assert {w["state"] for w in team[-1]} == {"done"}
    assert all(w["focus"] for w in team[-1])


def test_auto_on_a_local_model_runs_serially(monkeypatch):
    _team_room(monkeypatch, local=True)
    r = _Run("http://localhost:1234/v1", "m", max_rounds=1, max_time=30, parallel="auto",
             verify_report=False, category="general")
    asyncio.run(r.research("Is it worth it?"))
    assert r.peak == 1 and r.workers_planned == 1 and r.workers_why == "local model"
    assert r._meter.billed is False


def test_a_worker_is_told_only_its_own_sub_questions():
    seen = []

    class R(DeepResearcher):
        async def _llm(self, messages, **kw):
            seen.append(messages[0]["content"])
            return '["q one", "q two"]'

    r = R("https://api.example/v1", "m")
    r.sub_questions = list(SQS)
    r.workers_planned = 2
    got = asyncio.run(r._generate_queries("Is it worth it?", "", 2, focus=[1, 3]))
    assert got == ["q one", "q two"]
    prompt = seen[-1]
    assert "2. How fast is it?" in prompt and "4. What breaks it?" in prompt
    tail = prompt.split("Search only for these sub-questions")[1]
    assert "What does it cost?" not in tail and "Who supports it?" not in tail


# ---------------------------------------------------------------------------
# What a paid model may spend
# ---------------------------------------------------------------------------

def test_the_paid_cap_stops_the_team_and_the_run_finishes_on_one():
    events = []
    r = DeepResearcher("https://api.example/v1", "m", parallel="4", progress_callback=events.append)
    r.sub_questions = list(SQS)
    r.workers_planned = 4
    r._meter = rw.TokenMeter(True, 100)
    assert len(r._team_for_round()) == 4
    r._meter.add([{"role": "user", "content": "word " * 400}], "reply " * 100)
    assert r._meter.over()
    assert r._team_for_round() == [[]]
    assert r.parallel_stopped
    assert any(e.get("phase") == "warning" and "budget" in e.get("message", "") for e in events)
    # Once stopped, it stays one researcher for the rest of the run.
    r._meter.used = 0
    assert r._team_for_round() == [[]]
    assert "after the paid-token cap" in str(r.get_stats()["Researchers"])


def test_a_local_model_is_never_counted_or_capped():
    m = rw.TokenMeter(False, 1)
    m.add([{"role": "user", "content": "word " * 5000}], "reply " * 5000)
    assert m.used == 0 and not m.over()
    assert not rw.TokenMeter(True, 0).over()  # 0 is no cap


def test_the_meter_starts_only_where_a_team_may_run(monkeypatch):
    calls = []
    monkeypatch.setattr(rw, "billed", lambda ep: calls.append(ep) or True)
    r = DeepResearcher("https://api.example/v1", "m", parallel="off")
    asyncio.run(r._start_meter())
    assert not calls and r._meter.billed is False
    r = DeepResearcher("https://api.example/v1", "m", parallel="auto", parallel_token_cap=1234)
    asyncio.run(r._start_meter())
    assert calls and r._meter.billed and r._meter.cap == 1234


# ---------------------------------------------------------------------------
# What the person sees
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_apollos_pane_lists_the_researchers_on_a_run():
    model = (ROOT / "static" / "js" / "apolloPaneModel.js").as_uri()
    active = [{"session_id": "rp-1", "query": "Best GPU for local models", "progress": {
        "phase": "searching", "round": 2, "total_sources": 14,
        "workers": [{"n": 1, "focus": ["What does it cost?"], "state": "searching", "found": 3},
                    {"n": 2, "focus": ["How fast is it?"], "state": "done", "found": 0}]}},
              {"session_id": "rp-2", "query": "One-off", "progress": {"phase": "writing"}}]
    script = (f"const M = await import({json.dumps(model)});\n"
              f"console.log(JSON.stringify(M.researchRows({json.dumps(active)})));\n")
    proc = subprocess.run(["node", "--input-type=module", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout.strip().splitlines()[-1])
    assert rows[0] == {"id": "rp-1", "query": "Best GPU for local models", "by": "you",
                       "line": "Round 2, searching · 14 sources · 2 researchers",
                       "workers": ["1. searching, 3 found: What does it cost?", "2. done: How fast is it?"]}
    assert rows[1]["line"] == "Writing the report · One researcher" and rows[1]["workers"] == []


def test_the_switch_is_on_the_settings_card_and_the_research_panel():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    panel = (ROOT / "static" / "js" / "research" / "panel.js").read_text(encoding="utf-8")
    settings_js = (ROOT / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert 'id="set-researchParallel"' in html and 'id="set-researchParallelCap"' in html
    assert "set-researchParallel'" in settings_js and "payload.research_parallel =" in settings_js
    assert "payload.research_parallel_token_cap" in settings_js
    assert 'id="research-parallel"' in panel and "settings.parallel = parallel" in panel
