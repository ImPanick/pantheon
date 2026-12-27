# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3080`. A search goes to the engines that were chosen and no others, and
says so when none of them answers.

Measured against the pinned SearXNG (2026.5.31) and the newest: naming engines
beside a category searched both, so a pin to three engines also asked Google,
Brave, DuckDuckGo, Startpage and Wikipedia; a pin to names the instance no
longer has asked all its defaults; and the reasons SearXNG gives for engines
that refuse were dropped, so a blocked search was an empty one.

The fake below answers as SearXNG does, `parse_generic`'s union included.
"""
import httpx
import pytest

import services.search.core as core
import services.search.engines as engines
import services.search.providers as prov
from services.search.analytics import SearchDownError

DEFAULTS = {"google cse", "duckduckgo", "wikipedia"}
HAS = {"google cse": True, "duckduckgo": True, "bing": False, "wikipedia": False, "bing news": True}


class SearXNG:
    def __init__(self):
        self.asked, self.requests = [], []
        self.refuse = {}
        self.rows = [{"title": "Rack server cooling", "url": "https://a.example/1",
                      "content": "How to cool a rack server.", "engines": ["bing"]}]
        self.dead = None

    def get(self, url, params=None, headers=None, timeout=None, **kw):
        if self.dead:
            raise self.dead
        params = dict(params or {})
        req = httpx.Request("GET", url)
        if url.endswith("/config"):
            return httpx.Response(200, request=req, json={"engines": [
                {"name": n, "time_range_support": t, "enabled": n in DEFAULTS} for n, t in HAS.items()]})
        self.requests.append(params)
        named = {n.strip() for n in params.get("engines", "").split(",")} & set(HAS)
        if params.get("categories") == "news":
            named |= {"bing news"}
        elif params.get("categories") or not named:
            named |= DEFAULTS
        self.asked.append(named)
        bad = [[n, self.refuse[n]] for n in named if n in self.refuse]
        up = named - set(self.refuse)
        return httpx.Response(200, request=req, json={
            "results": self.rows if up else [], "unresponsive_engines": bad})


@pytest.fixture
def sx(monkeypatch):
    s = SearXNG()
    from src import paced_http
    monkeypatch.setattr(paced_http, "get_sync", s.get)
    monkeypatch.setattr(prov, "_get_search_instance", lambda: "http://sx.test:8080")
    monkeypatch.setattr(prov, "_widen_engines_allowed", lambda: False)
    pick(monkeypatch, "bing")
    engines.forget()
    with engines._answers_lock:
        engines._answers.clear()
    yield s
    engines.forget()


def pick(monkeypatch, names):
    monkeypatch.setattr(prov, "_get_search_settings",
                        lambda: {"search_provider": "searxng", "searxng_engines": names})


def test_only_the_named_engines_see_the_query(sx):
    assert prov.searxng_search_api("rack server cooling")
    assert sx.asked == [{"bing"}]


def test_an_engine_the_instance_dropped_does_not_open_the_rest(sx, monkeypatch):
    pick(monkeypatch, "mojeek,presearch,bing")
    prov.searxng_search_api("rack server cooling")
    assert sx.asked == [{"bing"}]
    pick(monkeypatch, "mojeek,presearch")
    with pytest.raises(SearchDownError) as e:
        prov.searxng_search_api("rack server cooling")
    assert sx.asked == [{"bing"}], "a pin with no engine left was sent to the instance's defaults"
    assert "Mojeek and Presearch" in str(e.value) and "Settings" in e.value.fix


@pytest.mark.parametrize("reason,words", [
    ("CAPTCHA", "asked for a CAPTCHA"),
    ("Suspended: too many requests", "too many requests"),
    ("access denied", "refused the request"),
    ("timeout", "took too long"),
])
def test_a_refusal_is_said_in_the_engines_own_reason(sx, reason, words):
    sx.refuse = {"bing": reason}
    with pytest.raises(SearchDownError) as e:
        prov.searxng_search_api("rack server cooling")
    assert "Bing" in e.value.reason and words in e.value.reason
    assert len(sx.requests) == 1, "a refusing engine was asked again at once"


def test_one_engine_that_answers_is_enough(sx, monkeypatch):
    pick(monkeypatch, "google cse,duckduckgo")
    sx.refuse = {"duckduckgo": "CAPTCHA"}
    assert prov.searxng_search_api("rack server cooling")
    said = engines.last_answers()
    assert said["duckduckgo"]["state"] == "blocked"


def test_found_nothing_is_not_down(sx):
    sx.rows = []
    assert prov.searxng_search_api("rack server cooling") == []
    assert engines.last_answers()["bing"]["state"] == "empty"


def test_a_service_that_is_not_there_is_named(sx):
    sx.dead = httpx.ConnectError("refused")
    with pytest.raises(SearchDownError) as e:
        prov.searxng_search_api("rack server cooling")
    assert "SearXNG" in e.value.reason and "nothing answered there" in e.value.reason


def test_a_year_is_a_date_and_not_the_news(sx, monkeypatch):
    pick(monkeypatch, "google cse")
    prov.searxng_search_api("G292-Z20 price", time_filter="year")
    assert sx.asked == [{"google cse"}] and sx.requests[0]["time_range"] == "year"


def test_an_engine_without_dates_is_still_asked(sx):
    """SearXNG passes over one silently when a date is named."""
    prov.searxng_search_api("G292-Z20 price", time_filter="year")
    assert sx.asked == [{"bing"}] and "time_range" not in sx.requests[0]


def test_the_block_a_model_reads_says_search_is_down(sx, monkeypatch, tmp_path):
    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(core, "_get_search_settings", lambda: {"search_provider": "searxng"})
    core.search_cache_index.clear()
    sx.refuse = {"bing": "CAPTCHA"}
    report = {}
    text, sources = core.comprehensive_web_search("rack server cooling", return_sources=True, report=report)
    assert "asked for a CAPTCHA" in text and "not the same as finding nothing" in text and sources == []
    assert report["down"]["reason"].startswith("No search engine answered: Bing asked")
    assert len(sx.requests) == 1


def test_settings_lists_each_engine_and_what_it_said(sx, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import routes.search.search_routes as sr
    monkeypatch.setattr(sr, "require_operator", lambda request: None)
    pick(monkeypatch, "bing,mojeek")
    sx.refuse = {"bing": "CAPTCHA"}
    with pytest.raises(SearchDownError):
        prov.searxng_search_api("x y")
    app = FastAPI()
    app.include_router(sr.setup_search_routes())
    d = TestClient(app).get("/api/search/engines").json()
    rows = {e["name"]: e for e in d["engines"]}
    assert rows["bing"]["chosen"] and rows["bing"]["words"] == "asked for a CAPTCHA"
    assert rows["mojeek"]["state"] == "gone"
    assert rows["duckduckgo"] == {"name": "duckduckgo", "label": "DuckDuckGo", "chosen": False, "here": True,
                                  "state": "", "words": "", "at": None}
    assert "bing news" not in rows and len(sx.requests) == 1, "listing the engines ran a search"


def test_the_engine_list_is_the_operators(monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    import routes.search.search_routes as sr

    def no(request):
        raise HTTPException(403, "no")
    monkeypatch.setattr(sr, "require_operator", no)
    app = FastAPI()
    app.include_router(sr.setup_search_routes())
    assert TestClient(app).get("/api/search/engines").status_code == 403


def test_health_says_a_running_searxng_whose_engines_refuse(sx):
    from src.service_health import searxng_health
    settings = {"search_provider": "searxng", "search_url": "http://sx.test:8080", "searxng_engines": "bing"}

    class R:
        status_code = 200
    ok = searxng_health(settings, http_get=lambda *a, **k: R())
    assert ok["status"] == "ok"
    sx.refuse = {"bing": "too many requests"}
    with pytest.raises(SearchDownError):
        prov.searxng_search_api("rack server cooling")
    got = searxng_health(settings, http_get=lambda *a, **k: R())
    assert got["status"] == "degraded" and "Bing says it is getting too many requests" in got["detail"]


def test_the_choice_in_settings_wins_over_the_environment(monkeypatch):
    monkeypatch.setenv("SEARXNG_GENERAL_ENGINES", "bing")
    assert engines.chosen({"searxng_engines": "duckduckgo, Google CSE"}, "x") == ["duckduckgo", "google cse"]
    assert engines.chosen({"searxng_engines": ""}, "x") == ["bing"]
    monkeypatch.delenv("SEARXNG_GENERAL_ENGINES")
    assert engines.chosen({}, "bing,mojeek") == ["bing", "mojeek"]


def test_every_way_to_install_ships_the_same_engines():
    """`D-2026-12-26-05`. The default is written in eight files, and each one
    decides who sees a stock install's searches."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    stock = "google cse,duckduckgo"
    for name in ("services/search/providers.py", "docker-compose.yml", "docker-compose.gpu-amd.yml",
                 "docker-compose.gpu-nvidia.yml", "deploy/swarm/pantheon-stack.yml",
                 "deploy/helm/pantheon/values.yaml", ".env.example", "docs/setup.md"):
        text = (root / name).read_text(encoding="utf-8")
        found = re.findall(r'SEARXNG_GENERAL_ENGINES(?:=\$\{SEARXNG_GENERAL_ENGINES:-|=|: "|", "|` \| `)'
                           r'([a-z][a-z ,]*)', text)
        assert found and set(found) == {stock}, (name, found)
    assert all(n in engines.WEB_ENGINES for n in engines.parse(stock))


def test_the_live_check_prints_what_each_engine_said(sx, monkeypatch, capsys):
    """`scripts/try_search.py` is run once on somebody's own machine, so it
    has to say everything the first time."""
    from scripts import try_search
    monkeypatch.setattr(try_search, "wait_for", lambda *a, **k: True)
    monkeypatch.setattr(try_search.logging, "disable", lambda *a: None)
    monkeypatch.setattr(core, "_read_cache", lambda *a, **k: None, raising=False)
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr("sys.stderr.reconfigure", lambda **k: None, raising=False)
    pick(monkeypatch, "google cse,duckduckgo")
    sx.refuse = {"google cse": "CAPTCHA", "duckduckgo": "too many requests"}
    assert try_search.main(["a rack nobody has searched for"]) == 1
    said = capsys.readouterr().out
    assert "Google: asked for a CAPTCHA" in said
    assert "DuckDuckGo: says it is getting too many requests" in said
    assert "Search is down" in said and "Pages kept: 0" in said
