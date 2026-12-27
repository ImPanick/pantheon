# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Deep Research report links to pages the run read, and to nothing else.

"Read" is fetched and taken in by the model: a page that was only picked, that
didn't load, or that held nothing is not one. A link of any shape a report's
renderers draw is held to that, in every text the run hands on: the written
report, the notes a run cut short is left with, the bare findings and the
claims. A page that was read keeps its link however its address is spelled.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from src.deep_research import DeepResearcher
from src.research_evidence import (
    EvidenceLedger, bind_citations, canonical_url, cited_ids, cites_inside, guard_links,
    locate_quote, references_section, sentences, tokens,
)

READ = "https://real.example/a"
UNREAD = "https://unread.example/study"


def _guarded(text, read=(READ,)):
    out, _cut = guard_links(text, read)
    return out


# ── the shapes a link comes in ─────────────────────────────────────────────

@pytest.mark.parametrize("text,left", [
    (f"See [the study]({UNREAD}).", "See the study."),
    (f'See [the study]({UNREAD} "Nature").', "See the study."),
    (f"See [the study](<{UNREAD}>).", "See the study."),
    (f"See [the study]({UNREAD}_(2020)).", "See the study."),
    (f"So [3]({UNREAD}).", "So."),
    (f"A ![chart]({UNREAD}.png) here.", "A here."),
    (f"See {UNREAD}.", "See."),
    (f"See ({UNREAD}).", "See."),
    (f"See <{UNREAD}>.", "See."),
    (f'See "{UNREAD}".', "See."),
    (f"See [{UNREAD}].", "See."),
    (f"See **{UNREAD}**.", "See."),
    ("See HTTPS://UNREAD.example/study.", "See."),
    ("See www.unread.example/study.", "See."),
    ("See [the study](//unread.example/study).", "See the study."),
    ("See [the study](unread.example/study).", "See the study."),
    (f"See [the study][1].\n\n[1]: {UNREAD}\n", "See the study."),
    (f"See [the study][s].\n\n[s]: <{UNREAD}> 'Nature'\n", "See the study."),
    (f"So [1].\n\n[1]: {UNREAD}\n", "So."),
    (f"So[^1].\n\n[^1]: Smith, 2020. {UNREAD}", "So[^1].\n\n[^1]: Smith, 2020."),
    (f'See <a href="{UNREAD}">the study</a>.', "See the study."),
    (f"See <a class=x href={UNREAD}>the study</a>.", "See the study."),
    (f"A <img src='{UNREAD}.png'> here.", "A here."),
    (f"| the study | {UNREAD} |", "| the study | |"),
    (f"- One\n- {UNREAD}\n- Two", "- One\n- Two"),
    (f"See `{UNREAD}`.", "See."),
    (f"参见{UNREAD}，其中说明。", "参见，其中说明。"),
    (f"参见{UNREAD}的研究。", "参见的研究。"),
    (f"[![chart]({UNREAD}.png)]({READ})", f"[real.example]({READ})"),
])
def test_a_link_to_a_page_that_was_not_read_goes_and_its_words_stay(text, left):
    assert _guarded(text).strip() == left


@pytest.mark.parametrize("text", [
    f"See [the page]({READ}).", f'See [the page]({READ} "Title").', f"See <{READ}>.", f"See {READ}.",
    f"See ({READ}).", f"See **{READ}**.", f"See [it][1].\n\n[1]: {READ}\n", f'<a href="{READ}">it</a>',
    f"参见{READ}的研究。", "See [above](#findings).", "Call `main()` or print().",
    "```\ncurl https://api.example/v1\n```", "Run `curl https://api.example/v1` first.",
])
def test_a_link_to_a_page_that_was_read_and_code_are_left_as_written(text):
    assert guard_links(text + f" {UNREAD}", (READ,))[0].startswith(text)
    assert guard_links(text, (READ,)) == (text, [])


