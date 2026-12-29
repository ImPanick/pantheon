# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3081`. A search keeps to its subject, scored on a fixed set.

The owner: *"a lot of the time i tell it to look up "server" stuff - I can see
it sifting through ... restaurant shit"*. A word has several meanings, and an
engine that is throttled or reads only the first word of a query answers with
the most common one. Nothing between the engine and the model looked.

`tests/fixtures/search_subjects.txt` holds 35 searches from many fields, half of
them a word or two with more than one meaning, each with pages on its subject
and pages that share its words and are about something else. Every page is in
one index, and two engines answer from it:

- ``by_words``: the pages that hold the most of the query's words;
- ``by_first_word``: the pages that hold its first word (what SearXNG's Bing
  gave for most of 2026, searxng PR 6671).

Some pages say too little in their title and summary to be judged on them, the
good and the bad alike: the owner's first live search left out a write-up of
the very machine it asked for, titled "homelab: The bare metal in my basement".
Those carry their own text, which is what a fetch returns here.

The score is the share of the pages handed to the model (five a search) that
are on the subject, with how many good pages that came back were left out and
how many bad ones were kept. ``before`` is the path as it was at 78fc8c87b: five rows,
ranked, all of them kept. ``after`` is the real `comprehensive_web_search`.

Run it as a script to print both: ``python tests/test_search_results_stay_on_the_subject.py``.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from services.search import core, relevance
from services.search.ranking import rank_search_results

SHOWN = 5
SET = Path(__file__).with_name("fixtures") / "search_subjects.txt"


#: What a page says when it is opened; "" for one that cannot be read.
BODIES = {}


def load():
    cases, pages = [], []
    for line in SET.read_text(encoding="utf-8").splitlines():
        mark, text = line[:1], line[2:].strip()
        if mark == "?":
            cases.append({"query": text, "said": "", "on": set()})
        elif mark == ">":
            cases[-1]["said"] = text
        elif mark == "=":
            cases[-1]["on"].add(text)
        elif mark in "+-" and mark:
            title, snippet, body = [*text.split(" | ", 2), "", ""][:3]
            url = f"https://site{len(pages)}.example/p"
            pages.append({"title": title, "url": url, "snippet": snippet})
            BODIES[url] = body
            if mark == "+":
                cases[-1]["on"].add(url)
    by_title = {p["title"]: p["url"] for p in pages}
    for c in cases:
        c["on"] = {by_title.get(u, u) for u in c["on"]}
    return cases, pages


CASES, PAGES = load()


def _words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def _hits(page, word):
    text = _words(f"{page['title']} {page['snippet']} {BODIES.get(page.get('url'), '')}")
    return sum(1 for w in text if w == word or w == word + "s" or w + "s" == word)


def by_words(query, count):
    ws = set(_words(query))
    scored = [(sum(1 for w in ws if _hits(p, w)), -i, p) for i, p in enumerate(reversed(PAGES))]
    return [dict(p) for n, _i, p in sorted(scored, key=lambda s: s[:2], reverse=True) if n][:count]


def by_first_word(query, count):
    first = _words(query)[0]
    scored = [(1 if _hits({"title": p["title"], "snippet": ""}, first) else 0, i, p)
              for i, p in enumerate(PAGES) if _hits(p, first)]
    # The page that says it in its title first, then the newest.
    return [dict(p) for _t, _i, p in sorted(scored, key=lambda s: s[:2], reverse=True)][:count]


ENGINES = {"by_words": by_words, "by_first_word": by_first_word}


def before(case, engine):
    rows = engine(case["query"], SHOWN)
    return [r["url"] for r in rank_search_results(case["query"], rows)][:SHOWN]


def after(case, engine, monkeypatch, cache):
    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", cache)
    monkeypatch.setattr(core, "_get_search_settings", lambda: {"search_provider": "searxng"})
    monkeypatch.setattr(core, "_get_result_count", lambda: SHOWN)
    monkeypatch.setattr(core, "_record_query", lambda *a, **k: None)
    came = {}

    def ask(_provider, q, c, _t=None):
        rows = engine(q, c)
        came.update((r["url"], r) for r in rows)
        return rows
    monkeypatch.setattr(core, "_call_provider", ask)
    monkeypatch.setattr(core, "fetch_webpage_content", lambda url, *a, **k: {
        "success": bool(BODIES[url]), "url": url, "title": "", "content": BODIES[url],
        "error": "" if BODIES[url] else "not in this test"})
    core.search_cache_index.clear()
    _text, sources = core.comprehensive_web_search(case["query"], context=case["said"], return_sources=True)
    core.search_cache_index.clear()
    urls = [s["url"] for s in sources]
    # Good pages the engine gave that were left out with room to spare: a sixth
    # good page behind five is the limit, not the filter.
    spare = max(0, SHOWN - len(urls))
    missed = [u for u in came if u in case["on"] and u not in urls]
    LOST[engine.__name__, case["query"]] = (missed[:spare], sum(1 for u in came if u in case["on"]))
    return urls


