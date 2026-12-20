# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2620` — the agent reads every common exporter's devices, not only hosts
(phase 6 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*,
then *"realistically we need to be as intensively inclusive to it all as we
can be"*.

**Measured before this file:** `health` read node_exporter and
windows_exporter only. A UPS on battery, a switch port down, a failed PSU on
an iDRAC or a stopped Proxmox guest sat in the store, and "how is everything"
said nothing about them unless the model guessed the MIB's names in PromQL.

Driven: the real tool, route and `src/telemetry_kinds.py` against a fake
Prometheus API on loopback that answers each canned question by a piece of its
PromQL. The PromQL itself was checked against a live Prometheus 3.17.0 with
`promtool check rules` and a fixture exporter for every kind.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_kinds as K
from src import telemetry_sources as T
from src.agent_tools import telemetry_tools as TT

ROOT = Path(__file__).resolve().parents[1]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _vec(*rows):
    return {"resultType": "vector",
            "result": [{"metric": m, "value": [0, str(v)]} for m, v in rows]}


APC = {"instance": "apc"}
EATON = {"instance": "eaton"}
SW = {"instance": "s4048"}
PVE = {"instance": "pve1"}
TG = {"host": "tg1"}

# A piece of each question -> its answer. Detect queries are `count by (…) (…)`.
ANSWERS = {
    "count by (instance) (upsAdvBatteryCapacity": _vec((APC, 1), (EATON, 1)),
    "upsBasicOutputStatus{upsBasicOutputStatus=\"onBattery\"}": _vec((APC, 1), (EATON, 0)),
    "upsBasicBatteryStatus{": _vec((APC, 0), (EATON, 0)),
    "min by (instance) (upsAdvBatteryCapacity": _vec((APC, 41), (EATON, 100)),
    "upsAdvBatteryRunTimeRemaining_seconds": _vec((APC, 6), (EATON, 55)),
    "upsAdvOutputLoad": _vec((APC, 35), (EATON, 20)),
    "count by (instance) (ifOperStatus)": _vec(({"instance": "a-core"}, 1), (SW, 1)),
    "ifOperStatus == 2": _vec((SW, 1)),
    "ifInErrors": _vec((SW, 0)),
    "sysUpTime": _vec((SW, 9e6)),
    "count by (instance) (pve_node_info)": _vec((PVE, 1)),
    'pve_up{id=~"(qemu|lxc)/.*"} == 1': _vec((PVE, 7)),
    "pve_onboot_status == 1": _vec((PVE, 2)),
    "pve_disk_usage_bytes": _vec((PVE, 40)),
    "count by (host) (mem_used_percent)": _vec((TG, 1)),
    "max by (host) (mem_used_percent)": _vec((TG, 93)),
}


class _Prom:
    def __init__(self, answers):
        self.queries = []
        prom = self

        class Hd(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}.get("query", "")
                prom.queries.append(query)
                for piece, data in answers.items():
                    if piece in query:
                        return self._send({"status": "success", "data": data})
                return self._send({"status": "success", "data": {"resultType": "vector", "result": []}})

            def _send(self, body):
                raw = json.dumps(body).encode()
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
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetrySource.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_fernet", None)
    monkeypatch.setattr(T, "receive_on", lambda: False)
    monkeypatch.setattr(T, "may_query", lambda owner: owner == "ada")


def _with(answers, fn):
    prom = _Prom(answers)
    try:
        T.save_source({"name": "Rack", "url": prom.url})
        return fn(), prom.queries
    finally:
        prom.close()


# ── the catalogue itself ─────────────────────────────────────────────────────

def test_the_kinds_cover_the_industry_exporters_the_owner_runs_and_more():
    ids = set(K.KIND_IDS)
    for kind in ("network", "ups", "bmc_ipmi", "bmc_redfish", "proxmox", "probe", "containers",
                 "kubernetes", "postgres", "mysql", "redis", "mongodb", "elasticsearch", "web",
                 "gpu_nvidia", "gpu_amd", "disks", "telegraf_host", "otel_host"):
        assert kind in ids, kind
    assert len(ids) == len(K.KINDS), "kind ids are unique"


def test_every_reading_is_aggregated_by_its_kinds_device_label_and_says_its_bound():
    for k in K.KINDS:
        keys = [r.key for r in k.readings]
        assert len(keys) == len(set(keys)), k.id
        for r in k.readings:
            assert f"by ({k.who})" in r.promql, (k.id, r.key)
            if r.flag:
                assert r.flag[0] in ("gt", "lt", "eq"), (k.id, r.key)
                assert r.says, (k.id, r.key)
            if r.unit == "bool":
                assert r.flag and r.flag[0] == "eq", (k.id, r.key)


# ── what the model reads ─────────────────────────────────────────────────────

def test_a_ups_on_battery_is_first_with_its_charge_and_runtime(world):
    (out, _q) = _with(ANSWERS, lambda: _run(TT.run_telemetry({"action": "devices"}, owner="ada")))
    assert out["exit_code"] == 0, out
    lines = [l for l in out["output"].splitlines() if l.startswith("- ")]
    apc = next(l for l in lines if l.startswith("- apc "))
    assert "Attention: on battery; battery at 41%; 6 min of runtime left" in apc
    assert "battery charge 41%" in apc and "load 35%" in apc
    # A yes/no reading speaks only when it needs attention.
    eaton = next(l for l in lines if l.startswith("- eaton "))
    assert "on battery" not in eaton and "Attention" not in eaton
    assert lines.index(apc) < lines.index(eaton)
    # Problem devices first, whatever their kind.
    flags = ["Attention" in l for l in lines]
    assert flags == sorted(flags, reverse=True), lines


def test_a_port_down_and_guests_that_should_be_running_are_named(world):
    (out, _q) = _with(ANSWERS, lambda: _run(TT.run_telemetry({"action": "devices"}, owner="ada")))
    text = out["output"]
    sw = next(l for l in text.splitlines() if l.startswith("- s4048 "))
    assert "1 port enabled but down" in sw and "up for 104d" in sw
    pve = next(l for l in text.splitlines() if l.startswith("- pve1 "))
    assert "guests running 7" in pve and "2 guests set to start at boot stopped" in pve


def test_a_host_reporting_through_telegraf_is_named_by_its_host_label(world):
    (out, _q) = _with(ANSWERS, lambda: _run(TT.run_telemetry(
        {"action": "devices", "kind": "telegraf_host"}, owner="ada")))
    assert "- tg1 (Hosts reporting through Telegraf): memory used 93%. Attention: memory 93%" in out["output"]
    assert "apc" not in out["output"]


def test_a_kind_the_source_does_not_carry_is_never_asked_about(world):
    (_out, queries) = _with(ANSWERS, lambda: _run(TT.run_telemetry({"action": "devices"}, owner="ada")))
    asked = " ".join(queries)
    assert "count by (instance) (ipmi_up)" in asked          # detected: absent
    assert "ipmi_temperature_celsius" not in asked           # so its readings are not asked
    assert "upsAdvOutputLoad" in asked                       # a present kind is read


def test_kinds_says_what_each_source_carries(world):
    (out, _q) = _with(ANSWERS, lambda: _run(TT.run_telemetry({"action": "kinds"}, owner="ada")))
    text = out["output"]
    assert "- ups: UPS" in text and "2 devices" in text and "- proxmox: Proxmox VE, 1 devices" in text
    assert "bmc_ipmi" not in text


def test_health_ends_with_the_devices_that_need_attention(world):
    (out, _q) = _with(ANSWERS, lambda: _run(TT.run_telemetry({"action": "health"}, owner="ada")))
    text = out["output"]
    assert "Devices needing attention:" in text
    tail = text.split("Devices needing attention:", 1)[1]
    assert "- apc " in tail and "- pve1 " in tail and "- eaton " not in tail


def test_an_unknown_kind_is_refused_with_the_list(world):
    out = _run(TT.run_telemetry({"action": "devices", "kind": "toaster"}, owner="ada"))
    assert out["exit_code"] == 1 and "ups" in out["error"] and "proxmox" in out["error"]


def test_nothing_carried_says_which_exporters_it_looked_for():
    assert "SNMP, UPS, IPMI, Redfish, Proxmox" in K.devices_text([], 0)


def test_readings_are_worded_for_their_units():
    assert K.show(7200, "s") == "2h" and K.show(2, "state") == "critical"
    assert K.show(6, "min") == "6 min" and K.show(41.2, "%") == "41%"
    d = K.Device("bmc_redfish", "Server BMC", "idrac", {"health": 1, "powered_off": 0, "parts_bad": 0})
    assert K.line_for(d) == "system health warning"


# ── what a person sees ───────────────────────────────────────────────────────

def test_the_health_route_carries_the_devices_and_the_card_draws_them(world, monkeypatch):
    import src.auth_helpers as AH
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.telemetry_routes as R
    from src import telemetry_alerts as A
    monkeypatch.setattr(AH, "get_current_user", lambda request: "ada")
    A._firing.clear()
    app = FastAPI()
    app.include_router(R.setup_telemetry_routes())
    (r, _q) = _with(ANSWERS, lambda: TestClient(app).get("/api/telemetry/health"))
    assert r.status_code == 200, r.text
    devices = r.json()["devices"]
    apc = next(d for d in devices if d["name"] == "apc")
    assert apc["kind"] == "ups" and "on battery" in apc["attention"]
    assert apc["line"] == "battery charge 41%, runtime left 6 min, load 35%"
    js = (ROOT / "static" / "js" / "telemetrySettings.js").read_text(encoding="utf-8")
    assert "d.devices" in js and "telemetry-kind-title" in js and "v.line" in js


def test_the_model_is_told_about_devices_and_kinds():
    from src import tool_schemas
    schema = next(s for s in tool_schemas.FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "telemetry")
    params = schema["function"]["parameters"]["properties"]
    assert {"devices", "kinds"} <= set(params["action"]["enum"]) and "kind" in params
    from src.tool_capabilities import ToolEffect, capabilities_for_action
    for action in ("devices", "kinds"):
        caps = capabilities_for_action("telemetry", json.dumps({"action": action}))
        assert ToolEffect.BROKERED_NETWORK_READ in caps.effects, (action, caps)