@pytest.mark.parametrize("read,cited", [
    ("http://dx.doi.org/10.1000/ABC(99)1:2;3-4", "https://doi.org/10.1000/abc(99)1:2;3-4"),
    ("https://x.example/a.pdf", "http://x.example/a.pdf#page=3"),
    ("https://real.example/a", "http://www.real.example/a/?utm_source=x&fbclid=1#part"),
    ("https://en.wikipedia.org/wiki/Foo_(bar)", "https://en.m.wikipedia.org/wiki/Foo_%28bar%29"),
    ("https://real.example/caf%C3%A9", "https://real.example/café"),
    ("https://real.example/caf%c3%a9", "https://real.example/cafe\u0301"),
    ("https://münchen.example/x", "https://xn--mnchen-3ya.example/x"),
    ("https://real.example/p?a=1&b=2", "https://real.example/p?b=2&amp;a=1"),
    ("https://m.real.example/a", "https://real.example/a"),
    ("https://real.example:443/a", "https://real.example/a"),
])
def test_one_page_under_two_spellings_of_its_address_keeps_its_link(read, cited):
    text = f"See [the page]({cited})."
    assert guard_links(text, (read,)) == (text, [])


@pytest.mark.parametrize("other", [
    "https://real.example/b", "https://real.example/A", "https://real.example/a?id=2",
    "https://real.example.other.example/a", "https://real.example@other.example/a",
    "https://real.example:8443/a", "https://other.example/?u=https://real.example/a",
    "https://real.example:99999999/a",
])
def test_another_page_on_the_same_site_or_one_that_looks_like_it_does_not(other):
    assert other not in _guarded(f"See [the page]({other}) and {other} here.")


def test_an_address_no_page_can_have_is_a_key_not_an_error():
    assert canonical_url("https://real.example:99999999/a") != canonical_url("https://real.example/a")
    assert _guarded("See [the page](https://[real.example/a).") == "See the page."
    assert canonical_url("https://m.co/x") == "m.co/x"


@pytest.mark.parametrize("shape", ["[", "[a](", "<a ", "`", "(", "[x]((", "```\n", "[a](<", "[[a]", "\x00["])
def test_a_long_run_of_half_a_link_is_read_quickly(shape):
    began = time.monotonic()
    guard_links(shape * 6000 + f" {UNREAD}", (READ,))
    assert time.monotonic() - began < 2


# ── numbers and references ─────────────────────────────────────────────────

def _ledger(*claims):
    led = EvidenceLedger()
    for claim, url, title in claims:
        led.add(claim=claim, quote=claim, url=url, title=title)
    return led


def test_a_number_the_writer_put_there_itself_points_at_nothing_and_goes():
    led = _ledger(("The plant made 4.2 GWh.", READ, "Plant"))
    numbers = {}
    out = bind_citations("It grew [E1] [7]. It shrank [12, 13]. See x[0] and [E9].", led, numbers)
    assert out == f"It grew [1]({READ}). It shrank. See x[0] and."
    assert numbers == {canonical_url(READ): 1}


@pytest.mark.parametrize("text,left", [
    ("The value lies in [0, 1].", None), ("On a scale of [1, 10] it is 7.", None), ("With $x \\in [1, 2]$ it holds.", None),
    ("```python\nif a:\n    x = [1]\n    y = a [2, 3] ;\n```\nDone.", None), ("Use `f [1]  ;` here.", None),
    ("As shown [3].", "As shown."), ("Two studies [3, 7] agree.", "Two studies agree."), ("It costs $5 and [2] \\$6.", "It costs $5 and \\$6."),
])
def test_a_range_a_formula_and_code_are_not_citations(text, left):
    assert bind_citations(text, EvidenceLedger([]), {}) == (left or text)


@pytest.mark.parametrize("written,ids", [
    ("[E1, E2]", ["E1", "E2"]), ("[e1;e2]", ["E1", "E2"]), ("[E1-E3]", ["E1", "E2", "E3"]),
    ("[E1 and E3]", ["E1", "E3"]), ("【E2】", ["E2"]), ("[E1, 2]", ["E1", "E2"]), ("(E1) or E2", []),
])
def test_a_citation_is_read_however_a_model_writes_it(written, ids):
    assert cited_ids(f"A claim {written}.") == ids


