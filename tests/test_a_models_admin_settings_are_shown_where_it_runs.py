# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2478` — what an admin set for a model is shown where the model runs.

`B2476` and `B2477` let an admin give a model its own temperature, top-p and
context window, but only the admin's panel said so. A person whose answers ran
cooler than their preset suggested, or whose window read 32K on a model they
knew as 128K, had nowhere to see why. Now:

* the chat's context panel (`GET /api/session/{id}/context`) carries the
  model's `model_settings`, and the panel adds one line saying what was set and
  that a preset they pick uses its own temperature;
* `/api/models` carries each endpoint's `model_settings`, as the calls resolve
  them, so two endpoints on one address that disagree show nothing (nothing
  applies), and each compare pane says it under its header, except in blind
  mode, where the line could tell the models apart.

Driven (`Law 20`): the real context route and the real `/api/models` over a
real SQLite file; the real `contextUsage.js`, `modelSettings.js` and
`compare/paneSettings.js` under node.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.database as cdb
import routes.model_routes as model_routes
from core.database import ModelEndpoint
from core.database import Session as DbSession
from src import model_settings
from tests.helpers.no_endpoint import no_endpoint_answers
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
BASE = "http://192.168.1.30:8000/v1"
URL = BASE + "/chat/completions"
MODEL = "house-model-7b"
SET = {"temperature": 0.6, "top_p": 0.95, "context_window": 32768}


@pytest.fixture(autouse=True)
def _no_endpoint_answers(monkeypatch):
    no_endpoint_answers(monkeypatch)


@pytest.fixture
def db(monkeypatch):
    factory, engine, tmpfile = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr(model_routes, "SessionLocal", factory)
    with factory() as s:
        s.add(ModelEndpoint(id="ep-a", name="Lab box", base_url=BASE, is_enabled=True,
                            model_type="llm", cached_models=json.dumps([MODEL, "other-model"]),
                            model_settings=json.dumps({MODEL: SET})))
        s.commit()
    model_settings.invalidate()
    model_routes._invalidate_models_cache()
    yield factory
    model_settings.invalidate()
    model_routes._invalidate_models_cache()


# ── where a person reads it: the context panel's route ─────────────────────

@pytest.fixture
def chat(db, monkeypatch):
    import core.session_manager as smod
    import routes.history_routes as history_routes
    import routes.session_routes as session_routes
    import src.settings as settings

    monkeypatch.setattr(smod, "SessionLocal", db)
    monkeypatch.setattr(session_routes, "SessionLocal", db)
    with db() as s:
        s.add(DbSession(id="c1", owner="ann", name="a chat", endpoint_url=URL, model=MODEL,
                        mode="chat", last_accessed=datetime(2026, 1, 1)))
        s.add(DbSession(id="c2", owner="ann", name="plain", endpoint_url=URL, model="other-model",
                        mode="chat", last_accessed=datetime(2026, 1, 1)))
        s.commit()
    monkeypatch.setattr(session_routes, "effective_user", lambda request: "ann")
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: default)
    app = FastAPI()
    app.include_router(history_routes.setup_history_routes(smod.SessionManager()))
    return TestClient(app)


def test_the_context_route_says_what_the_admin_set(chat):
    out = chat.get("/api/session/c1/context").json()
    assert out["model_settings"] == SET
    # And the window the panel is drawn against is the one the admin stated.
    assert out["context_length"] == 32768 and out["window_known"] is True


def test_a_model_with_nothing_set_carries_nothing(chat):
    assert chat.get("/api/session/c2/context").json()["model_settings"] == {}


# ── where a person picks it: the model list ────────────────────────────────

def _api_models():
    router = model_routes.setup_model_routes(model_discovery=None)
    endpoint = next(r.endpoint for r in router.routes
                    if getattr(r, "path", "") == "/api/models" and "GET" in r.methods)
    request = SimpleNamespace(state=SimpleNamespace(api_token=False),
                              app=SimpleNamespace(state=SimpleNamespace(auth_manager=None)),
                              headers={}, query_params={})
    return endpoint(request, refresh=False, background=False, retry="")


