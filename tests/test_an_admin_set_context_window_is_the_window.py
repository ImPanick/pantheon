# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2477` — an admin gives a model its context window.

Pantheon read a model's window from the server (llama.cpp's `/slots`, a
`/v1/models` entry, LM Studio's or Ollama's own list), then from a table of
model names, then fell back to 128,000. A server that says nothing about a
model it serves left the agent on the conservative budget, and Ollama was sent
whatever that lookup found as `num_ctx`. Now the admin can state it, in the
same row as the model's temperature and top-p (`B2476`). What the admin set is
the window: basis `admin_set`, ahead of every probe, so it reaches the agent's
budget and Ollama's `num_ctx` without either knowing it exists.

Driven (`Law 20`): the real models PATCH writes a real SQLite row; the real
`model_context` lookups and the real `llm_call` read it, with no endpoint
answering (`B1520`) and only the socket faked.
"""
import asyncio

import pytest

import core.database as database
import routes.model_routes as model_routes
import src.llm_core as llm_core
import src.model_context as mc
from core.database import ModelEndpoint
from src import model_settings
from src.model_settings import ModelSettingError
from tests.helpers.no_endpoint import no_endpoint_answers
from tests.helpers.sqlite_db import make_temp_sqlite

BASE = "http://192.168.1.30:8000/v1"
URL = BASE + "/chat/completions"
OLLAMA = "http://192.168.1.40:11434"
MODEL = "house-model-7b"
_MSG = [{"role": "user", "content": "Say OK"}]


@pytest.fixture(autouse=True)
def _no_endpoint_answers(monkeypatch):
    no_endpoint_answers(monkeypatch)


@pytest.fixture
def db(monkeypatch):
    factory, engine, tmpfile = make_temp_sqlite(database.Base.metadata)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(model_routes, "SessionLocal", factory)
    monkeypatch.setattr(model_routes, "require_operator", lambda request: None)
    with factory() as s:
        s.add(ModelEndpoint(id="ep-a", name="ep-a", base_url=BASE, is_enabled=True,
                            model_type="llm"))
        s.add(ModelEndpoint(id="ep-o", name="ep-o", base_url=OLLAMA, is_enabled=True,
                            model_type="llm"))
        s.commit()
    model_settings.invalidate()
    yield factory
    model_settings.invalidate()


class _Request:
    def __init__(self, body):
        self._body = body
        self.headers = {}

    async def json(self):
        return self._body


def _patch(ep_id, settings):
    router = model_routes.setup_model_routes(model_discovery=None)
    for route in router.routes:
        if getattr(route, "path", "") == "/api/model-endpoints/{ep_id}/models" \
                and "PATCH" in route.methods:
            return asyncio.run(route.endpoint(ep_id, _Request({"settings": settings})))
    raise AssertionError("models PATCH not found")


def test_with_nothing_set_the_window_is_found_as_before(db):
    assert mc.get_context_length_basis(URL, MODEL) == (mc.DEFAULT_CONTEXT, False,
                                                       mc.BASIS_FALLBACK)


def test_what_the_admin_set_is_the_window(db):
    _patch("ep-a", {MODEL: {"context_window": 32768}})
    assert mc.get_context_length_basis(URL, MODEL) == (32768, True, mc.BASIS_ADMIN_SET)
    assert mc.get_context_length(URL, MODEL) == 32768
    assert mc.get_context_length_known(URL, MODEL) == (32768, True)


def test_the_agent_budget_scales_off_it(db):
    """Unknown, the budget stays on the conservative branch (0); stated, it
    scales off what the admin said, and the receipt can say so."""
    assert mc.budget_context_for_model(URL, MODEL) == 0
    _patch("ep-a", {MODEL: {"context_window": 65536}})
    assert mc.budget_context_for_model(URL, MODEL) == 65536
    assert mc.budget_context_basis(URL, MODEL) == (65536, mc.BASIS_ADMIN_SET)


def test_it_wins_over_a_name_match(db):
    """`gpt-4o` is 128,000 by the name table; the admin's word comes first."""
    assert mc.get_context_length_basis(URL, "gpt-4o")[2] == mc.BASIS_KNOWN_TABLE
    _patch("ep-a", {"gpt-4o": {"context_window": 16384}})
    assert mc.get_context_length_basis(URL, "gpt-4o") == (16384, True, mc.BASIS_ADMIN_SET)


def test_clearing_it_returns_to_the_lookup(db):
    _patch("ep-a", {MODEL: {"context_window": 32768}})
    _patch("ep-a", {MODEL: {"context_window": None}})
    assert mc.get_context_length_basis(URL, MODEL)[2] == mc.BASIS_FALLBACK


def test_another_endpoints_setting_does_not_reach_this_one(db):
    _patch("ep-o", {MODEL: {"context_window": 32768}})
    assert mc.get_context_length_basis(URL, MODEL)[2] == mc.BASIS_FALLBACK


class _Resp:
    is_success = True
    status_code = 200
    text = ""

    def json(self):
        return {"model": MODEL, "message": {"role": "assistant", "content": "OK"},
                "done": True, "choices": [{"message": {"content": "OK"}}]}


def test_ollama_is_sent_it_as_num_ctx(db, monkeypatch):
    posted = []

    def sync_post(url, headers=None, json=None, timeout=None):
        posted.append((url, json))
        return _Resp()

    monkeypatch.setattr(llm_core, "_post_routed", sync_post)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda url: False)
    monkeypatch.setattr(llm_core, "note_model_activity", lambda *a, **k: None)
    llm_core._response_cache.clear()
    _patch("ep-o", {MODEL: {"context_window": 24576}})
    llm_core.llm_call(OLLAMA + "/api/chat", MODEL, _MSG, max_tokens=5)
    llm_core._response_cache.clear()
    url, payload = posted[-1]
    assert "/api/chat" in url
    assert payload["options"]["num_ctx"] == 24576


@pytest.mark.parametrize("value", [100, 20_000_000, 4096.5, "4096", True, float("nan")])
def test_a_window_that_is_not_a_whole_number_in_range_is_refused(value):
    with pytest.raises(ModelSettingError) as raised:
        model_settings.validate_entry({"context_window": value})
    assert raised.value.field == "context_window"


def test_a_whole_float_is_kept_as_a_whole_number():
    assert model_settings.validate_entry({"context_window": 8192.0}) == {"context_window": 8192}
    assert isinstance(model_settings.validate_entry({"context_window": 8192.0})["context_window"], int)