def test_a_title_or_an_address_with_brackets_does_not_break_its_reference():
    page = "https://real.example/wiki/Foo_(bar"
    led = _ledger(("The plant made 4.2 GWh.", page, "Report](https://unread.example) [2020"))
    numbers = {}
    body = bind_citations("It grew [E1].", led, numbers)
    refs = references_section(led, numbers)
    out, cut = guard_links(f"{body}\n\n{refs}", [page])
    assert cut == ["https://unread.example"] and "Foo_%28bar)" in out
    import markdown
    drawn = markdown.markdown(out)
    assert 'href="https://unread.example' not in drawn
    assert drawn.count('href="https://real.example/wiki/Foo_%28bar"') == 2


def test_a_citation_after_the_full_stop_stays_with_the_sentence_it_is_for():
    assert cites_inside("It grew. [E1] Then it shrank [E2].") == "It grew [E1]. Then it shrank [E2]."
    assert cites_inside("It grew.[E1][E2]\n- More. [E3]") == "It grew [E1][E2].\n- More [E3]."
    assert cites_inside("增长了。[E1]后来下降。") == "增长了 [E1]。后来下降。"
    assert cites_inside("Smith et al. [E1] found it.") == "Smith et al. [E1] found it."


# ── what a script without Latin letters or spaces gets ─────────────────────

def test_a_page_in_any_script_is_quoted_split_and_searched_by_its_words():
    assert locate_quote("发电量创新高。", "简介。2025年发电量创新高。其他。")
    assert sentences("发电量创新高。后来下降！为什么？") == ["发电量创新高。", "后来下降！", "为什么？"]
    assert sentences("Прибыль выросла. Затем упала.") == ["Прибыль выросла.", "Затем упала."]
    assert set(tokens("发电量创新高")) & set(tokens("今年的发电量"))


# ── the run ────────────────────────────────────────────────────────────────

PAGES = {
    READ: {"success": True, "content": "Intro. The plant made 4.2 GWh in 2025, its best year. More."},
    "https://real.example/empty": {"success": True, "content": ""},
    "https://real.example/missing": {"success": False, "content": "", "error": "404"},
    "https://real.example/wall": {"success": True, "content": "Subscribe to read. All rights reserved."},
}


def _run(monkeypatch, llm, **kw):
    """A whole run over `PAGES`, with a scripted model and search."""
    import src.search as search
    r = DeepResearcher(llm_endpoint="http://127.0.0.1:9/v1", llm_model="m", max_rounds=1, min_rounds=1,
                       parallel="off", semantic_rerank=False, **kw)

    def fetch(url, timeout=10):
        page = PAGES[url]
        if isinstance(page, Exception):
            raise page
        return page
    monkeypatch.setattr(search, "fetch_webpage_content", fetch)

    async def found(_query):
        return [{"url": u, "title": "T"} for u in PAGES]

    async def said(messages, **_kw):
        return llm(messages)
    r.max_urls_per_round = 10
    r._start_time = time.time()
    r._search = found
    r._llm = said
    r._llm_light = said
    return r


def _claims(messages):
    page = str(messages[-1]["content"])
    if "4.2 GWh" not in page:
        return json.dumps({"summary": "The content is insufficient to say anything.", "claims": []})
    return json.dumps({
        "summary": f"It made 4.2 GWh, per [a study]({UNREAD}).", "evidence": f"see {UNREAD}",
        "claims": [{"claim": f"The plant made 4.2 GWh in 2025 ({UNREAD}).",
                    "quote": "The plant made 4.2 GWh in 2025, its best year.", "sq": 1}]})


BODY = ("word " * 420) + "".join(f"[p{i}]({u}) " for i, u in enumerate(PAGES)) + f"[s]({UNREAD}) end"


def _links(text):
    return {u for u in [*PAGES, UNREAD] if f"]({u})" in text or f" {u}" in text or f"({u})" in text}


