# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2531`. Deep Research reads the right sources (`DR-2`).

Failing repros on the Phase 1 commit (22c04729):

- One query with many hits took the whole round: `_search_and_extract` filled
  ``max_urls_per_round * len(queries)`` from the first result list before it
  looked at the second, so the other queries of the round were never read.
- A query went to one provider; the keyless engines in the person's own
  fallback chain were asked only after the primary came back empty.
- A run could not be held to the sites the person named, and a question about
  now searched with no time filter.

And what the retrieval layer adds: results ordered by what they say about the
question (the embedding lane when one runs) and how credible the site is,
passages chosen by meaning, scholarly sources that ship OFF (`Law 16`), and
the person's own documents read owner-scoped.
"""
import asyncio
import json
import re
import sys
import types

import pytest

from src import research_retrieval as rr
from src.deep_research import DeepResearcher
from src.research_evidence import EvidenceLedger, references_section, select_passages


class FakeEmbedder(rr.Embedder):
    """Unit vectors over a tiny vocabulary of meanings, so a paraphrase that
    shares no word with the question still scores as the same meaning."""

    MEANINGS = {
        "cost": ("price", "cost", "cheap", "expensive", "dollars", "afford"),
        "speed": ("fast", "latency", "quick", "speed", "milliseconds"),
        "spam": ("coupon", "best", "top", "deal"),
    }

    def __init__(self):
        super().__init__(client_factory=lambda: None)
        self._dead = False
        self._tried = True
        self._client = object()

    def vectors(self, texts):
        rows = []
        for t in texts:
            low = t.lower()
            v = [sum(low.count(w) for w in words) for words in self.MEANINGS.values()]
            n = sum(x * x for x in v) ** 0.5 or 1.0
            rows.append([x / n for x in v])
        return rows


def test_a_query_with_many_hits_does_not_take_the_round():
    r = DeepResearcher("http://x", "m", max_urls_per_round=2)
    first = [{"url": f"https://a{i}.example/", "title": "a"} for i in range(6)]
    second = [{"url": f"https://b{i}.example/", "title": "b"} for i in range(6)]
    picked = r._pick_pages([first, second], 2)
    hosts = [p["url"].split("/")[2][0] for p in picked]
    # On 22c04729 the round read a0..a3 and nothing the second query found.
    assert hosts.count("a") == 2 and hosts.count("b") == 2
    assert [p["url"] for p in picked][:2] == ["https://a0.example/", "https://b0.example/"]


def test_credibility_puts_primary_sources_above_content_farms():
    assert rr.credibility("https://arxiv.org/abs/2401.1") > rr.credibility("https://en.wikipedia.org/wiki/X")
    assert rr.credibility("https://www.nist.gov/x") > rr.credibility("https://someblog.com/x")
    assert rr.credibility("https://someblog.com/x") > rr.credibility("https://www.pinterest.com/pin/1")
    assert rr.credibility("https://someblog.com/x", "Top 10 best VPNs in 2026") < rr.credibility("https://someblog.com/x")
    assert rr.credibility("library://notes.pdf") >= 0.9


def test_rerank_orders_by_meaning_and_credibility():
    results = [
        {"url": "https://deals.example/coupons", "title": "Top 10 best GPU deals coupon",
         "snippet": "best deal coupon top"},
        {"url": "https://www.nist.gov/report", "title": "What a GPU hour costs",
         "snippet": "The price per hour in dollars, and what teams can afford."},
    ]
    ranked = rr.rerank("How much does GPU compute cost?", "gpu cost", results, FakeEmbedder())
    assert ranked[0]["url"] == "https://www.nist.gov/report"
    # The dicts come back as they went in: callers and tests compare them.
    assert ranked[0] is results[1]


def test_no_embedding_client_still_ranks():
    class Down(rr.Embedder):
        def __init__(self):
            super().__init__(client_factory=lambda: (_ for _ in ()).throw(OSError("no lane")))
    results = [{"url": "https://www.pinterest.com/x", "title": "gpu cost"},
               {"url": "https://docs.example.org/gpu", "title": "gpu cost"}]
    ranked = rr.rerank("gpu cost", "gpu cost", results, Down())
    assert {r["url"] for r in ranked} == {r["url"] for r in results}
    assert ranked[0]["url"] == "https://docs.example.org/gpu"


def test_passages_are_chosen_by_meaning_too():
    filler = "Unrelated material about gardens and weather patterns. " * 3
    para = "Teams said it was hard to afford; each run was expensive in dollars."
    page = "\n\n".join([filler] * 20 + [para] + [filler] * 12)
    question = "What is the cost?"
    lexical = select_passages(page, question, 2400)
    semantic = select_passages(page, question, 2400, FakeEmbedder().passage_scorer())
    assert "afford" not in lexical          # shares no word with the question
    assert "afford" in semantic


def test_fan_out_asks_keyless_engines_and_spares_paid_ones():
    assert rr.fan_out_providers(["searxng", "brave", "duckduckgo"], True) == ["searxng", "duckduckgo"]
    assert rr.fan_out_providers(["brave", "tavily"], True) == ["brave"]
    assert rr.fan_out_providers(["searxng", "duckduckgo"], False) == ["searxng"]


def _install(monkeypatch, chain, call):
    providers_mod = types.ModuleType("src.search.providers")
    providers_mod._get_search_settings = lambda: {"search_provider": chain[0]}
    core_mod = types.ModuleType("src.search.core")
    core_mod._build_provider_chain = lambda provider: list(chain)
    core_mod._call_provider = call
    monkeypatch.setitem(sys.modules, "src.search.providers", providers_mod)
    monkeypatch.setitem(sys.modules, "src.search.core", core_mod)


def _researcher(**kw):
    kw.setdefault("semantic_rerank", False)
    return DeepResearcher("http://x", "m", **kw)


def test_a_query_goes_to_the_persons_keyless_engines_at_once(monkeypatch):
    asked = []

    def call(prov, q, n, *tf):
        asked.append(prov)
        return [{"url": f"https://{prov}.example/{q.split()[0]}", "title": q}]

    _install(monkeypatch, ["searxng", "brave", "duckduckgo"], call)
    r = _researcher(search_fanout=True)
    out = asyncio.run(r._search("solar cost"))
    assert sorted(asked) == ["duckduckgo", "searxng"]          # brave is keyed: never asked
    assert {u["url"].split("/")[2] for u in out} == {"searxng.example", "duckduckgo.example"}


def test_a_run_is_held_to_its_sites(monkeypatch):
    seen = []

    def call(prov, q, n, *tf):
        seen.append(q)
        return [{"url": "https://www.nngroup.com/articles/x", "title": "ok"},
                {"url": "https://spam.example/x", "title": "off-site"}]

    _install(monkeypatch, ["searxng"], call)
    r = _researcher(sites="nngroup.com, https://web.dev/")
    out = asyncio.run(r._search("form design"))
    assert seen == ["form design (site:nngroup.com OR site:web.dev)"]
    assert [o["url"] for o in out] == ["https://www.nngroup.com/articles/x"]


def test_a_question_about_now_searches_the_last_year_first(monkeypatch):
    filters = []

    def call(prov, q, n, *tf):
        filters.append(tf[0] if tf else None)
        return [] if tf else [{"url": "https://x.example/", "title": "t"}]

    _install(monkeypatch, ["searxng"], call)
    r = _researcher()
    r.time_sensitive = True
    out = asyncio.run(r._search("latest gpu prices"))
    assert filters == ["year", None]      # too narrow is not an answer: asked again without
    assert out and out[0]["url"] == "https://x.example/"


def test_the_planner_gives_perspectives_recency_and_papers():
    r = _researcher()

    async def llm(messages, **kw):
        return json.dumps({"sub_questions": ["a?"], "perspectives": ["designer", "user", "critic"],
                           "time_sensitive": "true", "needs_academic": True})
    r._llm = llm
    plan = asyncio.run(r._create_plan("What makes a modern dashboard UI good?"))
    assert r.perspectives == ["designer", "user", "critic"]
    assert r.time_sensitive and r.needs_academic
    assert "Perspectives: designer" in plan

    asked = {}

    async def qllm(messages, **kw):
        asked["p"] = messages[0]["content"]
        return json.dumps(["q1", "q2"])
    r._llm = qllm
    asyncio.run(r._generate_queries("What makes a modern dashboard UI good?", "", 1))
    assert "designer; user; critic" in asked["p"] and "Generate 5 focused" in asked["p"]


def test_scholarly_sources_ship_off():
    from src.settings import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["research_academic_sources"] == []
    assert rr.enabled_academic_sources({"research_academic_sources": []}) == []
    assert rr.enabled_academic_sources({"research_academic_sources": ["arxiv", "evil"]}) == ["arxiv"]
    r = _researcher(academic_sources=["arxiv", "nope"])
    assert r.academic_sources == ["arxiv"]


ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.00001v1</id>
    <published>2026-01-02T00:00:00Z</published>
    <title>Attention   Is Still All You Need</title>
    <summary>We show that  attention works.</summary>
    <link title="pdf" href="http://arxiv.org/pdf/2401.00001v1" rel="related" type="application/pdf"/>
  </entry>
</feed>"""


