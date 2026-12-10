# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2476` — an admin gives a model its own temperature and top-p.

Settings > Models > Added Models had one temperature for everything: the
preset's, or a door's default of 1.0. A model that wants 0.6 (or a top-p of
0.95) got whatever the chat asked for. Now the admin sets it on the model's
row; it is stored on the endpoint (`model_endpoints.model_settings`), written
only through the endpoint's models PATCH, and read by all three model doors.

What wins, highest first (`src/model_settings.py` states the order): a
temperature the person chose in a preset, a temperature a caller asked for that
is not the default (background jobs ask for 0.2 on purpose), the admin's value,
a family profile, the default. A provider's rule still applies last.

Driven (`Law 20`): the real models PATCH writes a real SQLite row; the real
`llm_call`, `llm_call_async` and `stream_llm` read it and post through a faked
socket, the same wire `test_a_chosen_temperature_reaches_a_local_model` uses.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

import core.database as database
import routes.model_routes as model_routes
import src.llm_core as llm_core
from core.database import ModelEndpoint
from src import model_settings
from tests.helpers.no_endpoint import no_endpoint_answers
from tests.helpers.sqlite_db import make_temp_sqlite

BASE = "http://192.168.1.30:8000/v1"
URL = BASE + "/chat/completions"
MODEL = "llama-3.3-70b"
MINIMAX = "example-org/MiniMax-M2.7-BF16-mlx-4Bit"
CHOSEN = frozenset({"temperature"})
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
        for ep_id, base in (("ep-a", BASE), ("ep-b", "http://192.168.1.31:8000/v1")):
            s.add(ModelEndpoint(id=ep_id, name=ep_id, base_url=base, is_enabled=True,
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


class _Resp:
    is_success = True
    status_code = 200
    text = ""

    def json(self):
        return {"choices": [{"message": {"content": "OK"}}]}


@pytest.fixture
def wire(monkeypatch):
    posted = []
    llm_core._response_cache.clear()

    def sync_post(url, headers=None, json=None, timeout=None):
        posted.append(json)
        return _Resp()

    async def async_post(client, url, headers, json=None, **kwargs):
        posted.append(json)
        return _Resp()

    class _Stream:
        def __init__(self, payload):
            self.payload = payload

        async def __aenter__(self):
            posted.append(self.payload)
            return SimpleNamespace(status_code=200, aiter_lines=self._lines, aread=self._aread)

        async def __aexit__(self, *exc):
            return False

        async def _lines(self):
            yield 'data: {"choices": [{"delta": {"content": "hi"}}]}'
            yield "data: [DONE]"

        async def _aread(self):
            return b""

    monkeypatch.setattr(llm_core, "_post_routed", sync_post)
    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware_async", async_post)
    monkeypatch.setattr(llm_core, "_get_http_client", lambda: SimpleNamespace(
        stream=lambda method, url, json=None, **kw: _Stream(json)))
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda url: False)
    monkeypatch.setattr(llm_core, "note_model_activity", lambda *a, **k: None)
    yield posted
    llm_core._response_cache.clear()


def _sync(model=MODEL, temperature=1.0, explicit=frozenset()):
    return llm_core.llm_call(URL, model, _MSG, temperature=temperature, max_tokens=5,
                             explicit_params=explicit)


def _nonstream(model=MODEL, temperature=1.0, explicit=frozenset()):
    return asyncio.run(llm_core.llm_call_async_with_route_fallback(
        [(URL, model, {})], _MSG, fallback_statuses=set(), temperature=temperature,
        max_tokens=5, explicit_params=explicit))


def _stream(model=MODEL, temperature=1.0, explicit=frozenset()):
    async def drain():
        return [c async for c in llm_core.stream_llm_with_fallback(
            [(URL, model, {})], _MSG, temperature=temperature, max_tokens=5,
            explicit_params=explicit)]
    return asyncio.run(drain())


DOORS = pytest.mark.parametrize("door", [_sync, _nonstream, _stream],
                                ids=["llm_call", "llm_call_async", "stream_llm"])


@DOORS
def test_the_admins_values_reach_the_wire(db, wire, door):
    answer = _patch("ep-a", {MODEL: {"temperature": 0.6, "top_p": 0.95}})
    assert answer["settings"] == {MODEL: {"temperature": 0.6, "top_p": 0.95}}
    assert answer["ambiguous"] == []
    door()
    assert wire[-1]["temperature"] == 0.6
    assert wire[-1]["top_p"] == 0.95


@DOORS
def test_a_model_with_nothing_set_is_unchanged(db, wire, door):
    _patch("ep-a", {"another-model": {"temperature": 0.6, "top_p": 0.95}})
    door()
    assert wire[-1]["temperature"] == 1.0
    assert "top_p" not in wire[-1]


@DOORS
def test_a_chosen_preset_beats_the_models_own_temperature(db, wire, door):
    _patch("ep-a", {MODEL: {"temperature": 0.6, "top_p": 0.95}})
    door(temperature=1.2, explicit=CHOSEN)
    assert wire[-1]["temperature"] == 1.2
    assert wire[-1]["top_p"] == 0.95


@DOORS
def test_an_internal_job_keeps_the_temperature_it_asked_for(db, wire, door):
    _patch("ep-a", {MODEL: {"temperature": 0.6}})
    door(temperature=0.2)
    assert wire[-1]["temperature"] == 0.2


def test_the_admins_values_survive_a_family_profile(db, wire):
    """MiniMax on a local box is held at 0.2 when nobody chose; the admin
    choosing for that model is a choice, so the clamp leaves it, and the
    profile's own top-p is only a default under the admin's."""
    _patch("ep-a", {MINIMAX: {"temperature": 0.7, "top_p": 0.8}})
    _sync(model=MINIMAX)
    assert wire[-1]["temperature"] == 0.7
    assert wire[-1]["top_p"] == 0.8


def test_clearing_returns_the_model_to_its_defaults(db, wire):
    _patch("ep-a", {MODEL: {"temperature": 0.6, "top_p": 0.95}})
    answer = _patch("ep-a", {MODEL: None})
    assert answer["settings"] == {}
    with db() as s:
        assert s.get(ModelEndpoint, "ep-a").model_settings is None
    _sync()
    assert wire[-1]["temperature"] == 1.0
    assert "top_p" not in wire[-1]


def test_a_change_is_not_served_from_an_old_cached_answer(db, wire):
    _patch("ep-a", {MODEL: {"temperature": 0.6}})
    _sync()
    _patch("ep-a", {MODEL: {"temperature": 0.3}})
    _sync()
    assert [p["temperature"] for p in wire] == [0.6, 0.3]


def test_two_endpoints_on_one_address_are_named_and_neither_applies(db, wire):
    with db() as s:
        s.add(ModelEndpoint(id="ep-c", name="ep-c", base_url=BASE + "/", is_enabled=True,
                            model_type="llm"))
        s.commit()
    _patch("ep-a", {MODEL: {"temperature": 0.6}})
    answer = _patch("ep-c", {MODEL: {"temperature": 0.3}})
    assert answer["ambiguous"] == [MODEL]
    _sync()
    assert wire[-1]["temperature"] == 1.0


def test_the_admin_listing_carries_each_models_settings(db, monkeypatch):
    """The row's line is drawn from the models listing the panel already reads."""
    monkeypatch.setattr(model_routes, "runs_instance", lambda request: True)
    monkeypatch.setattr(model_routes, "_probe_endpoint", lambda *a, **k: [])
    with db() as s:
        ep = s.get(ModelEndpoint, "ep-a")
        ep.cached_models = json.dumps([MODEL, "another-model"])
        ep.pinned_models = json.dumps([MODEL, "another-model"])
        s.commit()
    _patch("ep-a", {MODEL: {"top_p": 0.9}})
    router = model_routes.setup_model_routes(model_discovery=None)
    listing = next(r.endpoint for r in router.routes
                   if getattr(r, "path", "") == "/api/model-endpoints/{ep_id}/models"
                   and "GET" in r.methods)
    rows = {row["id"]: row for row in listing("ep-a", _Request({}), SimpleNamespace(headers={}))}
    assert rows[MODEL]["settings"] == {"top_p": 0.9}
    assert rows["another-model"]["settings"] == {}
