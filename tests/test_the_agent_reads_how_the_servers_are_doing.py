# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2595` — the agent reads how the person's servers and network are doing,
from the Prometheus or Grafana an admin linked (phase 1 of the telemetry plan).

The owner, 2026-12-19: *"Making Pantheon able to receive prometheus/grafana
telemetry from various endpoints... pointed at pantheon.. giving the agent a
real actionable 'hows my network/servers etc' capability"*, and on the plan,
*"Concur with 2"*.

**Measured before this file:** Pantheon only exported its own numbers
(`/metrics`, the OTLP push). No tool could read a Prometheus, and an agent
asked "is anything down?" had nothing to ask.

Driven: a real SQLite table with the real sealing, the real routes over HTTP,
and the real tool against a fake Prometheus API on loopback, which records
every path and header it is sent.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_sources as T
from src.agent_tools import telemetry_tools as TT


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """A database with the telemetry table and its own sealing key."""
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetrySource.__table__])
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_fernet", None)
    factory.engine = engine
    return factory


class _Prom:
    """A fake Prometheus HTTP API on loopback. `seen` is every request."""

    def __init__(self):
        self.seen = []
        self.need = None          # an Authorization header it insists on
        prom = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(parts.query).items()}
                prom.seen.append(("GET", parts.path, q, self.headers.get("Authorization")))
                if prom.need and self.headers.get("Authorization") != prom.need:
                    return self._send(401, {"status": "error", "error": "unauthorized"})
                path = parts.path.split("/api/datasources/proxy/uid/grafuid", 1)[-1]
                if path == "/api/v1/status/buildinfo":
                    return self._send(200, {"status": "success", "data": {"version": "3.1.0"}})
                if path == "/api/v1/query":
                    if q.get("query") == "bad(":
                        return self._send(400, {"status": "error", "errorType": "bad_data",
                                                "error": "parse error: unexpected end of input"})
                    return self._send(200, {"status": "success", "data": {"resultType": "vector", "result": [
                        {"metric": {"__name__": "node_load1", "instance": "a:9100"}, "value": [1, "0.5"]},
                        {"metric": {"__name__": "node_load1", "instance": "b:9100"}, "value": [1, "3.25"]},
                    ]}})
                if path == "/api/v1/query_range":
                    start = float(q["start"])
                    step = int(q["step"])
                    vals = [[start + i * step, str(v)] for i, v in enumerate([1, 4, 2, 9, 3])]
                    return self._send(200, {"status": "success", "data": {"resultType": "matrix", "result": [
                        {"metric": {"__name__": "x", "instance": "a"}, "values": vals}]}})
                if path == "/api/v1/alerts":
                    return self._send(200, {"status": "success", "data": {"alerts": [
                        {"labels": {"alertname": "DiskFilling", "severity": "warning", "instance": "nas"},
                         "annotations": {"summary": "/tank is 91% full"}, "state": "pending",
                         "activeAt": "2026-12-19T10:00:00Z"},
                        {"labels": {"alertname": "HostDown", "severity": "critical", "instance": "r630b"},
                         "annotations": {"summary": "r630b has not answered for 5m"}, "state": "firing",
                         "activeAt": "2026-12-19T11:00:00Z"},
                    ]}})
                if path == "/api/v1/targets":
                    return self._send(200, {"status": "success", "data": {"activeTargets": [
                        {"labels": {"job": "node", "instance": "r430:9100"}, "health": "up",
                         "lastScrape": "2026-12-19T11:00:00Z", "lastError": ""},
                        {"labels": {"job": "node", "instance": "r630b:9100"}, "health": "down",
                         "lastScrape": "2026-12-19T11:00:00Z", "lastError": "connection refused"},
                    ]}})
                return self._send(404, {"status": "error", "error": "not found"})

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def prom():
    p = _Prom()
    yield p
    p.close()


@pytest.fixture()
def may(monkeypatch):
    """Everyone may read, unless a test says otherwise."""
    allowed = {"ada": True}
    monkeypatch.setattr(T, "may_query", lambda owner: allowed.get(owner, False))
    return allowed


# ── the store ────────────────────────────────────────────────────────────────