#: ``{(engine, query): (good pages left out, good pages that came back)}``.
LOST = {}


def score(shown_by_case):
    on = sum(len(set(urls) & c["on"]) for c, urls in shown_by_case)
    shown = sum(len(urls) for _c, urls in shown_by_case)
    answered = sum(1 for c, urls in shown_by_case if set(urls) & c["on"])
    return {"on": on, "shown": shown, "share": on / shown if shown else 0.0, "answered": answered}


def run(monkeypatch, tmp):
    out = {}
    for name, engine in ENGINES.items():
        rows_before, rows_after = [], []
        for i, c in enumerate(CASES):
            cache = tmp / f"{name}{i}"
            cache.mkdir()
            rows_before.append((c, before(c, engine)))
            rows_after.append((c, after(c, engine, monkeypatch, cache)))
        out[name] = {"before": score(rows_before), "after": score(rows_after), "rows": rows_after,
                     "rows_before": rows_before}
        lost = [LOST[name, c["query"]] for c in CASES]
        out[name]["lost"] = sum(len(m) for m, _n in lost)
        out[name]["came"] = sum(n for _m, n in lost)
        out[name]["off"] = out[name]["after"]["shown"] - out[name]["after"]["on"]
    return out


@pytest.fixture
def scored(monkeypatch, tmp_path):
    return run(monkeypatch, tmp_path)


def test_the_pages_a_model_is_given_are_on_the_subject(scored):
    # With the 32 searches that had no page of the second kind these were 0.91
    # and 0.94; three harder searches and their pages came with it.
    for name, floor, most_off in (("by_words", 0.88, 14), ("by_first_word", 0.93, 7)):
        s = scored[name]
        assert s["after"]["share"] >= floor, (name, s["before"], s["after"])
        assert s["after"]["share"] > s["before"]["share"], (name, s["before"], s["after"])
        assert s["off"] <= most_off, (name, s["off"])


def test_staying_on_the_subject_does_not_lose_the_answer(scored):
    """Dropping everything would score 100%. Every search still ends with a
    page about it, and no fewer good pages than before."""
    for name in ENGINES:
        s = scored[name]
        assert s["after"]["answered"] >= len(CASES) - 1, (name, [
            c["query"] for c, urls in s["rows"] if not set(urls) & c["on"]])
        assert s["after"]["on"] >= s["before"]["on"], (name, s["before"], s["after"])


def test_a_page_is_opened_before_it_is_dropped_for_saying_too_little(scored):
    """Judged on title and summary alone, 5 and 8 good pages were left out
    with room to spare."""
    for name, most_lost in (("by_words", 1), ("by_first_word", 5)):
        assert scored[name]["lost"] <= most_lost, (name, {
            q: m for (e, q), (m, _n) in LOST.items() if e == name and m})


# The owner's first live search, and the same shape in another field: a page
# about the very thing asked for, whose title and summary never name it.
QUIET = [
    ("G292-Z20 max GPU power per slot", "G292-Z20",
     {"title": "GitHub - someone/homelab: The bare metal in my basement.", "url": "https://code.example/homelab",
      "snippet": "The bare metal in my basement. Contribute to someone/homelab by creating an account."},
     "Contents, first the platform and then the noise. " * 80
     + "I purchased a used Gigabyte G292-Z20 server at auction. " + "The fans are loud and the bill is high. " * 20),
    ("WH-1000XM6 battery replacement", "WH-1000XM6",
     {"title": "What I fixed this month", "url": "https://blog.example/june",
      "snippet": "A kettle, a lamp and a pair of headphones, with what each one cost to mend."},
     "The kettle first. It needed a new switch and an hour. " * 70
     + "The headphones are the WH-1000XM6, and the cell came out with a spudger. " + "The lamp was easy. " * 30),
]


