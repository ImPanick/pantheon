# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2596` — the agent reads every host's health, and what is unusual now,
without writing PromQL (phase 2 of the telemetry plan).

The owner wanted *"a real actionable 'hows my network/servers etc'
capability"*. Phase 1 (`B2595`) gave the model PromQL; a small local model
writes poor PromQL and reads raw series badly, so `health` and `anomalies`
ask a fixed set of node_exporter and windows_exporter questions and hand back
facts.

**Measured before this file:** `telemetry` had no `health` or `anomalies`
action; "how are my servers?" needed the model to write and read PromQL.

Driven: the real tool and `src/telemetry_health.py` against a fake Prometheus
API on loopback that answers each canned question by its PromQL.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_health as H
from src import telemetry_sources as T
from src.agent_tools import telemetry_tools as TT


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _vec(*rows):
    return {"resultType": "vector",
            "result": [{"metric": m, "value": [0, str(v)]} for m, v in rows]}


R430 = {"instance": "r430:9100", "job": "node"}
NAS = {"instance": "nas:9100", "job": "node"}
WIN = {"instance": "cybertooth:9182", "job": "windows"}

# What each canned question answers, by a piece of its PromQL.
ANSWERS = {
    'node_cpu_seconds_total{mode="idle"}[5m])))': _vec((R430, 12.0), (NAS, 95.5)),
    "windows_cpu_time_total": _vec((WIN, 40.0)),
    "node_memory_MemAvailable_bytes": _vec((R430, 61.0), (NAS, 30.0)),
    "windows_memory_physical_free_bytes": _vec((WIN, 70.0)),
    # The fullest disk is the reading, wherever it comes in the answer.
    "100 * (1 - node_filesystem_avail_bytes": _vec(({**R430, "mountpoint": "/"}, 40.0),
                                                   ({**NAS, "mountpoint": "/"}, 20.0),
                                                   ({**NAS, "mountpoint": "/tank"}, 91.0)),
    "predict_linear": _vec(({**NAS, "mountpoint": "/tank"}, -1e9)),
    "node_load5": _vec((R430, 0.4), (NAS, 2.1)),
    "receive_errs_total": _vec((R430, 0.0), (NAS, 0.0)),
    "receive_drop_total": _vec((R430, 0.0), (NAS, 0.0)),
    "node_hwmon_temp_celsius": _vec((R430, 54.0)),
    "node_boot_time_seconds": _vec((R430, 12 * 86400)),
}
UP = _vec((R430, 1), (NAS, 1), (WIN, 1), ({"instance": "r630b:9100", "job": "node"}, 0))


class _Prom:
    def __init__(self, answers, matrix=None):
        self.queries = []
        prom = self

        class Hd(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(parts.query).items()}
                query = q.get("query", "")
                prom.queries.append((parts.path, query, q))
                if parts.path == "/api/v1/query":
                    if query == "up":
                        return self._send(200, {"status": "success", "data": UP})
                    for piece, data in answers.items():
                        if piece in query:
                            return self._send(200, {"status": "success", "data": data})
                    return self._send(200, {"status": "success",
                                            "data": {"resultType": "vector", "result": []}})
                if parts.path == "/api/v1/query_range":
                    return self._send(200, {"status": "success",
                                            "data": (matrix or (lambda q: {"resultType": "matrix", "result": []}))(q)})
                return self._send(404, {"status": "error", "error": "not found"})

            def _send(self, code, body):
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
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetrySource.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_fernet", None)
    monkeypatch.setattr(T, "may_query", lambda owner: owner == "ada")


