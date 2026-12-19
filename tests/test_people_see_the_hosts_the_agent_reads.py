# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2599` — a person sees every host's health, from the same numbers the
agent reads, and a dashboard can draw them (phase 5 of the telemetry plan).

The owner, 2026-12-19, on the plan: *"Concur with 2. Because then,
optionally (later), we can also build a dashboard specifically for the user.
The Agent can ingest the raw data, while the user can ingest visual data."*

**Measured before this file:** the host readings existed only as the text the
agent read; no route answered them as data and no page showed them.

Driven: the real route over HTTP against a fake Prometheus, with the real
health assembler and the watcher's real state.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_alerts as A
from src import telemetry_sources as T

ROOT = Path(__file__).resolve().parents[1]


def _vec(*rows):
    return {"resultType": "vector", "result": [{"metric": m, "value": [0, str(v)]} for m, v in rows]}


class _Prom:
    def __init__(self, cpu):
        prom = self
        self.cpu = cpu

        class Hd(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}.get("query", "")
                if q == "up":
                    data = _vec(({"instance": "nas:9100", "job": "node"}, 1),
                                ({"instance": "r630b:9100", "job": "node"}, 0))
                elif "node_cpu_seconds_total" in q and "node_load5" not in q:
                    data = _vec(({"instance": "nas:9100"}, prom.cpu))
                else:
                    data = {"resultType": "vector", "result": []}
                raw = json.dumps({"status": "success", "data": data}).encode()
                self.send_response(200)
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
def client(tmp_path, monkeypatch):
    import core.database as cdb
    import src.auth_helpers as AH
    import src.secret_storage as ss
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    import routes.telemetry_routes as R
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetrySource.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_fernet", None)
    monkeypatch.setattr(T, "receive_on", lambda: False)
    monkeypatch.setattr(T, "may_query", lambda owner: owner == "ada")
    monkeypatch.setattr(AH, "get_current_user", lambda request: request.headers.get("x-user"))
    A._firing.clear()
    app = FastAPI()

    @app.middleware("http")
    async def auth(request: Request, call_next):
        if request.headers.get("authorization"):
            request.state.api_token = True
        return await call_next(request)
    app.include_router(R.setup_telemetry_routes())
    yield TestClient(app)
    A._firing.clear()


def test_a_person_with_the_grant_reads_every_host_as_data_problems_first(client):
    prom = _Prom(cpu=97.0)
    try:
        T.save_source({"name": "R430", "url": prom.url})
        A._firing["x"] = {"f1": A._alert({"id": "x", "name": "R430"},
                                         {"alertname": "HighCPU", "severity": "warning",
                                          "instance": "nas:9100"}, {}, None)}
        r = client.get("/api/telemetry/health", headers={"x-user": "ada"})
    finally:
        prom.close()
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["source"]["name"] == "R430" and d["sources"] == [{"id": d["source"]["id"], "name": "R430"}]
    assert [h["instance"] for h in d["hosts"]] == ["r630b:9100", "nas:9100"]
    down, nas = d["hosts"]
    assert down["up"] is False and down["attention"] == ["down"] and down["alerts"] == []
    assert nas["readings"]["cpu"] == 97.0 and nas["attention"] == ["CPU 97%"]
    assert [a["alertname"] for a in nas["alerts"]] == ["HighCPU"]
    assert d["thresholds"]["cpu"] == 90.0


def test_without_the_grant_a_token_or_a_source_it_is_said_why(client):
    assert client.get("/api/telemetry/health", headers={"x-user": "bob"}).status_code == 403
    r = client.get("/api/telemetry/health", headers={"x-user": "ada", "authorization": "Bearer pan_x"})
    assert r.status_code == 403 and "signed-in person" in r.json()["detail"]
    r = client.get("/api/telemetry/health", headers={"x-user": "ada"})
    assert r.status_code == 400 and "No telemetry source" in r.json()["detail"]


def test_with_several_sources_it_opens_on_the_first_and_reads_the_one_named(client):
    one, two = _Prom(cpu=10.0), _Prom(cpu=50.0)
    try:
        T.save_source({"name": "A lab", "url": one.url})
        T.save_source({"name": "B prod", "url": two.url})
        first = client.get("/api/telemetry/health", headers={"x-user": "ada"}).json()
        named = client.get("/api/telemetry/health?source=B%20prod", headers={"x-user": "ada"}).json()
    finally:
        one.close()
        two.close()
    assert first["source"]["name"] == "A lab" and first["hosts"][1]["readings"]["cpu"] == 10.0
    assert named["source"]["name"] == "B prod" and named["hosts"][1]["readings"]["cpu"] == 50.0


def test_the_hosts_card_is_drawn_from_the_route():
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    for el in ("telemetry-hosts-source", "telemetry-hosts-refresh", "telemetry-hosts-summary",
               "telemetry-hosts"):
        assert f'id="{el}"' in html, el
    assert "`/api/telemetry/health${q}`" in js