def test_arxiv_results_point_at_the_paper_and_are_paced(monkeypatch):
    from src import paced_http
    calls = []

    class Resp:
        status_code = 200
        content = ATOM

    def get_sync(url, **kw):
        calls.append(url)
        return Resp()

    monkeypatch.setattr(paced_http, "get_sync", get_sync)
    out = rr.academic_search("attention", ["arxiv"], 3)
    assert calls == [rr._ARXIV_API]
    assert out == [{"title": "Attention Is Still All You Need",
                    "url": "https://arxiv.org/pdf/2401.00001v1",
                    "snippet": "We show that attention works.",
                    "published": "2026-01-02", "provider": "arxiv"}]
    from src.rate_limiter import _HOST_POLICIES
    assert _HOST_POLICIES["export.arxiv.org"].min_interval >= 3.0


def test_the_library_is_read_for_its_owner_only(monkeypatch):
    import src.feature_gate as fg
    monkeypatch.setattr(fg, "feature_enabled", lambda name: True)
    seen = []

    class Index:
        def search(self, q, k=5, owner=None):
            seen.append(owner)
            return [{"document": "Our churn fell 4 percent after the redesign.",
                     "metadata": {"filename": "/data/u/q3-review.md"}, "similarity": 0.8},
                    {"document": "noise", "metadata": {"filename": "x.md"}, "similarity": 0.1}]

    assert rr.library_search("churn", None, manager=Index()) == []
    assert seen == []                      # no owner, no search at all
    docs = rr.library_search("churn", "panick", manager=Index())
    assert seen == ["panick"]
    assert docs == [{"url": "library://q3-review.md", "title": "q3-review.md",
                     "content": "Our churn fell 4 percent after the redesign."}]


