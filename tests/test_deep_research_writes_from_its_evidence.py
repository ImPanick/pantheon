# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2530`. Deep Research writes its report from an evidence ledger.

Each test was a failing repro on dev at 4470762e:

- Auto and chat runs (max_rounds=20) were given min_rounds=18, so the stop
  decision was never asked and every run ended on the clock.
- Synthesis saw only the last ten findings; a page read in the same round
  past the tenth was never in the report.
- The final writer could cite a URL nobody read, and it shipped.
- Extraction kept the first 15,000 characters of a page, so an answer deeper
  in a paper never reached the model.

And what the ledger adds: a claim whose quote is not on the page is not kept,
the same page under another address is read once, and the report cites only
ledger claims, as numbered links with a References list.
"""
import asyncio
import json
import re
import sys
import types

from src.deep_research import DeepResearcher
from src.research_evidence import (
    EvidenceLedger, bind_citations, canonical_url, guard_links, locate_quote,
    select_passages,
)

def _bare():
    r = DeepResearcher.__new__(DeepResearcher)
    r._progress = None
    return r


def test_auto_rounds_lets_the_stop_decision_end_the_run():
    """Panel 'Auto' and chat pass max_rounds=20; call_research_service sets
    min_rounds=max(2, max_rounds-2)=18, so _should_stop is never asked before
    round 18 and the run ends on the wall clock instead (5 min default)."""
    import src.research_handler as rh
    seen = {}

    class Spy(DeepResearcher):
        def __init__(self, **kw):
            seen.update(kw)
            raise RuntimeError("stop here")

    orig = rh.__dict__.get("DeepResearcher")
    import src.deep_research as dr
    dr_orig = dr.DeepResearcher
    dr.DeepResearcher = Spy
    try:
        h = rh.ResearchHandler()
        async def no_fallback(*a, **k):
            return ""
        h._fallback_research = no_fallback
        async def ok(*a, **k):
            return None
        h._probe_endpoint = ok
        asyncio.run(h.call_research_service("q", "http://x", "m", max_rounds=20))
    finally:
        dr.DeepResearcher = dr_orig
    assert seen, "DeepResearcher was not constructed"
    assert seen["min_rounds"] <= 3, f"min_rounds={seen['min_rounds']} with max_rounds=20"


def test_synthesis_sees_every_new_finding_of_the_round():
    """Round 1 asks 4 queries x 3 URLs = up to 12 findings, but synthesis
    takes only the last synthesis_window=10, so 2 pages read this round are
    never integrated into the report."""
    r = _bare()
    r.synthesis_window = 10
    r.max_report_tokens = 1024
    prompts = []

    async def _llm(messages, **kw):
        prompts.append(messages[-1]["content"])
        return "report"
    r._llm = _llm
    findings = [{"url": f"https://s{i}.example/", "title": f"S{i}", "summary": f"fact {i}"}
                for i in range(12)]
    asyncio.run(r._synthesize("q", findings, ""))
    missing = [f["url"] for f in findings if f["url"] not in prompts[0]]
    assert not missing, f"never shown to synthesis: {missing}"


def test_final_report_cites_only_pages_that_were_read():
    """The writer may cite any URL; nothing checks it against the pages
    fetched, so an invented source ships in the final report."""
    r = _bare()
    r.category = None
    r.max_report_tokens = 1024
    r.urls_fetched = {"https://real.example/a"}
    invented = "https://invented.example/study"

    async def _llm(messages, **kw):
        return ("word " * 500) + f"[study]({invented}) [real](https://real.example/a)"
    r._llm = _llm
    out = asyncio.run(r._final_report("q", "evidence from https://real.example/a"))
    assert invented not in out, "a source never fetched is cited in the final report"


def test_extraction_reads_past_the_first_15k_characters():
    """_fetch_and_extract keeps only the first max_content_chars (15,000) of a
    page or PDF; an answer on page 9 of a paper never reaches the extractor."""
    import sys, types
    r = _bare()
    r.max_content_chars = 15000
    r.urls_fetched = set()
    r.extraction_timeout = 30
    answer = "THE ANSWER IS 42"
    page = {"success": True, "content": ("filler. " * 4000) + answer, "title": "t"}
    seen = []

    async def _llm(messages, **kw):
        seen.append(messages[-1]["content"])
        return '{"rational":"r","evidence":"e","summary":"s"}'
    r._llm = _llm
    fake = types.ModuleType("src.search")
    fake.fetch_webpage_content = lambda url, t: page
    orig = sys.modules.get("src.search")
    sys.modules["src.search"] = fake
    try:
        asyncio.run(r._fetch_and_extract("https://p.example/paper.pdf", "what is the answer", "t"))
    finally:
        if orig is not None:
            sys.modules["src.search"] = orig
        else:
            del sys.modules["src.search"]
    assert any(answer in s for s in seen), "the part of the page that answers was cut off"


def test_one_page_under_two_addresses_is_one_page():
    assert canonical_url("https://www.a.example/x/?utm_source=n&b=2&a=1#top") == \
        canonical_url("http://a.example/x?a=1&b=2")


def test_a_claim_is_kept_only_with_a_quote_the_page_holds():
    page = "Intro. The plant made 4.2 GWh in 2025, its best year. Other text."
    assert locate_quote("The plant made 4.2 GWh in 2025, its best year.", page)
    assert not locate_quote("Zebras fly over Mars every day of the year.", page)


def test_passages_past_the_budget_are_chosen_by_the_question():
    content = ("Opening line of the paper. " + "Unrelated filler words here. " * 2000
               + "The measured boiling point was 97.3 C at altitude.")
    picked = select_passages(content, "measured boiling point at altitude", 4000)
    assert len(picked) <= 4200
    assert picked.startswith("Opening line")
    assert "97.3 C" in picked


def test_citations_bind_to_ledger_pages_and_nothing_else_links():
    ledger = EvidenceLedger()
    a = ledger.add(claim="Output rose 12% in 2025", quote="Output rose 12 percent.",
                   url="https://a.example/r", title="A")
    numbering = {}
    text = bind_citations(f"It rose [{a['id']}]. A guess [E99].", ledger, numbering)
    assert "[1](https://a.example/r)" in text and "E99" not in text
    out, cut = guard_links("See [x](https://never.example/y) and https://never.example/z.",
                           ["https://a.example/r"])
    assert "never.example" not in out and len(cut) == 2


def test_a_run_writes_its_report_from_the_ledger():
    pages = {f"https://s{i}.example/p?utm_source=x":
             f"Intro. Panel efficiency reached {20 + i} percent in 2025 at lab {i}. "
             f"Costs fell by {i + 1} percent last year. " * 2 for i in range(4)}
    fake = types.ModuleType("src.search")
    fake.fetch_webpage_content = lambda url, t: {"success": True, "content": pages[url],
                                                 "title": url.split("/")[2]}

    class R(DeepResearcher):
        async def _search(self, q):
            return [{"url": u, "title": u.split("/")[2]} for u in pages]

        async def _llm(self, messages, temperature=0.3, max_tokens=4096, timeout=60, thinking=None):
            p = messages[0]["content"]
            if "research strategist" in p:
                return json.dumps({"sub_questions": ["How efficient?", "What cost?"]})
            if "Classify" in p:
                return "general"
            if "planning web searches" in p:
                return json.dumps(["solar efficiency", "solar cost"])
            if "Extract relevant information" in p:
                page = messages[1]["content"]
                m = re.search(r"efficiency reached \d+ percent in 2025 at lab \d+", page)
                c = re.search(r"Costs fell by \d+ percent last year", page)
                return json.dumps({"rational": "r", "evidence": "e", "summary": "facts", "claims": [
                    {"claim": "Efficiency " + m.group(0), "quote": m.group(0), "sq": 1},
                    {"claim": c.group(0), "quote": c.group(0), "sq": 2},
                    {"claim": "Invented claim never on the page", "quote": "Zebras fly.", "sq": 1}]})
            if "planning a research report" in p:
                return "not json"          # the harness builds the outline itself
            if "writing one section" in p:
                ids = re.findall(r"\[(E\d+)\]", p)
                return " ".join(f"A fact [{i}]." for i in dict.fromkeys(ids)) + \
                    " Unread [x](https://evil.example/a)."
            if "Check each sentence" in p:
                return "[]"
            if "sections of a research report" in p:
                return json.dumps({"title": "Solar", "summary": "Better [E1].", "conclusion": "Cheaper [E2]."})
            return "NO"

    orig = sys.modules.get("src.search")
    sys.modules["src.search"] = fake
    try:
        r = R("http://x", "m", max_rounds=3, max_time=60)
        out = asyncio.run(r.research("How good are solar panels?"))
    finally:
        if orig is not None:
            sys.modules["src.search"] = orig
        else:
            del sys.modules["src.search"]
    assert len(r.ledger) == 8                     # 4 pages x 2 claims; the invented one is not kept
    assert "Zebras" not in json.dumps(r.ledger.entries)
    assert "## References" in out and "evil.example" not in out
    cited = set(re.findall(r"\]\((https://[^)]+)\)", out))
    assert cited and cited <= set(pages)
    assert r.get_stats()["Evidence"] == 8
