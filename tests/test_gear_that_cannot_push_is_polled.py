# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2621` — gear with nothing to install is polled by the bundled store's
collectors (phase 7 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

**Measured before this file:** a switch, a UPS, a BMC, a Proxmox cluster or a
website reached Pantheon only if the person ran a collector for it and pushed
the result. Nothing in Pantheon could poll a device, and the bundled store
scraped only itself.

Driven: `src/telemetry_targets.py`, the routes, the rendered files and the
shipped compose and store config. The same rendering was run against the real
`snmp_exporter` 0.31.0 (an `snmpd` behind it), `blackbox_exporter` 0.30.0,
`ipmi_exporter` 1.11.1, `prometheus-pve-exporter` 3.12.0 and Prometheus 3.17.0:
each loaded its file, both reloads answered 200, and the agent's `devices`
named the switch and the probes by the names given here.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_sources as T
from src import telemetry_targets as W

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ("docker-compose.yml", "docker-compose.gpu-amd.yml", "docker-compose.gpu-nvidia.yml")
COLLECTORS = ("snmp-exporter", "blackbox-exporter", "ipmi-exporter", "idrac-exporter", "pve-exporter")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture()
def store(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetryTarget.__table__, cdb.TelemetrySource.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_fernet", None)
    monkeypatch.setenv("PANTHEON_TELEMETRY_TARGETS_DIR", str(tmp_path / "targets"))
    return tmp_path


SWITCH = {"kind": "snmp", "name": "S4048 leaf 1", "address": "10.10.0.2", "secret": "ro-community"}
APC = {"kind": "snmp", "name": "APC 3000", "address": "10.10.0.60",
       "options": {"version": "3", "modules": "apcups,system", "security_level": "authPriv",
                   "auth_protocol": "SHA256", "priv_protocol": "AES"},
       "username": "monitor", "secret": "auth-pass", "secret2": "priv-pass"}


# ── what an admin may add ────────────────────────────────────────────────────

@pytest.mark.parametrize("data, says", [
    ({"kind": "snmp", "name": "x", "address": "10.0.0.1"}, "community"),
    ({**APC, "secret2": ""}, "privacy password"),
    ({**APC, "username": ""}, "user name"),
    ({**SWITCH, "options": {"modules": "if_mib,made_up"}}, "made_up"),
    ({**SWITCH, "address": "169.254.169.254"}, "link-local"),
    ({**SWITCH, "address": "127.0.0.1"}, "loopback"),
    ({**SWITCH, "address": "http://10.0.0.1"}, "just the host"),
    ({"kind": "tcp", "name": "x", "address": "10.0.0.1"}, "needs a port"),
    ({"kind": "http", "name": "x", "address": "10.0.0.1"}, "http://"),
    ({"kind": "http", "name": "x", "address": "https://u:p@site.lan/"}, "user name and password"),
    ({"kind": "ipmi", "name": "x", "address": "10.0.0.5", "username": "mon"}, "password"),
    ({"kind": "proxmox", "name": "x", "address": "10.0.0.10:8006", "username": "prometheus",
      "secret": "t", "options": {"token_name": "monitoring"}}, "user@realm"),
    ({"kind": "proxmox", "name": "x", "address": "10.0.0.10:8006", "username": "prometheus@pve",
      "secret": "t", "options": {}}, "token's id"),
    ({"kind": "toaster", "name": "x", "address": "10.0.0.1"}, "kind is one of"),
    ({**SWITCH, "name": 'bad"name'}, "no quotes"),
])
def test_a_device_that_cannot_be_polled_is_refused_with_why(data, says):
    with pytest.raises(W.TargetError) as err:
        W.validate(data)
    assert says in str(err.value), str(err.value)


def test_good_devices_of_every_kind_validate():
    for data in (SWITCH, APC,
                 {"kind": "ping", "name": "p", "address": "10.10.0.1"},
                 {"kind": "http", "name": "h", "address": "https://cyberknox.net/"},
                 {"kind": "tcp", "name": "t", "address": "[fd00::1]:443"},
                 {"kind": "redfish", "name": "r", "address": "idrac-r630a.lan", "username": "mon", "secret": "p"},
                 {"kind": "ipmi", "name": "i", "address": "10.10.0.50", "username": "mon", "secret": "p"},
                 {"kind": "proxmox", "name": "v", "address": "10.10.0.10:8006", "username": "prometheus@pve",
                  "secret": "tok", "options": {"token_name": "monitoring", "verify_tls": False}}):
        clean = W.validate(data)
        assert clean["kind"] == data["kind"]


# ── what the collectors and the store read ───────────────────────────────────

def test_the_files_carry_each_device_to_its_collector_named_as_the_admin_named_it(store):
    for data in (SWITCH, APC,
                 {"kind": "ping", "name": "Gateway", "address": "10.10.0.1"},
                 {"kind": "http", "name": "Site", "address": "https://cyberknox.net/"},
                 {"kind": "ipmi", "name": "R630B BMC", "address": "10.10.0.51", "username": "mon", "secret": "bmc-pass"},
                 {"kind": "redfish", "name": "R630A iDRAC", "address": "10.10.0.50", "username": "mon", "secret": "rf-pass"},
                 {"kind": "proxmox", "name": "PVE", "address": "10.10.0.10:8006", "username": "prometheus@pve",
                  "secret": "pve-token", "options": {"token_name": "monitoring", "verify_tls": False}}):
        W.save_target(data)
    ok, problem = W.write_files()
    assert ok, problem
    d = Path(os.environ["PANTHEON_TELEMETRY_TARGETS_DIR"])
    load = lambda n: yaml.safe_load((d / n).read_text())   # noqa: E731 — every file is YAML (and JSON)
    snmp = load("snmp.json")
    sw = next(g for g in snmp if g["labels"]["pantheon_name"] == "S4048 leaf 1")
    assert sw["targets"] == ["10.10.0.2"] and sw["labels"]["__param_module"] == "if_mib,system"
    auths = load("snmp-auths.yml")["auths"]
    assert auths[sw["labels"]["__param_auth"]] == {"version": 2, "community": "ro-community"}
    apc = next(g for g in snmp if g["labels"]["pantheon_name"] == "APC 3000")
    assert apc["labels"]["__param_module"] == "apcups,system"
    assert auths[apc["labels"]["__param_auth"]] == {
        "version": 3, "username": "monitor", "security_level": "authPriv", "password": "auth-pass",
        "auth_protocol": "SHA256", "priv_password": "priv-pass", "priv_protocol": "AES"}
    probes = {g["labels"]["pantheon_name"]: g["labels"]["__param_module"] for g in load("blackbox.json")}
    assert probes == {"Gateway": "icmp", "Site": "http_2xx"}
    ipmi = load("ipmi.json")[0]
    module = load("ipmi.yml")["modules"][ipmi["labels"]["__param_module"]]
    assert module["user"] == "mon" and module["pass"] == "bmc-pass" and module["privilege"] == "user"
    assert load("idrac.yml")["hosts"] == {"10.10.0.50": {"username": "mon", "password": "rf-pass"}}
    pve = load("proxmox.json")[0]
    assert load("pve.yml")[pve["labels"]["__param_module"]] == {
        "user": "prometheus@pve", "token_name": "monitoring", "token_value": "pve-token", "verify_ssl": False}
    # The collectors run as other users; nothing half-written is ever read.
    assert oct((d / "snmp-auths.yml").stat().st_mode & 0o777) == "0o644"
    assert not [p.name for p in d.iterdir() if p.name.endswith(".tmp")]


def test_with_nothing_watched_every_file_exists_and_polls_nothing(store):
    ok, _ = W.write_files()
    assert ok
    d = Path(os.environ["PANTHEON_TELEMETRY_TARGETS_DIR"])
    for name in ("snmp.json", "blackbox.json", "ipmi.json", "redfish.json", "proxmox.json"):
        assert yaml.safe_load((d / name).read_text()) == []
    assert yaml.safe_load((d / "snmp-auths.yml").read_text()) == {"auths": {}}
    assert yaml.safe_load((d / "pve.yml").read_text())     # never empty: the exporter refuses that


def test_a_turned_off_or_removed_device_leaves_the_files(store):
    sw = W.save_target(SWITCH)
    W.save_target({"kind": "ping", "name": "Gateway", "address": "10.10.0.1"})
    W.save_target({"enabled": False}, sw["id"])
    W.write_files()
    d = Path(os.environ["PANTHEON_TELEMETRY_TARGETS_DIR"])
    assert yaml.safe_load((d / "snmp.json").read_text()) == []
    assert yaml.safe_load((d / "snmp-auths.yml").read_text()) == {"auths": {}}
    W.delete_target(next(t["id"] for t in W.list_targets() if t["name"] == "Gateway"))
    W.write_files()
    assert yaml.safe_load((d / "blackbox.json").read_text()) == []


def test_secrets_never_come_back_and_a_blank_one_on_an_edit_keeps_it(store):
    saved = W.save_target(APC)
    listed = W.list_targets()[0]
    assert "secret" not in listed and "secret2" not in listed
    assert listed["has_secret"] and listed["has_secret2"]
    W.save_target({"name": "APC 3000 (rack)", "secret": "", "secret2": ""}, saved["id"])
    W.write_files()
    d = Path(os.environ["PANTHEON_TELEMETRY_TARGETS_DIR"])
    auth = next(iter(yaml.safe_load((d / "snmp-auths.yml").read_text())["auths"].values()))
    assert auth["password"] == "auth-pass" and auth["priv_password"] == "priv-pass"


def test_names_are_unique_because_each_is_its_instance(store):
    W.save_target(SWITCH)
    with pytest.raises(W.TargetError) as err:
        W.save_target({**SWITCH, "address": "10.10.0.3"})
    assert "already called" in str(err.value)


def test_reload_asks_the_three_collectors_that_read_credentials(monkeypatch):
    from src import paced_http
    asked = []

    class _Resp:
        status_code = 200

    async def fake(method, url, client=None, **kw):
        asked.append((method, url))
        return _Resp()
    monkeypatch.setattr(paced_http, "request", fake)
    got = _run(W.reload_collectors())
    assert got == {"snmp": "reloaded", "ipmi": "reloaded", "redfish": "reloaded"}
    assert sorted(asked) == [("POST", "http://idrac-exporter:9348/reload"),
                             ("POST", "http://ipmi-exporter:9290/-/reload"),
                             ("POST", "http://snmp-exporter:9116/-/reload")]


def test_a_collector_that_is_not_up_yet_is_said_not_failed(monkeypatch):
    from src import paced_http

    async def down(method, url, client=None, **kw):
        raise OSError("refused")
    monkeypatch.setattr(paced_http, "request", down)
    assert set(_run(W.reload_collectors()).values()) == {"not running"}


def test_a_watched_device_makes_the_bundled_store_a_source_without_receive(store, monkeypatch):
    monkeypatch.setattr(T, "receive_on", lambda: False)
    assert [s["name"] for s in T.list_sources()] == []
    W.save_target(SWITCH)
    assert [s["name"] for s in T.list_sources()] == [T.BUNDLED_NAME]


# ── the routes ───────────────────────────────────────────────────────────────

def test_the_routes_are_admin_only_and_save_then_apply(store, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.telemetry_routes as R

    def admin(request):
        if request.headers.get("x-admin") != "1":
            raise HTTPException(403, "Admins only.")
    monkeypatch.setattr(R, "require_admin", admin)
    applied = []

    async def fake_apply():
        applied.append(True)
        return {"written": True, "collectors": {"snmp": "reloaded"}}

    async def no_status():
        return {"S4048 leaf 1": {"health": "up", "last_error": "", "last_scrape": "now"}}
    monkeypatch.setattr(W, "apply", fake_apply)
    monkeypatch.setattr(W, "status", no_status)
    app = FastAPI()
    app.include_router(R.setup_telemetry_routes())
    c = TestClient(app)
    assert c.post("/api/telemetry/watch", json=SWITCH).status_code == 403
    r = c.post("/api/telemetry/watch", json=SWITCH, headers={"x-admin": "1"})
    assert r.status_code == 200, r.text
    assert applied == [True]
    assert "ro-community" not in r.text
    bad = c.post("/api/telemetry/watch", json={**SWITCH, "name": "y", "address": "169.254.169.254"},
                 headers={"x-admin": "1"})
    assert bad.status_code == 400 and "link-local" in bad.json()["detail"]
    listed = c.get("/api/telemetry/watch", headers={"x-admin": "1"}).json()
    assert listed["targets"][0]["scrape"]["health"] == "up" and "ro-community" not in json.dumps(listed)
    assert "apcups" in listed["snmp_modules"] and listed["kinds"]["redfish"].startswith("Server BMC")
    tid = listed["targets"][0]["id"]
    assert c.patch(f"/api/telemetry/watch/{tid}", json={"enabled": False}, headers={"x-admin": "1"}).status_code == 200
    assert c.delete(f"/api/telemetry/watch/{tid}", headers={"x-admin": "1"}).json()["removed"] is True
    assert c.delete(f"/api/telemetry/watch/{tid}", headers={"x-admin": "1"}).status_code == 404
    assert len(applied) == 3


# ── what ships ───────────────────────────────────────────────────────────────

def test_the_store_polls_each_list_through_its_collector_and_names_by_the_admins_name():
    cfg = yaml.safe_load((ROOT / "docker" / "prometheus" / "prometheus.yml").read_text())
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    for job, path, collector, file in (("snmp", "/snmp", "snmp-exporter:9116", "snmp.json"),
                                       ("blackbox", "/probe", "blackbox-exporter:9115", "blackbox.json"),
                                       ("ipmi", "/ipmi", "ipmi-exporter:9290", "ipmi.json"),
                                       ("redfish", "/metrics", "idrac-exporter:9348", "redfish.json"),
                                       ("proxmox", "/pve", "pve-exporter:9221", "proxmox.json")):
        j = jobs[job]
        assert j["metrics_path"] == path
        assert j["file_sd_configs"] == [{"files": [f"/etc/prometheus/targets/{file}"]}]
        rules = j["relabel_configs"]
        assert {"source_labels": ["pantheon_name"], "target_label": "instance"} in rules
        assert {"target_label": "__address__", "replacement": collector} in rules
        assert {"source_labels": ["__address__"], "target_label": "__param_target"} in rules
        assert W.COLLECTORS[job][1] == collector and W.COLLECTORS[job][2] == file


@pytest.mark.parametrize("compose", COMPOSE)
def test_every_compose_file_ships_the_collectors_in_the_telemetry_profile_unpublished(compose):
    services = yaml.safe_load((ROOT / compose).read_text())["services"]
    mount = "${APP_DATA_DIR:-./data}/telemetry-targets"
    assert f"{mount}:/etc/prometheus/targets:ro,z" in services["prometheus"]["volumes"]
    for name in COLLECTORS:
        s = services[name]
        assert s["profiles"] == ["telemetry"] and "ports" not in s, name
        assert ":" in s["image"] and not s["image"].endswith(":latest"), name
        if name != "blackbox-exporter":
            assert f"{mount}:/targets:ro,z" in s["volumes"], name
            assert s["depends_on"]["pantheon"]["condition"] == "service_healthy", name
    assert services["blackbox-exporter"]["cap_add"] == ["NET_RAW"]
    assert "--config.file=/targets/snmp-auths.yml" in services["snmp-exporter"]["command"]
    wrapper = services["pve-exporter"]["command"][0]
    assert "md5sum /targets/pve.yml" in wrapper and "pve_exporter --config.file /targets/pve.yml" in wrapper


def test_the_lists_are_written_at_start_and_the_collectors_count_as_local():
    app = (ROOT / "app.py").read_text()
    assert "from src.telemetry_targets import write_files as _write_telemetry_targets" in app
    from src.local_hosts import OPERATOR_SERVICE_NAMES
    assert set(COLLECTORS) <= OPERATOR_SERVICE_NAMES


def test_the_card_sends_a_secret_once_and_draws_each_devices_poll():
    js = (ROOT / "static" / "js" / "telemetrySettings.js").read_text()
    html = (ROOT / "static" / "index.html").read_text()
    for needle in ("'/api/telemetry/watch'", "`/api/telemetry/watch/${encodeURIComponent(t.id)}`",
                   "scrape.health === 'up'", "_loadWatch()"):
        assert needle in js, needle
    for needle in ('id="telemetry-watch-preset"', 'value="snmp|apcups,system"', 'value="redfish|"',
                   'value="proxmox|"', 'id="telemetry-watch-secret" type="password"'):
        assert needle in html, needle
