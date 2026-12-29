# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3081`. A search knows what the conversation is about, and what in it is
private.

Before (78fc8c87b): the query writer was given the newest message alone, the
search never saw the conversation, and a private address or the name of the
person's own machine went to outside engines when a model wrote it in.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from services.search import relevance
from src import chat_processor as cp
from src import infra, search_subject
from src.agent_tools.web_tools import WebSearchTool
from src.prompt_security import untrusted_context_message

CHAT = [
    {"role": "system", "content": "You are Pantheon."},
    {"role": "user", "content": "I put a GPU server in the rack at 10.10.0.4 last week."},
    {"role": "assistant", "content": "A rack server like that runs loud."},
    untrusted_context_message("web page", "The restaurant server brings the menu."),
    {"role": "user", "content": "Look up server cooling for me."},
]


@pytest.fixture
def searched(monkeypatch):
    seen = []

    def fake(query, max_pages=5, time_filter=None, return_sources=False, budget=None, report=None, context=""):
        seen.append({"query": query, "context": context})
        return ("block", [])

    monkeypatch.setattr("src.search.comprehensive_web_search", fake)
    monkeypatch.setattr(cp, "comprehensive_web_search", fake)
    monkeypatch.setattr(infra, "names", lambda owner: [{"name": "mse-1"}, {"name": "router"}] if owner == "rowan" else [])
    return seen


def _tool(query, messages=(), owner="rowan"):
    async def run():
        search_subject.bind(messages)
        return await WebSearchTool().execute(json.dumps({"query": query}), {"owner": owner})
    return asyncio.run(run())


def test_the_conversation_is_what_people_said():
    typed, said = search_subject.read(CHAT)
    assert typed == "Look up server cooling for me."
    assert "GPU server in the rack" in said and "runs loud" in said
    assert "restaurant" not in said and "You are Pantheon" not in said


def test_the_agents_search_is_told_the_conversation(searched):
    _tool("server cooling", CHAT)
    assert "GPU server in the rack" in searched[0]["context"]
    assert searched[0]["query"] == "server cooling"


@pytest.mark.parametrize("query,sent", [
    ("server fan noise mse-1 10.10.0.4", "server fan noise"),
    ("nginx 502 behind nas.home.lan", "nginx 502 behind"),
    ("router firmware update", "router firmware update"),
    ("R630 idrac 192.168.1.20 login fails", "R630 idrac login fails"),
])
def test_what_is_private_does_not_reach_an_engine(searched, query, sent):
    out = _tool(query, CHAT)
    assert searched[0]["query"] == sent
    assert ("taken out of the query" in out["output"]) == (query != sent)


def test_what_the_person_typed_in_this_message_is_theirs_to_send(searched):
    _tool("what is 10.10.0.4", [{"role": "user", "content": "search the web for what is 10.10.0.4"}])
    assert searched[0]["query"] == "what is 10.10.0.4"


def test_an_earlier_message_is_not_this_one(searched):
    """The address was said in the chat, not in the message being answered."""
    _tool("GPU server 10.10.0.4 cooling", CHAT)
    assert searched[0]["query"] == "GPU server cooling"


def test_a_query_that_was_only_private_is_not_sent(searched):
    out = _tool("10.10.0.4", CHAT)
    assert searched == [] and out["exit_code"] == 1 and "not sent" in out["error"]


def test_one_runs_conversation_does_not_reach_another(searched):
    async def both():
        async def one(messages, query):
            search_subject.bind(messages)
            await asyncio.sleep(0.01)
            await WebSearchTool().execute(query, {})
        await asyncio.gather(asyncio.create_task(one(CHAT, "server a1")),
                             asyncio.create_task(one([{"role": "user", "content": "waiter tips"}], "server b2")))
    asyncio.run(both())
    got = {s["query"]: s["context"] for s in searched}
    assert "rack" in got["server a1"] and got["server b2"] == "waiter tips"


def test_the_chats_query_writer_reads_the_conversation(monkeypatch, searched):
    asked = {}

    async def model(url, name, messages, **kw):
        asked["messages"] = messages
        return "rack server cooling mse-1"

    monkeypatch.setattr("src.llm_core.llm_call_async", model)
    session = SimpleNamespace(endpoint_url="http://x/v1", model="m", headers={}, owner="rowan", history=CHAT)
    q = asyncio.run(cp.generate_search_query("Look up server cooling for me.", session))
    assert q == "rack server cooling"
    text = "\n".join(m["content"] for m in asked["messages"])
    assert "GPU server in the rack" in text and "restaurant" not in text
    assert asked["messages"][-1]["content"] == "Look up server cooling for me."
    assert text.count("Look up server cooling") == 1, "the newest message was given twice"


def test_deep_researchs_question_is_checked_too(monkeypatch, searched):
    from src.tools import research
    posted = {}

    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None

        async def post(self, url, json=None, headers=None):
            posted.update(json)
            return SimpleNamespace(status_code=200, json=lambda: {"session_id": "s"})

    monkeypatch.setattr("httpx.AsyncClient", Client)

    async def run():
        search_subject.bind(CHAT)
        return await research.do_trigger_research(json.dumps({"topic": "Quiet cooling for mse-1 at 10.10.0.4"}), "rowan")
    asyncio.run(run())
    assert posted["query"] == "Quiet cooling for at"


@pytest.mark.parametrize("text", [
    "sk-abcdef1234567890", "alex@example.com", "/home/alex/notes", r"C:\Users\alex\key.txt",
    "aa:bb:cc:dd:ee:ff", "fe80:0:0:0:1:2:3:4", "nas.local", "+1 907 555 0143",
])
def test_every_private_kind_is_taken_out(text):
    assert relevance.keep_private(f"reset {text} now") == "reset now"


@pytest.mark.parametrize("text", [
    "Debian 13.1 release notes", "python 3.13.1 wheel", "RTX 5090 vs RX 9070 XT", "G292-Z20 rev 100",
    "CVE-2026-137940 pillow", "ISO 27001 2022 controls", "best 2026 laptops under 1500",
])
def test_ordinary_queries_are_sent_as_they_are(text):
    assert relevance.keep_private(text, names=["mse-1", "router", "web"]) == text
