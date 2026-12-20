# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2623` — a device in trouble raises an alert: a UPS on battery, a failed
PSU or fan behind a BMC, a failing disk, a certificate about to expire, a
probe down, a crash-looping container, a hot GPU (phase 9 of the telemetry
plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"as intensively inclusive to it all as we can be"*.

**Measured before this file:** the bundled store shipped six host rules
(`hosts.yml`). Phases 6 to 8 brought UPSes, BMCs, switches, Proxmox, probes,
containers, Kubernetes, databases, GPUs and disks into it, and none of them
could fire an alert, so Settings → Telemetry → Alerts never opened a goal for
a UPS on battery however long it ran.

Driven: `telemetry_kinds.alert_rules()` and the file it writes, the alert
watcher's naming, and the shipped rule file through `promtool test rules`
(Prometheus 3.17.0) where promtool is installed: the UPS, certificate, BMC,
switch and Telegraf alerts fire at their bounds with the words asserted in
`tests/fixtures/telemetry/device_rules_test.yml`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from src import telemetry_alerts as A
from src import telemetry_kinds as K

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "docker" / "prometheus" / "rules" / "devices.yml"


def _rules():
    return {r["alert"]: r for g in K.alert_rules()["groups"] for r in g["rules"]}


def test_the_shipped_file_is_exactly_what_the_readings_make():
    assert RULES.read_text(encoding="utf-8") == K.rules_yaml(), (
        "regenerate: python -m src.telemetry_kinds --rules > docker/prometheus/rules/devices.yml")
    assert yaml.safe_load(RULES.read_text(encoding="utf-8")) == json.loads(json.dumps(K.alert_rules()))


def test_every_flagged_reading_is_an_alert_with_the_same_query_and_bound():
    rules = _rules()
    names = [r["alert"] for g in K.alert_rules()["groups"] for r in g["rules"]]
    assert len(names) == len(set(names))
    for kind in K.KINDS:
        for r in kind.readings:
            base = K._alert_name(kind, r)
            if not r.flag:
                assert base not in rules
                continue
            found = [rules[n] for n in rules if n == base or n in (base + "Warning", base + "Critical")]
            assert found, base
            for rule in found:
                assert rule["expr"].startswith(f"({r.promql}) ")
                assert rule["labels"]["device_kind"] == kind.id
                assert rule["annotations"]["summary"].startswith(f"{{{{ $labels.{kind.who} }}}}: ")
                assert "{v}" not in rule["annotations"]["summary"] and "{s}" not in rule["annotations"]["summary"]


@pytest.mark.parametrize("name,expr_end,severity,wait", [
    ("DeviceUpsOnBattery", ") == 1", "critical", "2m"),
    ("DeviceUpsRuntime", ") < 10", "critical", "2m"),
    ("DeviceUpsCharge", ") < 50", "warning", "10m"),
    ("DeviceUpsBatteryBad", ") == 1", "critical", "10m"),
    ("DeviceBmcIpmiSensorsBad", ") > 0", "critical", "10m"),
    ("DeviceBmcRedfishPartsBad", ") > 0", "critical", "10m"),
    ("DeviceBmcRedfishHealthWarning", ") == 1", "warning", "10m"),
    ("DeviceBmcRedfishHealthCritical", ") == 2", "critical", "10m"),
    ("DeviceProbeFailing", ") == 0", "critical", "2m"),
    ("DeviceProbeCertDays", ") < 14", "warning", "1h"),
    ("DeviceContainersRestarting", ") > 0", "warning", "10m"),
    ("DeviceKubernetesCrashlooping", ") > 0", "warning", "10m"),
    ("DeviceDisksFailing", ") > 0", "critical", "10m"),
    ("DeviceDisksWorn", ") > 90", "warning", "1h"),
    ("DeviceGpuNvidiaHottest", ") > 85", "warning", "10m"),
    ("DeviceGpuNvidiaXid", ") > 0", "critical", "10m"),
    ("DeviceGpuAmdEcc", ") > 0", "critical", "10m"),
    ("DevicePostgresDown", ") == 0", "critical", "10m"),
    ("DeviceProxmoxNodesDown", ") > 0", "critical", "10m"),
    ("DeviceNetworkPortsDown", ") > 0", "warning", "10m"),
])
def test_the_alerts_that_matter_most_fire_at_their_bound_and_severity(name, expr_end, severity, wait):
    rule = _rules()[name]
    assert rule["expr"].endswith(expr_end) and rule["labels"]["severity"] == severity and rule["for"] == wait


def test_a_state_reading_is_one_rule_per_severity_and_says_which():
    rules = _rules()
    assert "DeviceBmcRedfishHealth" not in rules
    assert rules["DeviceBmcRedfishHealthCritical"]["annotations"]["summary"] == (
        "{{ $labels.instance }}: system health critical")
    assert rules["DeviceBmcRedfishHealthWarning"]["annotations"]["summary"] == (
        "{{ $labels.instance }}: system health warning")


def test_the_words_carry_the_unit_and_a_plural():
    rules = _rules()
    assert rules["DeviceUpsRuntime"]["annotations"]["summary"] == (
        '{{ $labels.instance }}: {{ $value | printf "%.0f" }} minutes of runtime left')
    assert rules["DeviceProbeCertDays"]["annotations"]["summary"].endswith(
        'expires in {{ $value | printf "%.1f" }} days')
    assert rules["DeviceNetworkUptime"]["annotations"]["summary"].endswith(
        "restarted {{ $value | humanizeDuration }} ago")
    assert "port{{ if ne $value 1.0 }}s{{ end }} enabled" in rules["DeviceNetworkPortsDown"]["annotations"]["summary"]
    assert rules["DeviceTelegrafHostMem"]["annotations"]["summary"].startswith("{{ $labels.host }}: ")


def test_the_store_loads_every_rule_file_it_is_given():
    cfg = yaml.safe_load((ROOT / "docker" / "prometheus" / "prometheus.yml").read_text())
    assert cfg["rule_files"] == ["/etc/prometheus/rules/*.yml"]
    for compose in ("docker-compose.yml", "docker-compose.gpu-amd.yml", "docker-compose.gpu-nvidia.yml"):
        vols = yaml.safe_load((ROOT / compose).read_text())["services"]["prometheus"]["volumes"]
        assert "./docker/prometheus/rules:/etc/prometheus/rules:ro" in vols, compose
    assert (ROOT / "docker" / "prometheus" / "rules" / "hosts.yml").exists()


def test_the_regenerate_command_writes_the_file():
    run = subprocess.run([os.sys.executable, "-m", "src.telemetry_kinds", "--rules"], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and run.stdout == RULES.read_text(encoding="utf-8")


def test_promtool_fires_the_rules_with_these_words():
    promtool = os.getenv("PANTHEON_PROMTOOL") or shutil.which("promtool")
    if not promtool:
        pytest.skip("promtool is not installed")
    for path in (RULES, ROOT / "docker" / "prometheus" / "rules" / "hosts.yml"):
        check = subprocess.run([promtool, "check", "rules", str(path)], capture_output=True, text=True)
        assert check.returncode == 0, check.stdout + check.stderr
    run = subprocess.run([promtool, "test", "rules", "device_rules_test.yml"],
                         cwd=ROOT / "tests" / "fixtures" / "telemetry", capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.parametrize("labels,named", [
    ({"alertname": "X", "instance": "r630a"}, "r630a"),
    ({"alertname": "DeviceTelegrafHostMem", "host": "nas"}, "nas"),
    ({"alertname": "DeviceOtelHostCpu", "host_name": "web1"}, "web1"),
    ({"alertname": "X"}, ""),
])
def test_an_alert_names_its_device_whichever_label_the_sender_used(labels, named):
    alert = A._alert({"id": "s", "name": "Pantheon (received)"}, labels, {}, None)
    assert alert["instance"] == named


def test_a_device_alerts_lead_is_told_to_read_that_kind():
    brief = A.goal_brief({"labels": {"alertname": "DeviceUpsOnBattery", "device_kind": "ups"},
                          "source": "Pantheon (received)", "since": "", "summary": "Rack UPS: on battery",
                          "description": "", "fingerprint": "f"})
    assert "device_kind" in brief and "read devices with that kind first" in brief
