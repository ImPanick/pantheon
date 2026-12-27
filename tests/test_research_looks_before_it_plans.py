# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3080`. Deep Research searches the question's own words before a model
plans anything, and stops at once, with the reason, when search is down.

The owner's run asked about a "G292-Z20" and ended after 6:51 with 0 sources.
The model decided the machine was an HPE ProLiant DL380 Gen10, wrote every
query about that with ``site:hpe.com``, and each round asked the same thing
again. A search that no engine would answer looked the same: two rounds, a
plan and seven minutes before "The search engine returned nothing."

The general case, not that product: the names below come from several fields.

Failing before the fix (78fc8c87b): the model's guess is the first query sent,
`stopped` is `no_results` after two rounds, and there is no `stopped_why`.
"""
import asyncio
import json

import pytest

import src.search.core as search_core
from services.search.analytics import RateLimitError, SearchDownError
from src import llm_core
from src.deep_research import DeepResearcher

# question, the name in it, a model's wrong guess at what it is
CASES = [
    ("What CPUs does the G292-Z20 GPU server take, and how loud is it?", "G292-Z20",
     "HPE ProLiant DL380 Gen10 G292-Z20 site:hpe.com"),
    ("How often should I service a Stihl MS261 chainsaw?", "MS261",
     "Husqvarna Rancher 455R MS261 service manual site:husqvarna.com"),
    ("Is the WH-1000XM6 comfortable with glasses?", "WH-1000XM6",
     "Bose QuietComfort QC45 WH-1000XM6 review site:bose.com"),
]


class World:
    """The web and the model. A search answers with pages that hold every word
    of the query; the model guesses, as a small local one does."""

    def __init__(self, monkeypatch, name="", guess="", fail=None, pages=None):
        self.sent, self.prompts, self.events, self.read = [], [], [], []
        self.name, self.guess, self.fail = name, guess, fail
        self.pages = pages if pages is not None else [
            {"title": f"{name} overview", "url": f"https://maker.example/{name.lower()}",
             "snippet": f"Everything about the {name}: what it is, who makes it and how it is used."}]
        monkeypatch.setattr(search_core, "_call_provider", self.search)
        monkeypatch.setattr(search_core, "_build_provider_chain", lambda p: ["searxng"])
        monkeypatch.setattr("src.search.providers._get_search_settings", lambda: {"search_provider": "searxng"})
        monkeypatch.setattr("src.search.fetch_webpage_content", self.fetch, raising=False)
        monkeypatch.setattr(llm_core, "llm_call_async", self.model)

    def search(self, provider, query, count, time_filter=None):
        self.sent.append(query)
        if self.fail:
            raise self.fail
        if "site:" in query:
            return []
        words = query.lower().split()
        text = [(p, f"{p['title']} {p['snippet']}".lower()) for p in self.pages]
        return [dict(p) for p, t in text if sum(w in t for w in words) * 2 >= len(words)]

    def fetch(self, url, *a, **k):
        self.read.append(url)
        return {"success": True, "url": url, "title": "", "content": f"The {self.name} weighs 5 kg. " * 40}

    async def model(self, url, model, messages, **kw):
        prompt = messages[0]["content"]
        self.prompts.append("\n".join(str(m["content"]) for m in messages))
        if "research strategist" in prompt:
            return json.dumps({"sub_questions": ["What is it?"], "key_topics": [], "success_criteria": "x",
                               "perspectives": [], "time_sensitive": True, "needs_academic": False})
        if "planning web searches" in prompt:
            return json.dumps([self.guess] if self.guess else ["zebra yodelling handbook"])
        if "exactly ONE category" in prompt:
            return "general"
        if "claims" in prompt.lower():
            return json.dumps({"claims": [{"claim": f"The {self.name} weighs 5 kg.",
                                           "quote": f"The {self.name} weighs 5 kg.", "sq": 1}]})
        return "NO"

    def run(self, question, **kw):
        kw.setdefault("max_rounds", 2)
        r = DeepResearcher("http://127.0.0.1:1234/v1/chat/completions", "m", max_time=60,
                           semantic_rerank=False, verify_report=False,
                           progress_callback=self.events.append, **kw)
        self.answer = asyncio.run(r.research(question))
        return r


@pytest.mark.parametrize("question,name,guess", CASES, ids=[c[1] for c in CASES])
def test_the_name_is_searched_as_written_before_any_guess(monkeypatch, question, name, guess):
    w = World(monkeypatch, name, guess)
    r = w.run(question)
    assert name in w.sent[0] and not any(g in w.sent[0] for g in guess.split() if g != name), w.sent
    plan = next(p for p in w.prompts if "research strategist" in p)
    assert f"{name} overview" in plan, "the plan was written without knowing what the thing is"
    assert w.read, "the first look's page was not read"
    assert len(r.ledger) >= 1 and r.stopped == ""


@pytest.mark.parametrize("question,name,guess", CASES, ids=[c[1] for c in CASES])
def test_a_guessed_maker_model_or_site_never_reaches_the_engine(monkeypatch, question, name, guess):
    w = World(monkeypatch, name, guess)
    w.run(question)
    wrong = {t for t in guess.split() if t != name and (t[0].isupper() or "site:" in t)}
    for q in w.sent:
        assert name in q and not wrong & set(q.split()), w.sent


def test_a_model_the_pages_name_is_kept(monkeypatch):
    """A name the reading turned up is knowledge, not a guess."""
    w = World(monkeypatch, "G292-Z20", "G292-Z20 GIGABYTE EPYC 7742 support", pages=[
        {"title": "GIGABYTE G292-Z20 GPU server", "url": "https://maker.example/g292-z20",
         "snippet": "The G292-Z20 is a 2U server from GIGABYTE that takes one EPYC 7742 processor."}])
    w.run("What CPUs does the G292-Z20 GPU server take?")
    assert "G292-Z20 GIGABYTE EPYC 7742 support" in w.sent


def test_an_open_question_may_be_answered_with_names(monkeypatch):
    w = World(monkeypatch, "", "Dell PowerEdge R760xa GPU count")
    w.run("Which rack servers hold the most GPUs?")
    assert "Dell PowerEdge R760xa GPU count" in w.sent


DOWN = SearchDownError("Web search is blocked right now: Google asked for a CAPTCHA and Bing refused the request.",
                       fix="Open Settings to pick other engines.")


@pytest.mark.parametrize("kw", [{}, {"heavy": 2}, {"parallel": "3"}], ids=["plain", "heavy", "team"])
def test_a_search_that_is_down_is_said_before_any_planning(monkeypatch, kw):
    w = World(monkeypatch, "G292-Z20", "x", fail=DOWN)
    r = w.run("What is the G292-Z20 GPU server?", **kw)
    assert len(w.sent) == 1, f"a blocked engine was asked again: {w.sent}"
    assert w.prompts == [], "the model planned a run that could not search"
    assert r.stopped == "search_down"
    assert "Google asked for a CAPTCHA" in r.stopped_why and "Open Settings" in r.stopped_why
    assert "Google asked for a CAPTCHA" in w.answer
    assert [e for e in w.events if e.get("phase") == "error"][0]["message"] == r.stopped_why


def test_search_that_goes_down_part_way_stops_in_that_round(monkeypatch):
    w = World(monkeypatch, "G292-Z20", "G292-Z20 noise", pages=[])
    real = w.search

    def then_blocked(provider, query, count, time_filter=None):
        if len(w.sent) >= 2:
            w.fail = DOWN
        return real(provider, query, count, time_filter)

    monkeypatch.setattr(search_core, "_call_provider", then_blocked)
    r = w.run("What is the G292-Z20 GPU server?", max_rounds=8, max_empty_rounds=5)
    assert r.round_count == 1 and r.stopped == "search_down"


def test_a_provider_that_fails_is_named(monkeypatch):
    w = World(monkeypatch, "G292-Z20", "x", fail=RuntimeError("HTTP 500 from the provider"))
    r = w.run("What is the G292-Z20 GPU server?")
    assert r.stopped == "search_down" and "HTTP 500 from the provider" in r.stopped_why


def test_a_rate_limit_is_a_pause_and_not_down(monkeypatch):
    w = World(monkeypatch, "G292-Z20", "x", fail=RateLimitError("held", host="h", retry_in=5))
    r = w.run("What is the G292-Z20 GPU server?", max_empty_rounds=1)
    assert r.stopped == "no_results" and w.prompts, "a short hold ended the run"


def test_switched_off_is_said_at_once(monkeypatch):
    w = World(monkeypatch, "G292-Z20", "x")
    monkeypatch.setattr("src.search.providers._get_search_settings", lambda: {"search_provider": "disabled"})
    r = w.run("What is the G292-Z20 GPU server?")
    assert r.stopped == "no_search_provider" and "Settings" in r.stopped_why and w.prompts == []


def test_a_round_that_found_nothing_changes_the_next_ones_queries(monkeypatch):
    """The searches that came back empty go to the planner, and one that did is
    asked again in fewer words before the round is given up."""
    w = World(monkeypatch, "", "obscure marmalade spoon catalogue volume index appendix", pages=[])
    r = w.run("Tell me about antique marmalade spoons", max_empty_rounds=3, max_rounds=3)
    long = "obscure marmalade spoon catalogue volume index appendix"
    assert long in w.sent and "obscure marmalade spoon catalogue" in w.sent, w.sent
    later = [p for p in w.prompts if "planning web searches" in p][1]
    assert "found nothing on the subject" in later and long in later
    assert r.stopped in ("no_results", "no_queries")


def test_a_run_that_found_nothing_says_what_it_tried(monkeypatch):
    w = World(monkeypatch, "", "marmalade spoons", pages=[])
    r = w.run("Tell me about antique marmalade spoons", max_empty_rounds=1)
    assert r.stopped == "no_results"
    assert "searches ran and found nothing" in r.stopped_why and "marmalade" in r.stopped_why


def test_pages_about_something_else_are_not_read(monkeypatch):
    w = World(monkeypatch, "", "rack server cooling", pages=[])
    off = [{"title": "How to become a restaurant server", "url": f"https://food.example/{i}",
            "snippet": "A server greets guests, takes orders and serves food in a restaurant."} for i in range(5)]

    def junk(provider, query, count, time_filter=None):
        w.sent.append(query)
        return [dict(r) for r in off]

    monkeypatch.setattr(search_core, "_call_provider", junk)
    r = w.run("How do I cool a rack server in a small room?", max_empty_rounds=1)
    assert w.read == [] and not r.urls_fetched


def test_a_private_name_and_address_stay_home(monkeypatch):
    from src import infra
    monkeypatch.setattr(infra, "names", lambda owner: [{"name": "mse-1"}, {"name": "router"}])
    w = World(monkeypatch, "", "proxmox upgrade mse-1 10.10.0.4 router firmware")
    w.run("How do I upgrade Proxmox safely?", owner="rowan")
    assert "proxmox upgrade router firmware" in w.sent
    assert not any("mse-1" in q or "10.10" in q for q in w.sent), w.sent


def test_a_page_that_names_the_thing_only_inside_is_read(monkeypatch):
    """`B3081`. The model extracts from the write-up whose title says nothing,
    and never sees the page that turned out to be about something else."""
    pages = {"https://code.example/homelab": "Contents and noise. " * 60 + "I bought a used G292-Z20. " + "It is loud. " * 30,
             "https://food.example/server": "Bring the menu, then the water. " * 40}
    rows = [{"title": "homelab: The bare metal in my basement", "url": "https://code.example/homelab",
             "snippet": "The bare metal in my basement. Contribute by creating an account."},
            {"title": "How to be a restaurant server", "url": "https://food.example/server",
             "snippet": "Skills, pay and tips for the people who serve food and drinks."}]
    r = DeepResearcher("http://127.0.0.1:1/v1/chat/completions", "m", max_time=60)
    r._question = "How loud is the G292-Z20?"

    async def words(query):
        return [dict(x) for x in rows], True
    monkeypatch.setattr(r, "_search_words", words)
    monkeypatch.setattr("src.search.fetch_webpage_content", lambda url, *a, **k: {
        "success": True, "url": url, "title": "", "content": pages[url]}, raising=False)
    seen = []

    async def extract(url, *a, **k):
        seen.append(url)
        return {"url": url}
    monkeypatch.setattr(r, "_extract", extract)

    async def run():
        for row in await r._search("G292-Z20 noise"):
            await r._fetch_and_extract(row["url"], r._question, row["title"])
    asyncio.run(run())
    assert seen == ["https://code.example/homelab"]
