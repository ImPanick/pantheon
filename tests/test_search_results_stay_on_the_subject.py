# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3081`. A search keeps to its subject, scored on a fixed set.

The owner: *"a lot of the time i tell it to look up "server" stuff - I can see
it sifting through ... restaurant shit"*. A word has several meanings, and an
engine that is throttled or reads only the first word of a query answers with
the most common one. Nothing between the engine and the model looked.

`tests/fixtures/search_subjects.txt` holds 32 searches from many fields, half of
them a word or two with more than one meaning, each with pages on its subject
and pages that share its words and are about something else. Every page is in
one index, and two engines answer from it:

- ``by_words``: the pages that hold the most of the query's words;
- ``by_first_word``: the pages that hold its first word (what SearXNG's Bing
  gave for most of 2026, searxng PR 6671).

The score is the share of the pages handed to the model (five a search) that
are on the subject. ``before`` is the path as it was at 78fc8c87b: five rows,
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
            title, _, snippet = text.partition(" | ")
            url = f"https://site{len(pages)}.example/p"
            pages.append({"title": title, "url": url, "snippet": snippet})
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
    text = _words(f"{page['title']} {page['snippet']}")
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
    monkeypatch.setattr(core, "_call_provider", lambda p, q, c, t=None: engine(q, c))
    monkeypatch.setattr(core, "fetch_webpage_content", lambda url, *a, **k: {
        "success": False, "url": url, "title": "", "content": "", "error": "not in this test"})
    core.search_cache_index.clear()
    _text, sources = core.comprehensive_web_search(case["query"], context=case["said"], return_sources=True)
    core.search_cache_index.clear()
    return [s["url"] for s in sources]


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
    return out


@pytest.fixture
def scored(monkeypatch, tmp_path):
    return run(monkeypatch, tmp_path)


def test_the_pages_a_model_is_given_are_on_the_subject(scored):
    for name, floor in (("by_words", 0.9), ("by_first_word", 0.9)):
        s = scored[name]
        assert s["after"]["share"] >= floor, (name, s["before"], s["after"])
        assert s["after"]["share"] > s["before"]["share"], (name, s["before"], s["after"])


def test_staying_on_the_subject_does_not_lose_the_answer(scored):
    """Dropping everything would score 100%. Every search still ends with a
    page about it, and no fewer good pages than before."""
    for name in ENGINES:
        s = scored[name]
        assert s["after"]["answered"] >= len(CASES) - 1, (name, [
            c["query"] for c, urls in s["rows"] if not set(urls) & c["on"]])
        assert s["after"]["on"] >= s["before"]["on"], (name, s["before"], s["after"])


if __name__ == "__main__":
    import tempfile
    with pytest.MonkeyPatch.context() as mp, tempfile.TemporaryDirectory() as tmp:
        for name, s in run(mp, Path(tmp)).items():
            print(f"{name}: " + "; ".join(
                f"{when} {s[when]['on']} of {s[when]['shown']} pages on the subject ({s[when]['share']:.0%}), "
                f"{s[when]['answered']} of {len(CASES)} searches with one" for when in ("before", "after")))
            if "-v" in sys.argv:
                titles = {p["url"]: p["title"] for p in PAGES}
                for c, urls in s["rows"]:
                    bad = [titles[u] for u in urls if u not in c["on"]]
                    if bad or not set(urls) & c["on"] or len(set(urls) & c["on"]) < 2:
                        print("   ", c["query"], "|", len(set(urls) & c["on"]), "on; off:", bad)
