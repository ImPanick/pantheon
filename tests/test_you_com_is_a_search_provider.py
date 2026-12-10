# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2473`. You.com's Web Search API as a search provider, with a key, off until picked.

Odysseus added You.com in `cf0aa71d` (#6809) with a keyless default. Here a
key is required (`Law 16`: nothing reaches You.com until a person picks it and
gives one), the request is paced like every other provider (`B1533`) and the
key never reaches the agent (`admin_tools._SECRET_KEYS`). The request shape is
You.com's documented one: `POST https://ydc-index.io/v1/search`, `X-API-Key`,
`query`, `count`, `safesearch`, `freshness`; results under `results.web`.
"""
import json

import pytest

from services.search import core, providers


class _Response:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def raise_for_status(self):
        return None

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.fixture
def sent(monkeypatch):
    calls = []
    body = {"value": {"results": {
        "web": [
            {"url": "https://a.example/", "title": "A", "snippets": ["one", " two ", "three"],
             "description": "about a", "page_age": "2026-12-01T00:00:00"},
            {"url": "", "title": "no url"},
            {"url": "https://b.example/", "title": "B", "description": "about b"},
        ],
        "news": [{"url": "https://a.example/", "title": "dupe"},
                 {"url": "https://c.example/", "title": "C", "snippets": []}],
    }}}

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _Response(body["value"])

    from src import paced_http
    monkeypatch.setattr(paced_http, "post_sync", post)
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {"search_safesearch": "moderate"})
    monkeypatch.delenv("YDC_API_KEY", raising=False)
    return calls, body


def test_no_key_no_request(sent):
    calls, _ = sent
    assert providers.you_com_search("hello") == []
    assert calls == []


def test_a_keyed_search_sends_youcoms_request_and_reads_its_answer(sent, monkeypatch):
    calls, _ = sent
    monkeypatch.setenv("YDC_API_KEY", "ydc-k")
    out = providers.you_com_search("hello", count=3, time_filter="week")
    url, kwargs = calls[0]
    assert url == "https://ydc-index.io/v1/search"
    assert kwargs["headers"]["X-API-Key"] == "ydc-k"
    assert kwargs["json"] == {"query": "hello", "count": 3, "safesearch": "moderate",
                              "freshness": "week"}
    assert out == [
        {"title": "A", "url": "https://a.example/", "snippet": "one two",
         "age": "2026-12-01T00:00:00"},
        {"title": "B", "url": "https://b.example/", "snippet": "about b", "age": ""},
        {"title": "C", "url": "https://c.example/", "snippet": "", "age": ""},
    ]


def test_a_saved_key_wins_and_the_chain_reaches_you_com(sent, monkeypatch):
    calls, _ = sent
    monkeypatch.setattr(providers, "_get_search_settings",
                        lambda: {"you_com_api_key": "saved", "search_safesearch": "strict"})
    out = core._call_provider("you_com", "hello", 1)
    assert [r["url"] for r in out] == ["https://a.example/"]
    assert calls[0][1]["headers"]["X-API-Key"] == "saved"
    assert calls[0][1]["json"]["safesearch"] == "strict"


@pytest.mark.parametrize("body", [json.JSONDecodeError("x", "<html>", 0), [], {"results": []}])
def test_a_bad_answer_is_no_results(sent, monkeypatch, body):
    from src import paced_http
    monkeypatch.setenv("YDC_API_KEY", "k")
    monkeypatch.setattr(paced_http, "post_sync", lambda *a, **k: _Response(body))
    assert providers.you_com_search("hello") == []


def test_you_com_is_a_keyed_provider_and_its_key_is_a_secret():
    assert providers.PROVIDER_INFO["you_com"] == ("You.com", True, False)
    assert core._is_secret_key("you_com_api_key")