def test_a_page_that_was_picked_and_never_read_is_not_linked(monkeypatch):
    r = _run(monkeypatch, _claims)
    r.urls_fetched = set()
    found = asyncio.run(r._search_and_extract(["q"], "what did the plant make"))
    assert [f["url"] for f in found] == [READ]
    assert r.urls_fetched == set(PAGES) and r.urls_read == {READ}
    assert _links(r._guard(BODY)) == {READ}
    assert r.get_stats()["URLs"] == 1, "a page that never loaded was not analysed"


def test_a_page_that_names_another_does_not_put_its_link_in_the_run(monkeypatch):
    r = _run(monkeypatch, _claims)
    found = asyncio.run(r._search_and_extract(["q"], "what did the plant make"))
    kept = json.dumps([found, r.ledger.entries])
    assert "unread.example" not in kept, "the page's own words sent the reader elsewhere"
    assert r.ledger.entries[0]["claim"] == "The plant made 4.2 GWh in 2025."


@pytest.mark.parametrize("breaks", [False, True])
def test_every_report_a_run_hands_on_is_held_to_what_it_read(monkeypatch, breaks):
    """The written report, and the notes it falls back on when the writer fails."""
    r = _run(monkeypatch, lambda _m: "")
    r.urls_read = {READ}
    r.urls_fetched = set(PAGES)

    async def said(messages, **_kw):
        if breaks:
            raise RuntimeError("the model stopped")
        return BODY
    r._llm = said
    assert _links(asyncio.run(r._final_report("q", BODY))) == {READ}


def test_the_notes_of_a_run_cut_short_are_held_to_what_it_read(monkeypatch):
    """A run that runs out of time is left with `evolving_report`, which a
    model wrote when no claim could be kept."""
    r = _run(monkeypatch, lambda _m: "")
    seen = {}

    async def one_round(question, report, n):
        r._read_page(READ)
        return 1, [{"url": READ, "title": "T", "summary": "x"}]

    async def notes(*_a):
        return BODY

    async def cut(*_a):
        seen["report"] = r.evolving_report
        raise asyncio.TimeoutError
    r._run_round, r._synthesize, r._final_report = one_round, notes, cut

    async def none(*_a):
        return ""
    r._create_plan, r._classify_category = none, none
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(r.research("q"))
    assert _links(seen["report"]) == {READ}


def test_a_run_carried_on_knows_what_the_stopped_one_had_only_picked(monkeypatch):
    first = _run(monkeypatch, lambda _m: "")
    first.urls_fetched, first.urls_read = set(PAGES), {READ}
    state = json.loads(json.dumps(first.state()))

    async def no_round(*_a):
        return 0, []
    again = _run(monkeypatch, lambda _m: "", resume_state=state)
    again._run_round = no_round
    asyncio.run(again.research("q", prior_urls=set(state["urls_fetched"])))
    assert again.urls_fetched == set(PAGES), "none is picked twice"
    assert _links(again._guard(BODY)) == {READ}

    # A follow-up on a finished run is handed the pages its findings came from.
    after = _run(monkeypatch, lambda _m: "")
    after._run_round = no_round

    async def none(*_a):
        return ""
    after._create_plan, after._classify_category = none, none
    asyncio.run(after.research("q", prior_report=BODY, prior_urls={READ}))
    assert _links(after._guard(BODY)) == {READ}


# ── what the checking model is asked, and what is said of it ───────────────

def _verify(text, verdicts):
    from src import research_writer
    led = _ledger(("The plant made 4.2 GWh.", READ, "Plant"), ("It cost 3 million.", READ, "Plant"))

    async def llm(messages, **_kw):
        return verdicts if isinstance(verdicts, str) else json.dumps(verdicts)
    return asyncio.run(research_writer.verify_section(llm, text, led))


def test_an_unsupported_sentence_goes_wherever_and_however_it_is_wrapped():
    text = "The plant made\n9 GWh [E1]. It cost 3 million [E2].\n\nThe plant made 9 GWh [E1]."
    out, checked, held = _verify(text, [{"s": 1, "verdict": "unsupported"}, {"s": 2, "verdict": "supported"}])
    assert "9 GWh" not in out.replace("\n", " ") and "It cost 3 million [E2]." in out
    assert (checked, held) == (2, 1)


