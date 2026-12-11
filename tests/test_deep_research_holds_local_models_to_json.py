# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2536`. Deep Research holds a local model to the JSON it asks for (`DR-6`).

Plan item 30: *"Local-model hardening: schema-constrained JSON through LM
Studio's `response_format`, repair retries."* Every step of a run that wants
JSON (the plan, the searches, reading a page, the outline, the report's frame,
verification) read the reply with tolerant parsers and, when a small local
model wrote prose instead, fell back: no sub-questions, the question as the
only search, a page kept as raw text with no claims, an outline built by the
harness, verification skipped. Now a self-hosted model's server is asked to
hold the reply to the step's shape, and a reply that still does not parse is
sent back once to be fixed before the step falls back.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

import src.llm_core as llm_core
import src.research_workers as rw
from src import research_writer
from src.deep_research import CLAIMS_SCHEMA, PLAN_SCHEMA, QUERIES_SCHEMA, DeepResearcher
from src.research_evidence import EvidenceLedger
from tests.helpers.no_endpoint import no_endpoint_answers

LOCAL = "http://192.168.1.22:1234/v1/chat/completions"
PAID = "https://api.paid.example/v1/chat/completions"


def _researcher(url=LOCAL):
    return DeepResearcher(url, "m", None, max_rounds=3, max_time=60)


def _model(monkeypatch, replies):
    """The model behind `llm_call_async`: each call takes the next reply, and
    what it was sent is kept."""
    sent = []
    replies = list(replies)

    async def fake(url, model, messages, **kw):
        sent.append({"messages": messages, **kw})
        return replies.pop(0) if replies else "no JSON here"

    monkeypatch.setattr(llm_core, "llm_call_async", fake)
    monkeypatch.setattr(rw, "is_local", lambda url: "192.168" in (url or ""))
    return sent


def test_a_local_runs_steps_ask_its_server_for_their_shape(monkeypatch):
    sent = _model(monkeypatch, [json.dumps({"sub_questions": ["A?"]}), json.dumps(["q one"])])
    r = _researcher()
    asyncio.run(r._create_plan("q"))
    asyncio.run(r._generate_queries("q", "", 1))
    assert sent[0]["json_schema"] == PLAN_SCHEMA
    assert sent[1]["json_schema"] == QUERIES_SCHEMA


def test_a_paid_run_sends_no_shape(monkeypatch):
    sent = _model(monkeypatch, [json.dumps(["q one"])])
    asyncio.run(_researcher(PAID)._generate_queries("q", "", 1))
    assert "json_schema" not in sent[0]


def test_a_step_that_wants_no_json_sends_no_shape(monkeypatch):
    sent = _model(monkeypatch, ["NO"])
    r = _researcher()
    asyncio.run(r._should_stop("q", "report", 1))
    assert "json_schema" not in sent[0]


def test_a_reply_that_is_not_json_is_asked_for_once_more(monkeypatch):
    sent = _model(monkeypatch, ["Here are some searches: one, two.", json.dumps(["q one", "q two"])])
    r = _researcher()
    queries = asyncio.run(r._generate_queries("q", "", 1))
    assert queries == ["q one", "q two"]
    assert len(sent) == 2
    repair = sent[1]["messages"]
    assert repair[-2] == {"role": "assistant", "content": "Here are some searches: one, two."}
    assert repair[-1]["content"] == research_writer.REPAIR_PROMPT
    assert sent[1]["temperature"] == 0.0


def test_only_once_then_the_step_falls_back_as_before(monkeypatch):
    sent = _model(monkeypatch, ["prose", "more prose"])
    r = _researcher()
    queries = asyncio.run(r._generate_queries("x", "", 1))
    assert len(sent) == 2
    assert queries == ["x"], "round 1 still searches the question (B2029)"


def test_a_reply_that_parses_is_not_asked_again(monkeypatch):
    sent = _model(monkeypatch, [json.dumps({"sub_questions": ["A?", "B?"]})])
    r = _researcher()
    asyncio.run(r._create_plan("q"))
    assert len(sent) == 1 and r.sub_questions == ["A?", "B?"]