def _search(monkeypatch, tmp_path, query, rows, pages, count=5, **kw):
    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(core, "_get_search_settings", lambda: {"search_provider": "searxng"})
    monkeypatch.setattr(core, "_get_result_count", lambda: count)
    monkeypatch.setattr(core, "_record_query", lambda *a, **k: None)
    monkeypatch.setattr(core, "_call_provider", lambda *a, **k: [dict(r) for r in rows])
    opened = []

    def fetch(url, *a, **k):
        opened.append(url)
        text = pages.get(url, "")
        return {"success": bool(text), "url": url, "title": "", "content": text, "error": "" if text else "HTTP 403"}
    monkeypatch.setattr(core, "fetch_webpage_content", fetch)
    core.search_cache_index.clear()
    text, sources = core.comprehensive_web_search(query, return_sources=True, **kw)
    core.search_cache_index.clear()
    return text, [s["url"] for s in sources], opened


def _named(name):
    return [{"title": f"{name} from shop {i}", "url": f"https://shop{i}.example/x",
             "snippet": f"Everything about the {name}, with its price and its manual."} for i in range(3)]


OTHER = {"title": "How to be a restaurant server", "url": "https://food.example/server",
         "snippet": "Skills, pay and tips for the people who serve food and drinks."}


@pytest.mark.parametrize("query,name,row,page", QUIET)
def test_a_page_that_names_the_thing_only_inside_is_kept(monkeypatch, tmp_path, query, name, row, page):
    text, urls, _ = _search(monkeypatch, tmp_path, query, [*_named(name), OTHER, row],
                            {row["url"]: page, OTHER["url"]: "Bring the menu, then the water. " * 40})
    assert row["url"] in urls and OTHER["url"] not in urls, text[:900]
    assert "Left out 1 result about something else: How to be a restaurant server" in text


@pytest.mark.parametrize("query,name,row,page", QUIET)
def test_one_that_cannot_be_opened_is_not_called_something_else(monkeypatch, tmp_path, query, name, row, page):
    text, urls, _ = _search(monkeypatch, tmp_path, query, [*_named(name), row], {})
    assert row["url"] not in urls and "about something else" not in text
    assert "do not say whether it is about this" in text and row["url"] in text


def test_a_page_titled_with_another_model_is_not_opened(monkeypatch, tmp_path):
    other = {"title": "PowerEdge R740 power guide", "url": "https://other.example/r740",
             "snippet": "Slot power and riser layout for the two socket rack machine."}
    _text, urls, opened = _search(monkeypatch, tmp_path, "G292-Z20 max GPU power per slot",
                                  [*_named("G292-Z20"), other], {})
    assert other["url"] not in urls and other["url"] not in opened


def test_checking_does_not_open_more_than_a_few_pages(monkeypatch, tmp_path):
    query, name, row, _page = QUIET[0]
    quiet = [{**row, "url": f"https://quiet{i}.example/"} for i in range(7)]
    _text, _urls, opened = _search(monkeypatch, tmp_path, query, [*_named(name), *quiet], {}, max_pages=3)
    assert len(opened) == 3 + core._CHECKED_PAGES
    _text, _urls, opened = _search(monkeypatch, tmp_path, query, [*_named(name), *quiet], {}, count=3, max_pages=3)
    assert len(opened) == 3, "there was no room for another result, so none was opened to look"


def test_nothing_found_says_so_after_the_pages_were_read(monkeypatch, tmp_path):
    text, urls, opened = _search(monkeypatch, tmp_path, "G292-Z20 max GPU power per slot", [OTHER],
                                 {OTHER["url"]: "Bring the menu, then the water. " * 40})
    assert opened == [OTHER["url"]] and urls == []
    assert "No search result was about this" in text


if __name__ == "__main__":
    import tempfile
    with pytest.MonkeyPatch.context() as mp, tempfile.TemporaryDirectory() as tmp:
        for name, s in run(mp, Path(tmp)).items():
            print(f"{name}: " + "; ".join(
                f"{when} {s[when]['on']} of {s[when]['shown']} pages on the subject ({s[when]['share']:.0%}), "
                f"{s[when]['answered']} of {len(CASES)} searches with one" for when in ("before", "after")))
            print(f"    good pages left out: {s['lost']} of the {s['came']} that came back; bad pages kept: {s['off']}")
            if "-v" in sys.argv:
                titles = {p["url"]: p["title"] for p in PAGES}
                for c in CASES:
                    if LOST[name, c["query"]][0]:
                        print("    left out:", c["query"], "|", [titles[u] for u in LOST[name, c["query"]][0]])
                for c, urls in s["rows"]:
                    bad = [titles[u] for u in urls if u not in c["on"]]
                    if bad or not set(urls) & c["on"] or len(set(urls) & c["on"]) < 2:
                        print("   ", c["query"], "|", len(set(urls) & c["on"]), "on; off:", bad)