def test_a_report_says_how_much_of_it_was_checked():
    r = DeepResearcher(llm_endpoint="http://127.0.0.1:9/v1", llm_model="m")
    r.verification = {"cited": 8, "checked": 0, "held": 0}
    assert r.get_stats()["Supported"] == "not checked"
    r.verification = {"cited": 8, "checked": 4, "held": 4}
    assert r.get_stats()["Supported"] == "100% of the 4 checked, of 8"
    r.verification = {"cited": 4, "checked": 4, "held": 3}
    assert r.get_stats()["Supported"] == "75%"


# ── the whole run, and every form its report is drawn in ───────────────────

NASTY = (f"It made 4.2 GWh.[E1] See [a study]({UNREAD} \"Nature\"), <{UNREAD}>, ({UNREAD}), "
         f'<a href="{UNREAD}">one</a>, www.unread.example/x and [ref][9].\n\n[9]: {UNREAD}\n\n'
         f"| Site | Link |\n|---|---|\n| x | {UNREAD} |\n\nMore at {READ}. It fell [E44] [17].")


def _whole_run(monkeypatch):
    """A run to its written report: three claims from the page it read, and a
    writer that puts an unread address everywhere it can."""
    def llm(messages):
        prompt = str(messages[0]["content"])
        if len(messages) > 1:
            if "4.2 GWh" not in str(messages[-1]["content"]):
                return _claims(messages)
            quote = "The plant made 4.2 GWh in 2025, its best year."
            return json.dumps({"summary": "s", "claims": [
                {"claim": f"Claim number {n} about the plant.", "quote": quote, "sq": 1} for n in range(4)]})
        if '"sections"' in prompt:
            return json.dumps({"sections": [{"heading": f"Output {UNREAD}", "focus": "f",
                                             "evidence": ["E1", "E2", "E3"]}], "disagreements": []})
        if '"summary"' in prompt:
            return json.dumps({"title": f"The plant {UNREAD}", "summary": NASTY, "conclusion": NASTY})
        return NASTY
    r = _run(monkeypatch, llm, verify_report=False)

    async def none(*_a):
        return ""

    async def asked(*_a, **_k):
        return ["q"]
    r._create_plan, r._classify_category, r._generate_queries = none, none, asked
    return r, asyncio.run(r.research("What did the plant make?"))


def test_no_form_of_the_report_sends_a_reader_to_an_unread_page(monkeypatch):
    from src.research_handler import ResearchHandler
    from src.visual_report import generate_visual_report
    r, report = _whole_run(monkeypatch)
    assert "## References" in report and len(r.ledger) == 4, report
    sources = ResearchHandler._extract_sources(r.findings)
    findings = ResearchHandler._extract_raw_findings(r.findings)
    drawn = generate_visual_report(question="q", report_markdown=report, sources=sources, stats=r.get_stats(),
                                   evidence=ResearchHandler.evidence_of(r), sub_questions=[])
    for form in (report, ResearchHandler()._format_research_report("q", report, r.get_stats(), 1.0),
                 json.dumps([sources, findings]), drawn):
        assert "unread.example" not in form
    assert [s["url"] for s in sources] == [READ]
    assert "[17]" not in report and "E44" not in report
    # Every number in the text is one in the list, and the list's page was read.
    import re
    numbers = set(re.findall(r"\[(\d+)\]\(", report))
    assert numbers == {"1"} and f"1. [T]({READ})" in report
    assert drawn.count(f'href="{READ}"') >= 3


def test_a_drawn_report_opens_the_address_and_not_the_full_stop_after_it():
    from src.visual_report import _md_to_html
    assert f'href="{READ}">{READ}</a>.' in _md_to_html(f"See {READ}.")
    assert f'href="{READ}"' in _md_to_html(f"See [it][1].\n\n[1]: {READ}\n")
    assert _md_to_html(f'<a href="{READ}">it</a>').count(READ) == 1
    assert "](" not in _md_to_html(f"```\ncurl {READ}\n```")