def test_a_document_of_theirs_is_cited_without_a_link():
    led = EvidenceLedger()
    e = led.add(claim="Churn fell 4 percent after the redesign", quote="Our churn fell 4 percent",
                url="library://q3-review.md", title="q3-review.md")
    w = led.add(claim="A study found a 3 percent gain overall", quote="3 percent",
                url="https://arxiv.org/abs/1", title="Paper", cred=0.95)
    refs = references_section(led, {"q3-review.md/": 1, "arxiv.org/abs/1": 2})
    assert "q3-review.md (your library)" in refs and "(library://" not in refs
    assert "your document: q3-review.md" in led.compact([e])
    assert "primary source" in led.compact([w])


def test_a_run_reads_the_library_then_the_web(monkeypatch):
    import src.feature_gate as fg
    monkeypatch.setattr(fg, "feature_enabled", lambda name: True)
    import src.rag_singleton as rs

    class Index:
        def search(self, q, k=5, owner=None):
            assert owner == "panick"
            return [{"document": "Our churn fell 4 percent after the redesign in Q3.",
                     "metadata": {"filename": "q3-review.md"}, "similarity": 0.9}]

    monkeypatch.setattr(rs, "get_rag_manager", lambda: Index())

    class R(DeepResearcher):
        async def _search(self, q):
            return []

        async def _llm(self, messages, **kw):
            p = messages[0]["content"]
            if "research strategist" in p:
                return json.dumps({"sub_questions": ["What happened to churn?"]})
            if "Extract relevant information" in p:
                assert "document" in messages[1]["content"].lower()
                return json.dumps({"summary": "churn", "claims": [
                    {"claim": "Churn fell 4 percent after the Q3 redesign",
                     "quote": "Our churn fell 4 percent after the redesign in Q3", "sq": 1}]})
            return "[]"

    r = R("http://x", "m", max_rounds=1, max_time=30, owner="panick", use_library=True,
          semantic_rerank=False, category="general")
    asyncio.run(r.research("Did the redesign help churn?"))
    assert [e["url"] for e in r.ledger.entries] == ["library://q3-review.md"]
    assert r.get_stats()["Library"] == 1
