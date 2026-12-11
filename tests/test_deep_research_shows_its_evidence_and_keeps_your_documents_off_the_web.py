# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2534`. Two drifts the owner's audit of the Deep Research work found
(*"Audit current progression - ensure pathways are not drifted"*).

A run that read the person's own documents (`DR-2`) showed those claims to the
model that plans web searches, so a sentence from a private file could leave
the machine as a search term (`Law 16`). And the visual report, one of the
plan's named outputs, still showed only the old counts: none of the evidence
it was written from, how much of it held, whose documents or how many
researchers it used (`DR-1`, `DR-3`).
"""

import asyncio
import json

from src.deep_research import DeepResearcher
from src.research_evidence import EvidenceLedger
from src.visual_report import generate_visual_report

SECRET = "Our Q3 acquisition target is Halvorsen Robotics"


def _planner_prompt(ledger):
    seen = []

    class R(DeepResearcher):
        async def _llm(self, messages, **kw):
            seen.append(messages[0]["content"])
            return json.dumps(["a query"])

    r = R("http://x", "m", max_rounds=3, max_time=60)
    r.ledger = ledger
    r.sub_questions = ["Who leads warehouse robotics?", "What do they cost?"]
    asyncio.run(r._generate_queries("warehouse robotics vendors", "", 2))
    return seen[-1]


def test_your_own_documents_never_reach_the_web_query_planner():
    ledger = EvidenceLedger()
    ledger.add(claim=SECRET, quote=SECRET + ".", url="library://board-notes.md",
               title="board-notes.md", sq=0)
    ledger.add(claim="Locus Robotics shipped 350 sites by 2025",
               quote="Locus Robotics shipped 350 sites by 2025.",
               url="https://locus.example/news", title="Locus", sq=0)
    prompt = _planner_prompt(ledger)
    assert "Halvorsen" not in prompt
    assert "Locus Robotics shipped 350 sites" in prompt


def test_your_documents_still_count_toward_coverage():
    ledger = EvidenceLedger()
    ledger.add(claim=SECRET, quote=SECRET + ".", url="library://board-notes.md", sq=0)
    assert ledger.coverage(2)[0]["claims"] == 1


def _report(**kw):
    return generate_visual_report(
        question="warehouse robotics vendors",
        report_markdown="# Vendors\n\nLocus leads [1](https://locus.example/news).\n",
        sources=[{"url": "https://locus.example/news", "title": "Locus"}],
        **kw)


def test_the_visual_report_shows_the_evidence_it_was_written_from():
    evidence = [
        {"id": "E1", "claim": "Locus Robotics shipped 350 sites by 2025",
         "quote": "Locus Robotics shipped 350 sites by 2025.", "url": "https://locus.example/news",
         "title": "Locus", "sq": 0},
        {"id": "E2", "claim": "The board <b>favours</b> buying", "quote": "We favour buying.",
         "url": "library://board-notes.md", "title": "board-notes.md", "sq": 1},
        {"id": "E3", "claim": "A stray note", "quote": "", "url": "javascript:alert(1)", "title": "x"},
    ]
    page = _report(evidence=evidence, sub_questions=["Who leads?", "Buy or build?"],
                   stats={"Evidence": 3, "Supported": "92%", "Library": 1, "Researchers": 3})
    assert "Evidence (3 claims)" in page
    assert "<blockquote>Locus Robotics shipped 350 sites by 2025.</blockquote>" in page
    assert 'href="https://locus.example/news"' in page
    assert "your document: board-notes.md" in page and 'href="library://' not in page
    assert "&lt;b&gt;favours&lt;/b&gt;" in page and "<b>favours</b>" not in page
    assert 'href="javascript:' not in page
    assert page.index("Who leads?") < page.index("Buy or build?") < page.index("Other findings")
    for label in ("Claims", "Cited sentences held", "Your documents", "Researchers"):
        assert label in page
    assert "92%" in page


def test_an_old_report_with_no_evidence_draws_as_before():
    page = _report()
    assert "evidence-panel" not in page and "Sources (1)" in page


def test_the_report_route_hands_the_saved_ledger_to_the_visual_report(tmp_path, monkeypatch):
    import src.research_handler as rh
    saved = {"query": "q", "result": "# R\n", "sources": [], "stats": {"Evidence": 1},
             "evidence": [{"id": "E1", "claim": "A saved claim here", "quote": "A saved claim here.",
                           "url": "https://a.example/", "title": "A", "sq": 0}],
             "sub_questions": ["Only one?"]}
    path = tmp_path / "abc.json"
    path.write_text(json.dumps(saved))
    monkeypatch.setattr(rh, "_research_json_path", lambda sid: path)
    page = rh.ResearchHandler().get_report_html("abc")
    assert "A saved claim here" in page and "Only one?" in page
