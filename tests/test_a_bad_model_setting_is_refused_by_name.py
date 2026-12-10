# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2476` — a model setting the providers would refuse is refused on save.

The models PATCH takes `{"settings": {model: {"temperature": …, "top_p": …}}}`.
A value out of range, not a number, not finite, a top-p of 0, or a field no
model has is refused with a 400 that names it, and nothing in the body is
written: the checkboxes in the same PATCH wait for a good one. A stored value
that no longer validates (a hand edit) is read as none, so no call sends it.

Driven (`Law 20`): the real validator, and the real PATCH over a real SQLite row.
"""
import asyncio
import json

import pytest
from fastapi import HTTPException

import core.database as database
import routes.model_routes as model_routes
from core.database import ModelEndpoint
from src import model_settings
from src.model_settings import ModelSettingError
from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.mark.parametrize("entry, field", [
    ({"temperature": 2.5}, "temperature"),
    ({"temperature": -0.1}, "temperature"),
    ({"temperature": "0.5"}, "temperature"),
    ({"temperature": True}, "temperature"),
    ({"temperature": float("nan")}, "temperature"),
    ({"top_p": float("inf")}, "top_p"),
    ({"top_p": 1.5}, "top_p"),
    ({"top_p": 0}, "top_p"),
    ({"top_k": 40}, "top_k"),
])
def test_the_validator_names_what_it_refused(entry, field):
    with pytest.raises(ModelSettingError) as raised:
        model_settings.validate_entry(entry)
    assert raised.value.field == field
    assert field in str(raised.value)


def test_the_edges_of_each_range_are_kept():
    assert model_settings.validate_entry({"temperature": 0, "top_p": 1}) == \
        {"temperature": 0.0, "top_p": 1.0}
    assert model_settings.validate_entry({"temperature": 2.0, "top_p": None}) == \
        {"temperature": 2.0}


def test_a_stored_value_that_no_longer_validates_is_none():
    assert model_settings.parse_stored(json.dumps({"m": {"temperature": 9}})) == {}
    assert model_settings.parse_stored("not json") == {}
    assert model_settings.parse_stored(None) == {}


class _Request:
    def __init__(self, body):
        self._body = body
        self.headers = {}

    async def json(self):
        return self._body


@pytest.fixture
def db(monkeypatch):
    factory, engine, tmpfile = make_temp_sqlite(database.Base.metadata)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(model_routes, "SessionLocal", factory)
    monkeypatch.setattr(model_routes, "require_operator", lambda request: None)
    with factory() as s:
        s.add(ModelEndpoint(id="ep-a", name="ep-a", base_url="http://192.168.1.30:8000/v1",
                            is_enabled=True, model_type="llm"))
        s.commit()
    yield factory
    model_settings.invalidate()


def _patch(body):
    router = model_routes.setup_model_routes(model_discovery=None)
    for route in router.routes:
        if getattr(route, "path", "") == "/api/model-endpoints/{ep_id}/models" \
                and "PATCH" in route.methods:
            return asyncio.run(route.endpoint("ep-a", _Request(body)))
    raise AssertionError("models PATCH not found")


def test_a_refused_value_writes_nothing_in_the_same_body(db):
    with pytest.raises(HTTPException) as raised:
        _patch({"hidden": ["m-hidden"], "settings": {"m": {"temperature": 3}}})
    assert raised.value.status_code == 400
    assert "temperature" in str(raised.value.detail)
    with db() as s:
        ep = s.get(ModelEndpoint, "ep-a")
        assert ep.model_settings is None
        assert ep.hidden_models is None


@pytest.mark.parametrize("settings", [["m"], {"": {"temperature": 0.5}}, {"m": "hot"}])
def test_a_badly_shaped_body_is_refused(db, settings):
    with pytest.raises(HTTPException) as raised:
        _patch({"settings": settings})
    assert raised.value.status_code == 400