def test_the_model_list_carries_each_models_settings(db, monkeypatch):
    monkeypatch.setattr(model_routes, "effective_user", lambda request: "")
    items = [i for i in _api_models()["items"] if i.get("endpoint_id") == "ep-a"]
    assert items and items[0]["model_settings"] == {MODEL: SET}


def test_two_endpoints_that_disagree_show_nothing(db, monkeypatch):
    """Nothing applies to a call, so nothing is shown as applying."""
    monkeypatch.setattr(model_routes, "effective_user", lambda request: "")
    with db() as s:
        s.add(ModelEndpoint(id="ep-b", name="Same box", base_url=BASE + "/", is_enabled=True,
                            model_type="llm", cached_models=json.dumps([MODEL]),
                            model_settings=json.dumps({MODEL: {"temperature": 0.2}})))
        s.commit()
    model_settings.invalidate()
    items = {i["endpoint_id"]: i for i in _api_models()["items"] if i.get("endpoint_id")}
    assert items["ep-a"]["model_settings"] == {}
    assert items["ep-b"]["model_settings"] == {}


# ── the lines themselves ───────────────────────────────────────────────────

node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _node(body: str):
    harness = f"""
import {{ describeModelSettings }} from {json.dumps((JS / "modelSettings.js").as_uri())};
import {{ modelSettingsNote }} from {json.dumps((JS / "contextUsage.js").as_uri())};
import {{ paneSettingsLine }} from {json.dumps((JS / "compare" / "paneSettings.js").as_uri())};
const out = (() => {{ {body} }})();
console.log(JSON.stringify(out));
"""
    done = subprocess.run(["node", "--input-type=module", "-e", harness],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@node
def test_the_panel_line_says_what_was_set_and_what_beats_it():
    got = _node(f"""const s = {json.dumps(SET)};
      return [modelSettingsNote({{model_settings: s}}, describeModelSettings),
              modelSettingsNote({{model_settings: {{top_p: 0.9}}}}, describeModelSettings),
              modelSettingsNote({{model_settings: {{}}}}, describeModelSettings),
              modelSettingsNote({{}}, describeModelSettings),
              modelSettingsNote({{model_settings: s}})];""")
    assert got == [
        "Set by an admin for this model: temperature 0.6, top-p 0.95, context 32,768. "
        "A preset you pick uses its own temperature.",
        "Set by an admin for this model: top-p 0.9.",
        "", "", ""]


@node
def test_a_compare_pane_says_it_unless_the_comparison_is_blind():
    got = _node("""const models = [
        {id: 'm', url: 'u1', endpointId: 'e1', settings: {temperature: 0.6}},
        {id: 'm', url: 'u2', endpointId: 'e2', settings: null}];
      return [paneSettingsLine({model: 'm', endpointId: 'e1'}, models, false),
              paneSettingsLine({model: 'm', endpointId: 'e2'}, models, false),
              paneSettingsLine({model: 'm', endpoint: 'u1'}, models, false),
              paneSettingsLine({model: 'm', endpointId: 'e1'}, models, true),
              paneSettingsLine({model: 'm', endpointId: 'e1'}, null, false)];""")
    assert got == ["Set by an admin: temperature 0.6", "", "Set by an admin: temperature 0.6", "", ""]


def test_every_place_that_draws_a_pane_or_the_panel_says_it():
    """Wired (`Law 13`): each of the three places a pane is built, the model
    swap, the model list and the panel's one caller."""
    index = (JS / "compare" / "index.js").read_text(encoding="utf-8")
    panes = (JS / "compare" / "panes.js").read_text(encoding="utf-8")
    models = (JS / "compare" / "models.js").read_text(encoding="utf-8")
    chat_js = (JS / "chat.js").read_text(encoding="utf-8")
    assert index.count("markPaneSettings(grid);") == 1
    assert panes.count("markPaneSettings(grid);") == 2
    assert panes.count("markPaneSettings(document.querySelector('.compare-grid'));") == 1
    assert models.count("settings: set[mid] || null,") == 2
    assert "describeSettings: describeModelSettings," in chat_js