def _matrix_with_a_spike(q):
    """168 hourly windows of CPU near 20% for r430 and near 50% for nas; the
    r430's newest window is 85%. Every other reading answers nothing."""
    if "node_cpu_seconds_total" not in q["query"] or "node_load5" in q["query"]:
        return {"resultType": "matrix", "result": []}
    start, end, step = float(q["start"]), float(q["end"]), int(q["step"])
    ts = [start + i * step for i in range(int((end - start) // step) + 1)]
    r430 = [[t, str(20 + (i % 5))] for i, t in enumerate(ts)]
    r430[-1][1] = "85"
    nas = [[t, str(50 + (i % 3))] for i, t in enumerate(ts)]
    return {"resultType": "matrix", "result": [
        {"metric": {"instance": "r430:9100"}, "values": r430},
        {"metric": {"instance": "nas:9100"}, "values": nas}]}


def test_health_puts_down_and_struggling_hosts_first_with_their_reasons(world):
    prom = _Prom(ANSWERS)
    try:
        T.save_source({"name": "R430", "url": prom.url})
        out = _run(TT.run_telemetry({"action": "health"}, owner="ada"))
    finally:
        prom.close()
    assert out["exit_code"] == 0, out
    text = out["output"]
    assert "4 hosts, 1 down, 2 needing attention" in text
    lines = [l for l in text.splitlines() if l.startswith("- ")]
    assert lines[0].startswith("- r630b:9100 [node]: down") and "Attention: down" in lines[0]
    assert lines[1].startswith("- nas:9100")
    for words in ("CPU 96%", "disk /tank 91%", "load 2.10 per core", "/tank fills within a day"):
        assert words in lines[1], (words, lines[1])
    r430 = next(l for l in lines if l.startswith("- r430:9100"))
    assert "CPU 12%" in r430 and "memory 61%" in r430 and "hottest 54°C" in r430
    assert "up 12d" in r430 and "Attention" not in r430
    win = next(l for l in lines if l.startswith("- cybertooth:9182"))
    assert "CPU 40%" in win and "memory 70%" in win


def test_health_narrows_to_a_host_by_part_of_its_name(world):
    prom = _Prom(ANSWERS)
    try:
        T.save_source({"name": "R430", "url": prom.url})
        out = _run(TT.run_telemetry("health nas", owner="ada"))["output"]
    finally:
        prom.close()
    assert "1 hosts" in out and "nas:9100" in out and "r430" not in out


def test_health_says_so_when_nothing_carries_an_instance(world):
    hosts, failed = [], 0
    assert "Is node_exporter or windows_exporter" in H.health_text(hosts, failed)


def test_a_reading_this_install_does_not_export_is_left_out_not_guessed(world):
    prom = _Prom({"node_memory_MemAvailable_bytes": _vec((R430, 61.0))})
    try:
        T.save_source({"name": "R430", "url": prom.url})
        hosts, _failed = _run(H.health(T.pick_source(None)))
    finally:
        prom.close()
    r430 = next(h for h in hosts if h.instance == "r430:9100")
    assert r430.readings == {"mem": 61.0} and r430.fullest is None
    assert r430.as_dict()["readings"] == {"mem": 61.0}


def test_anomalies_name_the_window_that_stands_out_against_the_days_before(world):
    prom = _Prom({}, matrix=_matrix_with_a_spike)
    try:
        T.save_source({"name": "R430", "url": prom.url})
        out = _run(TT.run_telemetry({"action": "anomalies", "minutes": 60, "days": 7}, owner="ada"))
    finally:
        prom.close()
    assert out["exit_code"] == 0, out
    text = out["output"]
    assert "1 of 2 readings stand out over the last 60 minutes, against the last 7 days" in text
    line = next(l for l in text.splitlines() if l.startswith("- "))
    assert line.startswith("- r430:9100 CPU busy: 85% now, usually 22%") and "spreads above" in line
    assert "yesterday" in line and "a week ago" in line
    paths = {p for p, *_ in prom.queries}
    assert paths == {"/api/v1/query_range"}
    q = prom.queries[0][2]
    assert int(q["step"]) == 3600 and "avg_over_time" in q["query"]
    assert 7 * 86400 - 1 <= float(q["end"]) - float(q["start"]) <= 7 * 86400 + 1


def test_anomalies_say_nothing_is_unusual_when_nothing_is(world):
    def calm(q):
        data = _matrix_with_a_spike(q)
        for r in data["result"]:
            r["values"][-1][1] = r["values"][-2][1]
        return data
    prom = _Prom({}, matrix=calm)
    try:
        T.save_source({"name": "R430", "url": prom.url})
        out = _run(TT.run_telemetry({"action": "anomalies"}, owner="ada"))["output"]
    finally:
        prom.close()
    assert "Nothing unusual: 2 readings over the last 60 minutes" in out


def test_a_short_history_is_not_scored():
    assert H._mad_z(10.0, [1.0] * (H.MIN_BASELINE - 1)) is None
    z, usual = H._mad_z(10.0, [1.0, 2.0] * H.MIN_BASELINE)
    assert usual == 1.5 and z > H.Z_FLAG
    # One wild window in the history does not move what is usual.
    z, usual = H._mad_z(1.0, [1.0, 2.0] * H.MIN_BASELINE + [10_000.0])
    assert usual == 2.0 and abs(z) < H.Z_FLAG


def test_the_new_actions_parse_and_refuse_in_words():
    assert TT.parse_args("health")[0] == {"action": "health"}
    assert TT.parse_args({"action": "health", "host": "r430"})[0] == {"action": "health", "host": "r430"}
    assert TT.parse_args({"action": "anomalies"})[0] == {"action": "anomalies", "minutes": 60, "days": 7}
    assert "between 15 and 360" in TT.parse_args({"action": "anomalies", "minutes": 5})[1]
    assert "between 1 and" in TT.parse_args({"action": "anomalies", "days": 30})[1]


def test_the_new_actions_are_reads_registered_like_the_others():
    from src.tool_capabilities import _ACTION_CAPABILITIES, ToolEffect
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    schema = next(s for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "telemetry")
    assert schema["function"]["parameters"]["properties"]["action"]["enum"] == list(TT.ACTIONS)
    for action in ("health", "anomalies"):
        assert set(_ACTION_CAPABILITIES["telemetry"][action].effects) == {ToolEffect.BROKERED_NETWORK_READ}