def test_reading_a_page_gets_its_claims_on_the_second_try(monkeypatch):
    page = "Sales of X rose 12 percent in 2025. " * 3
    good = json.dumps({"rational": "r", "evidence": "e", "summary": "X grew",
                       "claims": [{"claim": "X grew 12% in 2025",
                                   "quote": "Sales of X rose 12 percent in 2025.", "sq": 0}]})
    sent = _model(monkeypatch, ["The page says X grew.", good])
    r = _researcher()
    r.sub_questions = []
    r.ledger = EvidenceLedger()
    found = asyncio.run(r._extract("https://a.example/x", "X", page, "q"))
    assert sent[0]["json_schema"] == CLAIMS_SCHEMA
    assert found and found["claims"], "the claim reached the ledger, not raw text"


def test_the_writer_repairs_its_outline_frame_and_verification():
    calls = []

    async def llm(messages, **kw):
        calls.append((research_writer.JSON_SCHEMA.get(), messages))
        if messages[-1]["content"] == research_writer.REPAIR_PROMPT:
            return json.dumps({"title": "T", "summary": "S", "conclusion": "C"})
        return "Title: T. Summary: S."

    frame = asyncio.run(research_writer.write_frame(llm, "q", [("A", "text")]))
    assert frame == {"title": "T", "summary": "S", "conclusion": "C"}
    assert [c[0] for c in calls] == [research_writer.FRAME_SCHEMA] * 2
    assert research_writer.JSON_SCHEMA.get() is None, "the shape does not outlive the step"


def test_the_writers_steps_each_name_their_shape():
    import inspect
    src = inspect.getsource(research_writer)
    for name in ("OUTLINE_SCHEMA", "FRAME_SCHEMA", "VERIFY_SCHEMA"):
        assert src.count(name) >= 2, name


# ── the wire: what a self-hosted server is sent ─────────────────────────────

class _Resp:
    def __init__(self, status, payload=None, text=""):
        self.status_code = status
        self.is_success = 200 <= status < 300
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def wire(monkeypatch):
    no_endpoint_answers(monkeypatch)
    posted, answers = [], []
    llm_core._response_cache.clear()

    async def async_post(client, url, headers, json=None, **kwargs):
        posted.append(dict(json))
        return answers.pop(0) if answers else _Resp(200, {"choices": [{"message": {"content": "[]"}}]})

    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware_async", async_post)
    monkeypatch.setattr(llm_core, "_get_http_client", lambda: SimpleNamespace())
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda url: False)
    monkeypatch.setattr(llm_core, "note_model_activity", lambda *a, **k: None)
    yield posted, answers
    llm_core._response_cache.clear()


_MSG = [{"role": "user", "content": "List searches"}]


def test_the_shape_goes_as_response_format(wire):
    posted, _ = wire
    asyncio.run(llm_core.llm_call_async(LOCAL, "qwen", _MSG, max_tokens=50,
                                        json_schema=QUERIES_SCHEMA))
    assert posted[-1]["response_format"] == {"type": "json_schema", "json_schema": {
        "name": "reply", "strict": True, "schema": QUERIES_SCHEMA}}


def test_a_server_that_refuses_the_shape_is_asked_without_it(wire):
    posted, answers = wire
    answers.append(_Resp(400, text="Unrecognized field response_format"))
    out = asyncio.run(llm_core.llm_call_async(LOCAL, "qwen", _MSG, max_tokens=50,
                                              json_schema=QUERIES_SCHEMA, max_retries=1))
    assert out == "[]"
    assert "response_format" in posted[0] and "response_format" not in posted[1]


def test_no_shape_asked_is_no_field_sent(wire):
    posted, _ = wire
    asyncio.run(llm_core.llm_call_async(LOCAL, "qwen", _MSG, max_tokens=50))
    assert "response_format" not in posted[-1]