def test_a_source_is_refused_in_words_when_it_is_not_one(world):
    for bad, words in [
        ({"name": "", "url": "http://x:9090"}, "name"),
        ({"name": "a", "url": "ftp://x"}, "http://"),
        ({"name": "a", "url": "http://u:p@x:9090"}, "sign-in fields"),
        ({"name": "a", "url": "http://x:9090/?q=1"}, "no ? or #"),
        ({"name": "a", "kind": "grafana", "url": "http://g:3000"}, "uid"),
        ({"name": "a", "url": "http://x", "auth": "basic", "secret": "s"}, "user name"),
        ({"name": "a", "url": "http://x", "auth": "bearer"}, "token or password"),
        ({"name": "a", "url": "http://x", "kind": "influx"}, "one of prometheus, grafana, influxdb"),
    ]:
        with pytest.raises(T.TelemetryError) as e:
            T.save_source(bad)
        assert words in str(e.value), (bad, str(e.value))
    assert T.list_sources() == []


def test_the_secret_is_sealed_at_rest_and_never_listed(world):
    saved = T.save_source({"name": "R430", "url": "http://10.0.0.5:9090/", "auth": "bearer",
                           "secret": "glsa_topsecret"})
    assert saved["url"] == "http://10.0.0.5:9090" and saved["has_secret"] is True
    assert "secret" not in saved and "glsa_topsecret" not in json.dumps(T.list_sources())
    with world.engine.connect() as c:
        raw = c.execute(text("select secret from telemetry_sources")).scalar()
    assert raw.startswith("enc:") and "glsa_topsecret" not in raw
    assert T._load(saved["id"])["secret"] == "glsa_topsecret"


def test_an_edit_with_no_secret_keeps_the_one_stored_and_a_new_sign_in_needs_one(world):
    s = T.save_source({"name": "R430", "url": "http://10.0.0.5:9090", "auth": "bearer", "secret": "one"})
    T.save_source({"url": "http://10.0.0.6:9090"}, s["id"])
    assert T._load(s["id"])["secret"] == "one" and T._load(s["id"])["url"] == "http://10.0.0.6:9090"
    with pytest.raises(T.TelemetryError):
        T.save_source({"auth": "basic", "username": "prom"}, s["id"])
    T.save_source({"auth": "none"}, s["id"])
    assert T._load(s["id"])["secret"] == ""


def test_two_sources_cannot_share_a_name(world):
    T.save_source({"name": "R430", "url": "http://a:9090"})
    with pytest.raises(T.TelemetryError) as e:
        T.save_source({"name": "R430", "url": "http://b:9090"})
    assert "already called" in str(e.value)


# ── the tool, against a real HTTP server ─────────────────────────────────────

def test_query_answers_each_series_highest_first_with_the_bearer_token(world, prom, may):
    prom.need = "Bearer tok"
    T.save_source({"name": "R430", "url": prom.url, "auth": "bearer", "secret": "tok"})
    out = _run(TT.run_telemetry({"action": "query", "promql": "node_load1"}, owner="ada"))
    assert out["exit_code"] == 0, out
    text_out = out["output"]
    assert text_out.index('instance="b:9100"} = 3.25') < text_out.index('instance="a:9100"} = 0.5')
    assert prom.seen[-1][1] == "/api/v1/query" and prom.seen[-1][2]["query"] == "node_load1"


