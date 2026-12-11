# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2533` (`DR-4`). An Apollo lead runs its own Deep Research when it needs
outside ideas or facts, without asking the person.

The owner, 2026-12-10: "we ensure apollo can spawn a deep research state when
it needs ideas or inspiration etc... and it needs to research sources to
gather a lot of context/information externally without talking to the user
about the task if it can source the info itself." Driven over a temp database
with a fake roster and a fake researcher: the `fleet` tool's `research`
action, `src/apollo/research.py`, and what the person sees of the run.
"""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.apollo import research as R
from src.apollo import tasks as T
from src.apollo.errors import ApolloRefused
from src.research_handler import live, set_live
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
research_handler = live()
ADA = "ada"
LOCAL = "http://localhost:11434"
PAID = "https://api.openai.com/v1"



@pytest.fixture(autouse=True)
def _one_live_handler(tmp_path, monkeypatch):
    """The app sets the live handler when it starts, and other tests start it,
    so each test here puts back the one this file reads before it runs. A
    finished run is saved to the research Library, here a temporary one."""
    import src.research_handler as rh
    was = rh._live
    set_live(research_handler)
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    yield tmp_path
    rh._live = was


_ROSTER = {
    "lead": dict(name="Lead", tagline="runs the goal", tools=["web_search", "bash"], effects={}),
    "offline": dict(name="Offline", tagline="no web", tools=["bash"], effects={}),
}


@pytest.fixture
def db(apollo_db, monkeypatch):
    def get_agent(owner, agent_id):
        spec = _ROSTER.get(str(agent_id or ""))
        return SimpleNamespace(id=agent_id, **spec) if spec else None
    import src.agents.catalogue as catalogue
    import src.agents.hires as hires
    monkeypatch.setattr(catalogue, "get_agent", get_agent)
    monkeypatch.setattr(hires, "held_effects", lambda m, grants=None: dict(m.effects))
    monkeypatch.setattr(hires, "kit", lambda m, never: [t for t in m.tools if t not in never])
    d = apollo_db()
    yield d
    d.close()


def _lead_run(db, *, lead="lead", url=LOCAL, budget=None, spent=0):
    from core.database import AgentHire, AgentHireTask, ScheduledTask, Session as DbSession
    goal = T.create(db, ADA, title="Redesign the dashboard", brief="Make it modern", kind="design",
                    lead_agent=lead)
    goal.budget_tokens, goal.spent_tokens = budget, spent
    db.add(DbSession(id="s-1", name="Lead", endpoint_url=url, model="m", owner=ADA))
    db.add(AgentHire(id="hire-1", owner=ADA, agent_id=lead, version="1", name="Lead"))
    db.add(ScheduledTask(id="run-1", owner=ADA, name="Lead run", prompt="x", task_type="llm",
                         schedule="once", session_id="s-1", endpoint_url=url, model="m"))
    db.flush()
    db.add(AgentHireTask(task_id="run-1", hire_id="hire-1", trigger=0))
    goal.hire_id = "hire-1"
    db.commit()
    return goal


# ── how it is offered ──────────────────────────────────────────────────────

def test_research_is_a_fleet_action_a_lead_takes_without_asking():
    from src.apollo import goal_lead as G
    from src.apollo.fleet_tool import ACTIONS, READ_ACTIONS
    from src.tool_capabilities import ResultIntegrity, capabilities_for_action, tool_result_should_arm_gate
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    assert "research" in ACTIONS and "research" in READ_ACTIONS
    (schema,) = [s for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "fleet"]
    props = schema["function"]["parameters"]["properties"]
    assert "research" in props["action"]["enum"] and {"sites", "minutes"} <= set(props)
    assert "you can find yourself instead of asking the person" in schema["function"]["description"]
    caps = capabilities_for_action("fleet", '{"action": "research", "question": "x"}')
    assert {e.value for e in caps.effects} == {"brokered_network_read"}
    # A lead's table allows what it reads; nothing here is in the ask set.
    assert {e.value for e in caps.effects} <= G.READ_EFFECTS
    # What the pages say is outside content: the lead's gate arms on it.
    assert caps.result_integrity is ResultIntegrity.EXTERNAL_UNTRUSTED
    assert tool_result_should_arm_gate("fleet", {"output": "claims", "exit_code": 0}, '{"action": "research"}')
    # And by its own mark, whatever the table says.
    assert tool_result_should_arm_gate("fleet", {"output": "x", "untrusted_content": True}, None)


def test_a_lead_is_told_to_research_before_it_asks():
    from src.apollo import fleet as F
    from src.apollo import goal_lead as G
    assert "fleet research" in G.INTENT_STEP and "ask only what no source can tell you" in G.INTENT_STEP
    assert "research it with fleet instead" in F.ESCALATE_WHY


# ── whose run it is, and what it may spend ─────────────────────────────────

def test_the_run_is_found_from_the_lead_and_runs_on_its_model(db):
    goal = _lead_run(db)
    spot = R.where(ADA, "s-1")
    assert (spot["task_id"], spot["url"], spot["model"]) == (goal.id, LOCAL, "m")
    with pytest.raises(ApolloRefused) as no:
        R.where(ADA, "someone-elses-chat")
    assert "isn't one" in no.value.sentence
    with pytest.raises(ApolloRefused):
        R.where("bob", "s-1")


def test_a_lead_without_web_search_cant_research(db):
    _lead_run(db, lead="offline")
    with pytest.raises(ApolloRefused) as no:
        R.where(ADA, "s-1")
    assert no.value.sentence == R.NO_WEB


def test_a_spent_paid_budget_stops_it_and_a_local_model_never_does(db):
    _lead_run(db, url=PAID, budget=100, spent=100)
    with pytest.raises(ApolloRefused) as no:
        R.where(ADA, "s-1")
    assert "has used its 100 tokens on paid models" in no.value.sentence


def test_local_budget_is_not_counted(db):
    _lead_run(db, url=LOCAL, budget=100, spent=100)
    assert R.where(ADA, "s-1")["url"] == LOCAL


def test_one_task_runs_one_research_at_a_time(db):
    goal = _lead_run(db)
    research_handler.track("ap-busy", {"status": "running", "apollo_task": goal.id, "owner": ADA,
                                       "query": "q", "progress": {}, "started_at": 0})
    try:
        with pytest.raises(ApolloRefused) as no:
            R.where(ADA, "s-1")
        assert no.value.sentence == R.ONE_AT_A_TIME
    finally:
        research_handler.forget("ap-busy")


def test_charging_counts_paid_tokens_on_the_task_and_its_goal_and_never_local(db):
    goal = _lead_run(db, url=PAID)
    child = T.create(db, ADA, title="Find references", brief="b", kind="design", lead_agent="lead",
                     parent_id=goal.id)
    db.commit()
    from src.apollo import fleet as F
    from core.database import ApolloFleetLink
    db.add(ApolloFleetLink(task_id=child.id, owner=ADA, goal_id=goal.id, from_agent="lead",
                           via="delegate", ceiling="{}", rounds=0))
    db.commit()
    assert R.charge(child.id, 500, PAID) == 500
    assert R.charge(child.id, 500, LOCAL) == 0
    db.expire_all()
    from core.database import ApolloTask
    got = {t.id: t.spent_tokens for t in db.query(ApolloTask).all()}
    assert got[child.id] == 500 and got[goal.id] == 500
    assert F.root_of(db, db.query(ApolloTask).get(child.id)).id == goal.id


# ── the run ────────────────────────────────────────────────────────────────

class _FakeResearcher:
    made = []

    def __init__(self, **kw):
        self.kw = kw
        self._cancelled = False
        self.evolving_report = ""
        self._meter = SimpleNamespace(billed=True, used=0)
        self.ledger = SimpleNamespace(entries=[])
        _FakeResearcher.made.append(self)

    async def research(self, question):
        self.kw["progress_callback"]({"phase": "searching", "round": 1})
        # While it runs it is in the panel's list, marked as Apollo's.
        self.seen = dict(research_handler._active_tasks[self.rid_of()])
        self.ledger.entries = [
            {"id": "E1", "claim": "Bento grids are common on modern dashboards",
             "quote": "bento layouts dominate 2026 dashboards", "url": "https://example.com/a"},
            {"id": "E2", "claim": "Dark mode is expected", "quote": "", "url": "https://example.org/b"},
        ]
        self._meter.used = 1234
        return "# Dashboards\n\nUse a bento grid [1]."

    def rid_of(self):
        return next(k for k, e in research_handler._active_tasks.items() if e.get("researcher") is self)

    def get_stats(self):
        return {"Sources": 2}

    def cancel(self):
        self._cancelled = True


@pytest.fixture
def fake_run(monkeypatch):
    import src.deep_research as dr
    _FakeResearcher.made = []
    monkeypatch.setattr(dr, "DeepResearcher", _FakeResearcher)
    charged = []
    monkeypatch.setattr(R, "where", lambda owner, sid: {"task_id": "t-1", "title": "Goal", "url": PAID,
                                                        "model": "m", "headers": {}})
    monkeypatch.setattr(R, "charge", lambda task_id, tokens, url: charged.append((task_id, tokens, url)))
    yield charged
    for k in [k for k, e in research_handler._active_tasks.items() if e.get("apollo_task") == "t-1"]:
        research_handler.forget(k)


def test_a_run_hands_the_lead_its_claims_and_pages_and_charges_the_goal(fake_run):
    out = asyncio.run(R.research(ADA, "s-1", {"question": "  modern dashboard design  ",
                                              "sites": ["nngroup.com"], "minutes": 99}))
    (r,) = _FakeResearcher.made
    assert out["exit_code"] == 0 and out["untrusted_content"] is True
    said = out["output"]
    assert said.startswith("Research on: modern dashboard design")
    assert '[E1] Bento grids are common on modern dashboards. "bento layouts dominate 2026 dashboards" ' \
           '(https://example.com/a)' in said
    assert "2 claims from 2 pages" in said and "Use a bento grid" in said
    # The public web only, on the lead's own model, within the cap.
    assert r.kw["use_library"] is False and r.kw["owner"] == ADA
    assert (r.kw["llm_endpoint"], r.kw["llm_model"]) == (PAID, "m")
    assert r.kw["sites"] == ["nngroup.com"] and r.kw["max_time"] == R.MINUTES_RANGE[1] * 60
    assert r.kw["count_tokens"] is True and r.kw["max_rounds"] == R.ROUNDS_MAX
    # Every paid token, on the goal.
    assert fake_run == [("t-1", 1234, PAID)]
    # It showed while it ran, as Apollo's, and the panel can read the result.
    assert r.seen["by"] == "apollo" and r.seen["status"] == "running" and r.seen["owner"] == ADA
    entry = research_handler._active_tasks[out["research_session_id"]]
    assert entry["status"] == "done" and "Use a bento grid" in entry["result"]
    assert research_handler.get_result(out["research_session_id"]) == entry["result"]


def test_a_run_with_no_question_or_no_lead_says_so(fake_run, monkeypatch):
    out = asyncio.run(R.research(ADA, "s-1", {}))
    assert out == {"error": R.NO_QUESTION, "exit_code": 1}

    def refuse(owner, sid):
        raise ApolloRefused("not a lead")
    monkeypatch.setattr(R, "where", refuse)
    assert asyncio.run(R.research(ADA, "s-1", {"question": "q"})) == {"error": "not a lead", "exit_code": 1}
    assert _FakeResearcher.made == []


def test_the_person_can_stop_it_and_the_lead_hears_so(fake_run, monkeypatch):
    async def stopped(self, question):
        research_handler.cancel_research(self.rid_of())
        self._meter.used = 10
        return "partial"
    monkeypatch.setattr(_FakeResearcher, "research", stopped)
    out = asyncio.run(R.research(ADA, "s-1", {"question": "q"}))
    assert out["output"].startswith("The person stopped this research run")
    assert fake_run == [("t-1", 10, PAID)]


def test_the_fleet_tool_routes_research_off_the_database_thread(monkeypatch):
    from src.apollo import fleet_tool as FT
    import src.apollo.research as research_mod
    seen = {}

    async def fake(owner, session_id, args):
        seen.update(owner=owner, session_id=session_id, args=args)
        return {"output": "done", "exit_code": 0}
    monkeypatch.setattr(research_mod, "research", fake)
    monkeypatch.setattr(FT, "run_sync", lambda *a: pytest.fail("research must not take the sync path"))
    out = asyncio.run(FT.fleet('{"action": "research", "question": "q"}', {"owner": ADA, "session_id": "s-9"}))
    assert out["output"] == "done" and seen["session_id"] == "s-9" and seen["args"]["question"] == "q"


def test_what_the_lead_reads_is_held_to_its_size():
    entries = [{"id": f"E{i}", "claim": "c" * 400, "quote": "q" * 400, "url": f"https://x.com/{i}"}
               for i in range(60)]
    said = R.back_to_lead("q", SimpleNamespace(ledger=SimpleNamespace(entries=entries)), "r" * 9000)
    lines = said.splitlines()
    assert sum(1 for line in lines if line.startswith("- [E")) == R.CLAIMS_BACK
    assert "[E59]" in said and "[E19]" not in said
    assert said.endswith(" [cut]")
    assert R._minutes("x") == R.MINUTES_DEFAULT and R._minutes(0) == 1 and R._minutes(50) == 10


# ── what the person sees ───────────────────────────────────────────────────

@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_apollos_pane_marks_a_run_a_lead_started():
    model = (ROOT / "static" / "js" / "apolloPaneModel.js").as_uri()
    active = [{"session_id": "ap-1", "query": "modern dashboards", "by": "apollo",
               "progress": {"phase": "writing"}}]
    script = (f"const M = await import({json.dumps(model)});\n"
              f"console.log(JSON.stringify(M.researchRows({json.dumps(active)})));\n")
    proc = subprocess.run(["node", "--input-type=module", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    (row,) = json.loads(proc.stdout.strip().splitlines()[-1])
    assert row["by"] == "apollo" and row["line"] == "Apollo's · Writing the report · One researcher"


def test_the_research_panel_names_apollos_runs():
    jobs = (ROOT / "static" / "js" / "research" / "jobs.js").read_text(encoding="utf-8")
    route = (ROOT / "routes" / "research" / "research_routes.py").read_text(encoding="utf-8")
    assert "task.by === 'apollo' ? `Apollo: ${task.query}`" in jobs
    assert '"by": entry.get("by") or "you"' in route


def test_a_charged_run_counts_paid_tokens_with_no_team_and_a_plain_one_does_not():
    from src.deep_research import DeepResearcher

    def meter(**kw):
        r = DeepResearcher(llm_endpoint=PAID, llm_model="m", parallel="off", **kw)
        asyncio.run(r._start_meter())
        return r._meter
    assert meter(count_tokens=True).billed is True
    assert meter().billed is False
    # Local is never counted, charged or not.
    r = DeepResearcher(llm_endpoint=LOCAL, llm_model="m", parallel="off", count_tokens=True)
    asyncio.run(r._start_meter())
    assert r._meter.billed is False


def test_end_to_end_a_lead_gets_cited_claims_from_a_team_run(monkeypatch):
    """Every phase in one run, only the model, the search engine and the pages
    faked: a team of researchers (`DR-3`) reads the pages it picked (`DR-2`)
    into one ledger, the report is written from it with only read pages
    linked (`DR-1`), and the lead gets the claims and the goal the tokens."""
    import re
    import sys
    import types
    import src.deep_research as dr
    import src.research_workers as rw
    pages = {f"https://s{i}.example/p": f"Intro. Bento grids appear on {20 + i} percent of dashboards at site {i}. "
             f"Dark themes ship by default on {i + 1} of ten. " * 2 for i in range(4)}
    fake = types.ModuleType("src.search")
    fake.fetch_webpage_content = lambda url, t: {"success": True, "content": pages[url], "title": url.split("/")[2]}

    class Run(dr.DeepResearcher):
        async def _search(self, q):
            return [{"url": u, "title": u.split("/")[2]} for u in pages]

        async def _llm(self, messages, temperature=0.3, max_tokens=4096, timeout=60, thinking=None):
            self._meter.add(messages, "x")
            p = messages[0]["content"]
            if "research strategist" in p:
                return json.dumps({"sub_questions": ["Layouts?", "Themes?", "Density?"]})
            if "planning web searches" in p:
                return json.dumps(["dashboard layouts", "dashboard themes"])
            if "Extract relevant information" in p:
                page = messages[1]["content"]
                m = re.search(r"Bento grids appear on \d+ percent of dashboards at site \d+", page)
                c = re.search(r"Dark themes ship by default on \d+ of ten", page)
                return json.dumps({"rational": "r", "evidence": "e", "summary": "s", "claims": [
                    {"claim": m.group(0), "quote": m.group(0), "sq": 1},
                    {"claim": c.group(0), "quote": c.group(0), "sq": 2}]})
            if "writing one section" in p:
                ids = re.findall(r"\[(E\d+)\]", p)
                return " ".join(f"A fact [{i}]." for i in dict.fromkeys(ids))
            if "sections of a research report" in p:
                return json.dumps({"title": "Dashboards", "summary": "Grids [E1].", "conclusion": "Dark [E2]."})
            if "Check each sentence" in p:
                return "[]"
            return "NO"

    monkeypatch.setattr(dr, "DeepResearcher", Run)
    monkeypatch.setattr(rw, "free_agent_slots", lambda: 8)
    monkeypatch.setattr(rw, "is_local", lambda ep: False)
    monkeypatch.setattr(rw, "billed", lambda ep: True)
    monkeypatch.setattr(R, "where", lambda owner, sid: {"task_id": "t-e2e", "title": "Goal", "url": PAID,
                                                        "model": "m", "headers": {}})
    charged = []
    monkeypatch.setattr(R, "charge", lambda task_id, tokens, url: charged.append(tokens))
    import src.settings as settings
    real = settings.get_setting
    monkeypatch.setattr(settings, "get_setting",
                        lambda k, d=None: "3" if k == "research_parallel"
                        else (False if k in ("research_semantic_rerank", "research_search_fanout") else real(k, d)))
    monkeypatch.setitem(sys.modules, "src.search", fake)
    try:
        out = asyncio.run(R.research(ADA, "s-1", {"question": "modern dashboard design", "minutes": 1}))
    finally:
        for k in [k for k, e in research_handler._active_tasks.items() if e.get("apollo_task") == "t-e2e"]:
            research_handler.forget(k)
    said = out["output"]
    assert out["exit_code"] == 0, out
    assert "8 claims from 4 pages" in said
    assert '"Bento grids appear on 20 percent of dashboards at site 0"' in said
    assert "## References" in said
    linked = set(re.findall(r"\]\((https://[^)]+)\)", said))
    assert linked and linked <= set(pages)
    assert charged and charged[0] > 0


def test_a_finished_run_stays_in_the_library_as_apollos(fake_run, _one_live_handler):
    """`B2534`. The run is saved where the person's own runs are, owner-scoped
    and labelled, so its report outlives the live entry."""
    out = asyncio.run(R.research(ADA, "s-1", {"question": "modern dashboard design"}))
    saved = json.loads((_one_live_handler / f"{out['research_session_id']}.json").read_text())
    assert saved["owner"] == ADA and saved["by"] == "apollo"
    assert saved["query"] == "modern dashboard design" and saved["status"] == "done"
    for k in [k for k, e in research_handler._active_tasks.items() if e.get("apollo_task") == "t-1"]:
        research_handler.forget(k)
