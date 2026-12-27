# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2597` — telemetry pushed at Pantheon is kept in the bundled Prometheus,
and the agent reads it (phase 3 of the telemetry plan).

The owner, 2026-12-19: *"Making Pantheon able to receive prometheus/grafana
telemetry from various endpoints... pointed at pantheon"*, and on the plan,
*"Concur with 2"*: Pantheon in front, a bundled Prometheus behind it.

**Measured before this file:** nothing at `/api/v1/write` or `/v1/metrics`,
no `metrics:write` scope, and no store; a sender had nowhere at Pantheon to
point.

Driven: the real doors in an app whose stand-in auth sets the request state
the real `AuthMiddleware` sets, forwarding to a fake store on loopback that
records every byte and header it is sent; the real source list and tool.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_receive as R
from src import telemetry_sources as T

ROOT = Path(__file__).resolve().parents[1]


class _Store:
    """A fake bundled Prometheus: the two receivers, build info and flags."""

    def __init__(self):
        self.got = []
        store = self

        class Hd(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                store.got.append((self.path, dict(self.headers), self.rfile.read(n)))
                if self.path == "/api/v1/write":
                    self.send_response(204)
                    self.end_headers()
                    return
                self._json(200, {})

            def do_GET(self):
                if self.path.startswith("/api/v1/status/buildinfo"):
                    return self._json(200, {"status": "success", "data": {"version": "3.17.0"}})
                if self.path.startswith("/api/v1/status/flags"):
                    return self._json(200, {"status": "success", "data": {
                        "storage.tsdb.retention.time": "15d", "storage.tsdb.retention.size": "10GB"}})
                if self.path.startswith("/api/v1/query"):
                    return self._json(200, {"status": "success", "data": {"resultType": "vector", "result": [
                        {"metric": {"__name__": "up", "instance": "nas:9100"}, "value": [1, "1"]}]}})
                return self._json(404, {"status": "error", "error": "not found"})

            def _json(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Hd)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def store(monkeypatch):
    s = _Store()
    monkeypatch.setenv("PANTHEON_TELEMETRY_STORE", s.url)
    yield s
    s.close()


@pytest.fixture()
def receiving(monkeypatch):
    on = {"v": True}
    monkeypatch.setattr(T, "receive_on", lambda: on["v"])
    R._senders.clear()
    yield on
    R._senders.clear()


@pytest.fixture()
def client(receiving):
    """The real doors behind a stand-in for `AuthMiddleware`: a bearer of
    `tok-<scopes>` is an API token with those scopes, as the real one sets."""
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from routes.telemetry_ingest_routes import setup_telemetry_ingest_routes
    app = FastAPI()

    @app.middleware("http")
    async def auth(request: Request, call_next):
        bearer = request.headers.get("authorization", "")
        if bearer.startswith("Bearer tok-"):
            request.state.api_token = True
            request.state.api_token_id = "t1"
            request.state.api_token_scopes = bearer[len("Bearer tok-"):].split("+")
        elif bearer.startswith("Bearer session-"):
            # A signed-in person whose state somehow carries the scope: still
            # not a sender.
            request.state.api_token_scopes = bearer[len("Bearer session-"):].split("+")
        return await call_next(request)
    app.include_router(setup_telemetry_ingest_routes())
    return TestClient(app)


WRITE_HEADERS = {"Authorization": "Bearer tok-metrics:write", "Content-Type": "application/x-protobuf",
                 "Content-Encoding": "snappy", "X-Prometheus-Remote-Write-Version": "0.1.0"}
BODY = bytes(range(256)) * 4


def test_a_remote_write_reaches_the_store_byte_for_byte(client, store):
    r = client.post("/api/v1/write", content=BODY, headers=WRITE_HEADERS)
    assert r.status_code == 204, r.text
    path, headers, body = store.got[-1]
    assert path == "/api/v1/write" and body == BODY
    lower = {k.lower(): v for k, v in headers.items()}
    assert lower["content-encoding"] == "snappy" and lower["content-type"] == "application/x-protobuf"
    assert lower["x-prometheus-remote-write-version"] == "0.1.0"
    assert "authorization" not in lower, "the sender's Pantheon token went on to the store"


def test_otlp_goes_to_the_store_s_otlp_receiver(client, store):
    r = client.post("/v1/metrics", content=b"\x0a\x00",
                    headers={"Authorization": "Bearer tok-metrics:write",
                             "Content-Type": "application/x-protobuf"})
    assert r.status_code == 200, r.text
    assert store.got[-1][0] == "/api/v1/otlp/v1/metrics" and store.got[-1][2] == b"\x0a\x00"


def test_off_the_doors_do_not_exist_and_nothing_reaches_the_store(client, store, receiving):
    receiving["v"] = False
    for door in ("/api/v1/write", "/v1/metrics"):
        r = client.post(door, content=BODY, headers=WRITE_HEADERS)
        assert r.status_code == 404 and "Settings → Telemetry" in r.text
    assert store.got == []


def test_only_a_token_with_metrics_write_may_push(client, store):
    assert client.post("/api/v1/write", content=BODY).status_code == 403
    r = client.post("/api/v1/write", content=BODY, headers={"Authorization": "Bearer session-metrics:write"})
    assert r.status_code == 403 and "API token" in r.text
    r = client.post("/api/v1/write", content=BODY, headers={"Authorization": "Bearer tok-metrics:read+chat"})
    assert r.status_code == 403 and "metrics:write" in r.text
    assert store.got == []


def test_a_push_over_the_limit_is_refused_before_it_is_read(client, store, monkeypatch):
    monkeypatch.setattr(R, "MAX_BODY_BYTES", 100)

    async def never(*a, **k):
        raise AssertionError("the body was read and forwarded")
    monkeypatch.setattr(R, "forward", never)
    r = client.post("/api/v1/write", content=BODY, headers=WRITE_HEADERS)
    assert r.status_code == 413 and store.got == []


def test_a_push_that_names_no_length_is_read_no_further_than_the_limit(client, store, monkeypatch):
    monkeypatch.setattr(R, "MAX_BODY_BYTES", 3000)
    r = client.post("/api/v1/write", content=iter([b"x" * 1000] * 20), headers=WRITE_HEADERS)
    assert r.status_code == 413 and store.got == []
    fits = client.post("/api/v1/write", content=iter([b"a" * 1000, b"b" * 1000]), headers=WRITE_HEADERS)
    assert fits.status_code == 204 and len(store.got) == 1
    # What was not read is not held: the door stops at the piece over the limit.
    import asyncio

    class Endless:
        read = 0

        async def stream(self):
            while True:
                Endless.read += 1
                yield b"x" * 1000
    with pytest.raises(R.Refused):
        asyncio.run(R.read_body(Endless()))
    assert Endless.read == 4


def test_a_store_that_is_not_running_is_said_so_with_how_to_start_it(client, monkeypatch):
    monkeypatch.setenv("PANTHEON_TELEMETRY_STORE", "http://127.0.0.1:9")
    r = client.post("/api/v1/write", content=BODY, headers=WRITE_HEADERS)
    assert r.status_code == 503 and "--profile telemetry" in r.text


def test_the_receive_card_says_what_answers_what_it_keeps_and_who_pushed(client, store, monkeypatch):
    client.post("/api/v1/write", content=BODY, headers=WRITE_HEADERS)
    monkeypatch.setattr(R, "senders", lambda: [dict(R._senders["t1"], token_id="t1", name="nas")])
    out = asyncio.new_event_loop().run_until_complete(R.status())
    assert out["on"] is True and out["answering"] == "Prometheus 3.17.0"
    assert out["retention"] == {"time": "15d", "size": "10GB"}
    sender = out["senders"][0]
    assert sender["name"] == "nas" and sender["pushes"] == 1 and sender["bytes"] == len(BODY)
    assert sender["status"] == 204 and sender["door"] == "/api/v1/write"


# ── the agent reads it ───────────────────────────────────────────────────────

@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetrySource.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    monkeypatch.setattr(T, "may_query", lambda owner: owner == "ada")


def test_the_received_store_is_a_source_the_agent_reads_and_nobody_edits(world, store, receiving):
    from src.agent_tools import telemetry_tools as TT
    listed = T.list_sources()
    assert listed[0]["id"] == T.BUNDLED_ID and listed[0]["url"] == store.url
    out = asyncio.new_event_loop().run_until_complete(
        TT.run_telemetry({"action": "query", "promql": "up"}, owner="ada"))
    assert out["exit_code"] == 0 and "From “Pantheon (received)”" in out["output"]
    for change, words in ((lambda: T.save_source({"url": "http://x"}, T.BUNDLED_ID), "Receive"),
                          (lambda: T.delete_source(T.BUNDLED_ID), "Receive"),
                          (lambda: T.save_source({"name": "pantheon (received)", "url": "http://x"}),
                           "bundled store's name")):
        with pytest.raises(T.TelemetryError) as e:
            change()
        assert words in str(e.value)
    receiving["v"] = False
    assert T.list_sources() == [] and T._load(T.BUNDLED_ID) is None


# ── the switch, the scope, the store and the card ────────────────────────────

def test_the_switch_ships_off_and_takes_only_true_or_false():
    from src.settings import DEFAULT_SETTINGS
    from src.tool_capabilities import _SETTING_SWITCHES
    assert DEFAULT_SETTINGS["telemetry_receive"] is False
    assert "telemetry_receive" in _SETTING_SWITCHES
    src = (ROOT / "routes/auth_routes.py").read_text(encoding="utf-8")
    assert 'if key == "telemetry_receive" and not isinstance(val, bool):' in src


def test_metrics_write_is_a_scope_of_its_own_with_a_sender_profile():
    from routes.api_token_routes import ALLOWED_SCOPES, TOKEN_PROFILES, _normalize_scopes
    assert "metrics:write" in ALLOWED_SCOPES
    assert _normalize_scopes(None, "telemetry_sender") == ["metrics:write"]


def test_a_sender_pushing_is_not_a_person_at_the_page():
    from src.interactive_gate import should_track_interactive_request
    assert should_track_interactive_request("/api/v1/write", "POST") is False
    assert should_track_interactive_request("/v1/metrics", "POST") is False


def test_the_store_ships_in_every_compose_file_off_internal_and_receiving():
    import yaml
    seen = []
    for name in ("docker-compose.yml", "docker-compose.gpu-amd.yml", "docker-compose.gpu-nvidia.yml"):
        doc = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
        svc = doc["services"]["prometheus"]
        assert svc["profiles"] == ["telemetry"], name
        assert "ports" not in svc, f"{name}: the store is reached only through Pantheon"
        assert "--web.enable-remote-write-receiver" in svc["command"]
        assert "--web.enable-otlp-receiver" in svc["command"]
        assert "telemetry-data" in doc["volumes"]
        seen.append(svc)
    assert seen[0] == seen[1] == seen[2]
    config = yaml.safe_load((ROOT / "docker/prometheus/prometheus.yml").read_text(encoding="utf-8"))
    targets = [t for job in config["scrape_configs"] for sc in job.get("static_configs", [])
               for t in sc["targets"]]
    assert targets == ["localhost:9090"], "a fresh store scrapes nothing but itself"
    # `B2621`: the device jobs read only the lists Pantheon writes, which are
    # empty until an admin adds a device.
    for job in config["scrape_configs"]:
        if "static_configs" not in job:
            assert set(job) >= {"file_sd_configs"} and all(
                f.startswith("/etc/prometheus/targets/") for sd in job["file_sd_configs"] for f in sd["files"]), job


def test_the_receive_card_is_drawn_and_its_snippets_name_the_doors():
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    for el in ("telemetry-receive", "telemetry-receive-status", "telemetry-sender-name",
               "telemetry-sender-make", "telemetry-snippet-kind", "telemetry-snippet", "telemetry-senders"):
        assert f'id="{el}"' in html, el
    assert "'/api/telemetry/receive'" in js and "telemetry_sender" in js
    # `B2622`: the snippets live in the recipe catalogue now.
    recipes = (ROOT / "static/js/telemetryRecipes.js").read_text(encoding="utf-8")
    assert "from './telemetryRecipes.js'" in js
    assert '/api/v1/write"' in recipes and "/v1/metrics" in recipes