def test_range_is_answered_as_a_summary_worked_out_here(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    out = _run(TT.run_telemetry({"action": "range", "promql": "x", "minutes": 30}, owner="ada"))
    assert out["exit_code"] == 0, out
    assert "min 1, max 9, mean 3.8, p95 9, last 3, change +2" in out["output"]
    q = prom.seen[-1][2]
    assert prom.seen[-1][1] == "/api/v1/query_range" and int(q["step"]) >= TT.MIN_STEP
    assert 1790 <= float(q["end"]) - float(q["start"]) <= 1810


def test_alerts_put_firing_before_pending_with_their_summary(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    out = _run(TT.run_telemetry("alerts", owner="ada"))["output"]
    assert "1 firing, 1 pending" in out
    assert out.index("[firing] HostDown (critical)") < out.index("[pending] DiskFilling")
    assert "r630b has not answered for 5m" in out


def test_targets_say_which_are_down_and_why(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    out = _run(TT.run_telemetry({"action": "targets"}, owner="ada"))["output"]
    assert "2 targets, 1 up, 1 not up." in out and "job node: 1 up, 1 down" in out
    assert "[down] node r630b:9100" in out and "connection refused" in out
    assert "r430:9100" not in out


def test_a_grafana_source_is_asked_through_its_datasource_proxy(world, prom, may):
    T.save_source({"name": "Grafana", "kind": "grafana", "url": prom.url, "datasource_uid": "grafuid",
                   "auth": "basic", "username": "viewer", "secret": "pw"})
    out = _run(TT.run_telemetry({"action": "query", "promql": "up"}, owner="ada"))
    assert out["exit_code"] == 0, out
    method, path, _q, authz = prom.seen[-1]
    assert path == "/api/datasources/proxy/uid/grafuid/api/v1/query"
    assert authz and authz.startswith("Basic ")


def test_the_source_s_own_refusal_comes_back_in_its_words(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    out = _run(TT.run_telemetry({"action": "query", "promql": "bad("}, owner="ada"))
    assert out["exit_code"] == 1
    assert "R430 said: parse error: unexpected end of input (bad_data)" in out["error"]
    prom.need = "Bearer other"
    out = _run(TT.run_telemetry({"action": "query", "promql": "up"}, owner="ada"))
    assert "refused the sign-in (HTTP 401)" in out["error"]


def test_only_the_read_paths_are_ever_asked_whatever_the_promql_says(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    for promql in ["up", "../admin/tsdb/delete_series", "x?match[]=up"]:
        _run(TT.run_telemetry({"action": "query", "promql": promql}, owner="ada"))
    _run(TT.run_telemetry("alerts", owner="ada"))
    _run(TT.run_telemetry("targets", owner="ada"))
    assert prom.seen and {m for m, *_ in prom.seen} == {"GET"}
    assert {p for _m, p, *_ in prom.seen} <= set(T.READ_PATHS.values())


def test_more_than_one_source_must_be_named_and_an_off_one_is_not_asked(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    T.save_source({"name": "Lab", "url": prom.url})
    out = _run(TT.run_telemetry("alerts", owner="ada"))
    assert out["exit_code"] == 1 and "“Lab”" in out["error"] and "“R430”" in out["error"]
    assert _run(TT.run_telemetry({"action": "alerts", "source": "lab"}, owner="ada"))["exit_code"] == 0
    lab = next(s for s in T.list_sources() if s["name"] == "Lab")
    T.save_source({"enabled": False}, lab["id"])
    assert "R430" in _run(TT.run_telemetry("alerts", owner="ada"))["output"]
    listing = _run(TT.run_telemetry("sources", owner="ada"))["output"]
    assert "“R430”" in listing and "“Lab”" not in listing


def test_a_person_without_the_grant_is_refused(world, prom, may):
    T.save_source({"name": "R430", "url": prom.url})
    out = _run(TT.run_telemetry("alerts", owner="bob"))
    assert out["exit_code"] == 1 and "Read telemetry" in out["error"]
    assert prom.seen == []


def test_bad_arguments_are_refused_before_anything_is_asked():
    for content, words in [
        ({"action": "delete"}, "not a `telemetry` action"),
        ({"action": "query"}, "needs “promql”"),
        ({"action": "range", "promql": "x", "minutes": 0}, "between 1 and"),
        ({"action": "range", "promql": "x", "step": 1}, "at least"),
        ({"action": "query", "promql": "x" * (T.MAX_QUERY_CHARS + 1)}, "longer than"),
        ("{not json", "JSON object"),
    ]:
        args, problem = TT.parse_args(content)
        assert problem and words in problem, (content, problem)
    assert TT.parse_args("query up == 0")[0] == {"action": "query", "promql": "up == 0"}
    assert TT.parse_args("")[0] == {"action": "sources"}


# ── who may read ─────────────────────────────────────────────────────────────

def test_the_grant_is_resolved_the_one_way_every_privilege_is(monkeypatch):
    import src.auth_manager_access as ama

    class Auth:
        is_configured = True

        def get_privileges(self, name):
            return {"ada": {"can_query_telemetry": True}, "bob": {}}.get(name, {})

    monkeypatch.setattr(ama, "shared_auth_manager", lambda: Auth())
    assert T.may_query("ada") is True
    assert T.may_query("bob") is False
    assert T.may_query(None) is False
    from core.auth import DEFAULT_PRIVILEGES
    assert DEFAULT_PRIVILEGES["can_query_telemetry"] is False


def test_the_tool_is_withheld_where_nothing_is_linked_or_the_person_may_not(world, may):
    assert TT.unavailable_reason("ada") and "No telemetry source" in TT.unavailable_reason("ada")
    T.save_source({"name": "R430", "url": "http://127.0.0.1:9"})
    assert TT.unavailable_reason("ada") is None
    assert "may not read" in TT.unavailable_reason("bob")


# ── the routes ───────────────────────────────────────────────────────────────

@pytest.fixture()
def client(world, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.telemetry_routes as R

    def admin_only(request):
        if request.headers.get("x-user") != "root":
            raise HTTPException(403, "Admin only")
    monkeypatch.setattr(R, "require_admin", admin_only)
    app = FastAPI()
    app.include_router(R.setup_telemetry_routes())
    return TestClient(app)


def test_an_admin_links_tests_edits_and_unlinks_a_source_and_nobody_else_can(client, prom):
    root = {"x-user": "root"}
    for method, path in [("GET", "/api/telemetry/sources"), ("POST", "/api/telemetry/sources"),
                         ("PATCH", "/api/telemetry/sources/x"), ("DELETE", "/api/telemetry/sources/x"),
                         ("POST", "/api/telemetry/sources/x/test")]:
        assert client.request(method, path, headers={"x-user": "bob"}, json={}).status_code == 403
    r = client.post("/api/telemetry/sources", headers=root,
                    json={"name": "R430", "url": prom.url, "auth": "bearer", "secret": "tok"})
    assert r.status_code == 200, r.text
    sid = r.json()["source"]["id"]
    listed = client.get("/api/telemetry/sources", headers=root).json()
    assert listed["sources"][0]["has_secret"] is True and "tok" not in json.dumps(listed)
    prom.need = "Bearer tok"
    said = client.post(f"/api/telemetry/sources/{sid}/test", headers=root).json()["sentence"]
    assert said == "R430 answered: version 3.1.0."
    bad = client.post("/api/telemetry/sources", headers=root, json={"name": "x", "url": "nope"})
    assert bad.status_code == 400 and "http://" in bad.json()["detail"]
    assert client.patch(f"/api/telemetry/sources/{sid}", headers=root,
                        json={"enabled": False}).json()["source"]["enabled"] is False
    assert client.delete(f"/api/telemetry/sources/{sid}", headers=root).status_code == 200
    assert client.delete(f"/api/telemetry/sources/{sid}", headers=root).status_code == 404


# ── it is registered everywhere a tool must be ───────────────────────────────

def test_the_tool_is_wired_through_every_surface():
    from src.agent_tools import TOOL_HANDLERS, TOOL_TAGS
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    from src.tool_index import BUILTIN_TOOL_DESCRIPTIONS
    from src.tool_capabilities import _ACTION_CAPABILITIES, ToolEffect
    from src.tool_security import PLAN_MODE_READONLY_TOOLS
    import src.agent_loop as loop
    assert "telemetry" in TOOL_HANDLERS and "telemetry" in TOOL_TAGS
    schema = next(s for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "telemetry")
    assert schema["function"]["parameters"]["properties"]["action"]["enum"] == list(TT.ACTIONS)
    assert "telemetry" in BUILTIN_TOOL_DESCRIPTIONS and "telemetry" in loop.TOOL_SECTIONS
    assert set(_ACTION_CAPABILITIES["telemetry"]) == set(TT.ACTIONS)
    assert "telemetry" in PLAN_MODE_READONLY_TOOLS
    for action in TT.ACTIONS:
        caps = _ACTION_CAPABILITIES["telemetry"][action]
        assert not ({ToolEffect.WRITE_PRIVATE, ToolEffect.EXTERNAL_SIDE_EFFECT,
                     ToolEffect.DESTRUCTIVE, ToolEffect.EXECUTE_CODE} & set(caps.effects))


def test_settings_has_a_telemetry_panel_its_module_draws():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "static/index.html").read_text(encoding="utf-8")
    js = (root / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    registry = (root / "static/js/settings/registry.js").read_text(encoding="utf-8")
    settings_js = (root / "static/js/settings.js").read_text(encoding="utf-8")
    assert 'data-settings-panel="telemetry"' in html and "id: 'telemetry'" in registry
    assert "import('./telemetrySettings.js')" in settings_js
    for path in ("'/api/telemetry/sources'", "`/api/telemetry/sources/${encodeURIComponent(source.id)}/test`"):
        assert path in js
    import re
    for el_id in set(re.findall(r"\$\('([a-z-]+)'\)", js)):
        assert f'id="{el_id}"' in html, el_id
