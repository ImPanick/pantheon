# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2535`. Deep Research gives its light work to a light model (`DR-5`).

Plan item 29, the next after the three phases: *"Per-role model routing
(local for queries and extraction, stronger model for outline, writing and
verification)"*. Every call of a run went to one model, so a run on a paid
model paid for reading every page, and one on a large local model spent most
of its time choosing searches and reading.
"""

import asyncio
import json
import re
from pathlib import Path

import pytest

import src.research_handler as rh
import src.research_workers as rw
from src.deep_research import DeepResearcher

ROOT = Path(__file__).resolve().parents[1]
MAIN = ("https://api.paid.example/v1/chat/completions", "big-model", {"Authorization": "x"})
LIGHT = ("http://localhost:1234/v1/chat/completions", "small-model", None)


def _calls(monkeypatch):
    seen = []

    async def fake(url, model, messages, **kw):
        seen.append((url, model, messages[0]["content"]))
        p = messages[0]["content"]
        if "research strategist" in p:
            return json.dumps({"sub_questions": ["A?", "B?"]})
        if "planning web searches" in p:
            return json.dumps(["q one", "q two"])
        return "general"

    import src.llm_core as llm_core
    monkeypatch.setattr(llm_core, "llm_call_async", fake)
    return seen


def _researcher(light=LIGHT, **kw):
    return DeepResearcher(MAIN[0], MAIN[1], MAIN[2], max_rounds=3, max_time=60, light_llm=light, **kw)


def test_searches_and_the_category_go_to_the_light_model_and_the_plan_does_not(monkeypatch):
    seen = _calls(monkeypatch)
    r = _researcher()
    asyncio.run(r._create_plan("q"))
    asyncio.run(r._classify_category("q"))
    asyncio.run(r._generate_queries("q", "", 1))
    by = {("plan" if "research strategist" in p else "queries" if "planning web searches" in p else "category"): (u, m)
          for u, m, p in seen}
    assert by["plan"] == (MAIN[0], MAIN[1])
    assert by["category"] == (LIGHT[0], LIGHT[1])
    assert by["queries"] == (LIGHT[0], LIGHT[1])


def test_reading_a_page_is_light_work_and_writing_is_not():
    src = (ROOT / "src/deep_research.py").read_text()
    # A direct call, or the step handed to `json_reply` (`DR-6`).
    light = [src[m.end():m.end() + 600] for m in re.finditer(r"self\._llm_light\b(?!\()|await self\._llm_light\(", src)]
    assert any("CLAIM_EXTRACTOR" in c for c in light)
    assert len(light) == 3, "category, searches and reading pages; nothing else"
    writer = (ROOT / "src/research_writer.py").read_text()
    assert "_llm_light" not in writer


def test_with_no_light_model_every_call_is_the_runs_own(monkeypatch):
    seen = _calls(monkeypatch)
    r = _researcher(light=None)
    asyncio.run(r._generate_queries("q", "", 1))
    assert {(u, m) for u, m, _ in seen} == {(MAIN[0], MAIN[1])}


def test_a_free_light_model_adds_nothing_to_the_paid_count(monkeypatch):
    _calls(monkeypatch)
    monkeypatch.setattr(rw, "billed", lambda url: "paid" in (url or ""))
    r = _researcher(count_tokens=True)
    asyncio.run(r._start_meter())
    asyncio.run(r._generate_queries("q", "", 1))
    assert r._meter.billed and r._meter.used == 0
    asyncio.run(r._create_plan("q"))
    assert r._meter.used > 0


def test_auto_asks_the_light_model_how_many_researchers(monkeypatch):
    monkeypatch.setattr(rw, "is_local", lambda url: "localhost" in (url or ""))
    monkeypatch.setattr(rw, "free_agent_slots", lambda: 8)
    r = _researcher(parallel="auto")
    r.sub_questions = ["A?", "B?", "C?"]
    asyncio.run(r._plan_team())
    assert (r.workers_planned, r.workers_why) == (1, "local model")


def _setting(monkeypatch, pair, resolved):
    import src.settings as settings
    import src.endpoint_resolver as er
    monkeypatch.setattr(settings, "get_user_setting_pair", lambda a, b, owner, s=None: pair)
    monkeypatch.setattr(settings, "load_settings", lambda: {})
    monkeypatch.setattr(er, "resolve_endpoint", lambda prefix, **kw: resolved)
    monkeypatch.setattr(rw, "billed", lambda url: "paid" in (url or ""))


def test_an_empty_setting_is_no_light_model_not_the_utility_model(monkeypatch):
    _setting(monkeypatch, ("", ""), LIGHT)
    assert rh.research_light_llm(MAIN[0], MAIN[1], "ada") is None


def test_a_paid_run_hands_light_work_to_a_local_model(monkeypatch):
    _setting(monkeypatch, ("ep-local", "small-model"), LIGHT)
    assert rh.research_light_llm(MAIN[0], MAIN[1], "ada") == LIGHT


def test_a_local_run_never_hands_its_pages_to_a_paid_model(monkeypatch):
    _setting(monkeypatch, ("ep-paid", "cheap"), ("https://api.paid.example/v1/chat/completions", "cheap", {}))
    assert rh.research_light_llm(LIGHT[0], LIGHT[1], "ada") is None


def test_the_runs_own_model_or_no_model_is_no_light_model(monkeypatch):
    _setting(monkeypatch, ("ep", "big-model"), MAIN)
    assert rh.research_light_llm(MAIN[0], MAIN[1], "ada") is None
    _setting(monkeypatch, ("ep", "x"), (LIGHT[0], None, None))
    assert rh.research_light_llm(MAIN[0], MAIN[1], "ada") is None


@pytest.mark.parametrize("path", ["src/research_handler.py", "src/task_scheduler.py", "src/apollo/research.py"])
def test_every_run_takes_the_light_model(path):
    src = (ROOT / path).read_text()
    for call in re.findall(r"DeepResearcher\((.*?)\n\s*\)", src, flags=re.S):
        assert "light_llm=" in call and "research_light_llm" in call, path


def test_the_setting_is_per_person_and_cleared_with_its_endpoint():
    from src.settings import DEFAULT_SETTINGS
    from src import settings
    from routes.model_routes import _ENDPOINT_SETTING_FIELDS
    assert DEFAULT_SETTINGS["research_light_endpoint_id"] == "" and DEFAULT_SETTINGS["research_light_model"] == ""
    assert {"research_light_endpoint_id", "research_light_model"} <= settings._PER_USER_KEYS
    assert _ENDPOINT_SETTING_FIELDS["research_light_endpoint_id"][0] == "research_light_model"


def test_the_research_card_draws_and_saves_it():
    page = (ROOT / "static/index.html").read_text()
    js = (ROOT / "static/js/settings.js").read_text()
    assert 'id="set-researchLightEndpoint"' in page and 'id="set-researchLightModel"' in page
    assert "payload.research_light_endpoint_id" in js and "payload.research_light_model" in js
