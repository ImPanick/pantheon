# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every common exporter says about a device, read the same way
(`B2620`, phase 6 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
then *"realistically we need to be as intensively inclusive to it all as we
can be"*.

`telemetry_health.py` reads hosts — node_exporter and windows_exporter. Most
of a rack is not a host: a switch speaks SNMP, a UPS speaks SNMP or NUT, a
server's BMC speaks IPMI or Redfish, Proxmox has its own exporter, and a
website is a blackbox probe. Their metrics land in the store, and a small
model asked "how is the UPS" then has to guess the MIB's metric names in
PromQL. This module holds the questions instead, one `Kind` per exporter
family, each keyed by the label that names the device:

  * a cheap `detect` query says which kinds a source carries at all, so a
    source with no UPS is never asked about batteries;
  * each `Reading` is one PromQL expression aggregated by the device label,
    with the bound past which it is called out.

Metric names were taken from each exporter's own published list: the
`snmp_exporter` generator's `snmp.yml` (`if_mib`, `system`, `apcups`,
`ups_mib`), `ipmi_exporter`'s `docs/metrics.md`, `idrac_exporter`'s README
(which also serves iLO and XClarity over Redfish), `prometheus-pve-exporter`,
`blackbox_exporter`, cAdvisor, kube-state-metrics, `postgres_exporter`,
`mysqld_exporter`, `redis_exporter`, `smartctl_exporter`, NVIDIA's
`dcgm-exporter` (old and new counter names both), AMD's
`device-metrics-exporter`, NUT's `nut_exporter`, Telegraf's Prometheus
naming and the OpenTelemetry host metrics as Prometheus 3 translates them.
Where two exporters name the same thing differently, the reading asks for
both with `or`.

Data first (`Device`), text second, so the Hosts card and a dashboard draw
the same numbers the model reads. A reading an install does not export comes
back empty and is left out; nothing here guesses a value.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Reading:
    key: str
    words: str                 # what the number is, as the model reads it
    promql: str                # one value per device label
    unit: str = ""             # "%", "°C", "/s", "s", "min", "ms", "W", "days", "state" (0 OK, 1 warning,
                               # 2 critical), "bool" (1 or 0; said only when it needs attention), "" (a count)
    flag: Optional[Tuple[str, float]] = None   # ("gt"|"lt"|"eq", bound): past it, it needs attention
    says: str = ""             # the attention line, `{v}` is the value


@dataclass(frozen=True)
class Kind:
    id: str
    title: str
    detect: str
    readings: Tuple[Reading, ...]
    who: str = "instance"      # the label that names one device


def _r(key, words, promql, unit="", flag=None, says=""):
    return Reading(key, words, promql, unit, flag, says)


# ── the kinds ────────────────────────────────────────────────────────────────

KINDS: Tuple[Kind, ...] = (
    Kind("network", "Network gear (SNMP: switches, routers, firewalls, APs)", "ifOperStatus", (
        _r("ports_down", "ports enabled but down",
           "count by (instance) (ifOperStatus == 2 and on (instance, ifIndex) ifAdminStatus == 1)",
           "", ("gt", 0), "{v} port{s} enabled but down"),
        _r("errors", "interface errors",
           "sum by (instance) (rate(ifInErrors[5m]) + rate(ifOutErrors[5m]))",
           "/s", ("gt", 0), "interface errors {v}"),
        _r("discards", "interface discards",
           "sum by (instance) (rate(ifInDiscards[5m]) + rate(ifOutDiscards[5m]))",
           "/s", ("gt", 1), "interface discards {v}"),
        _r("busiest_in", "busiest port in",
           "max by (instance) (100 * 8 * rate(ifHCInOctets[5m]) / on (instance, ifIndex) (ifHighSpeed > 0) / 1e6)",
           "%", ("gt", 90), "a port is {v} full inbound"),
        _r("busiest_out", "busiest port out",
           "max by (instance) (100 * 8 * rate(ifHCOutOctets[5m]) / on (instance, ifIndex) (ifHighSpeed > 0) / 1e6)",
           "%", ("gt", 90), "a port is {v} full outbound"),
        _r("uptime", "up for", "max by (instance) (sysUpTime) / 100",
           "s", ("lt", 3600), "restarted {v} ago"),
    )),
    Kind("ups", "UPS (APC and RFC 1628 over SNMP, or NUT)",
         "upsAdvBatteryCapacity or upsEstimatedChargeRemaining or network_ups_tools_battery_charge", (
        _r("on_battery", "on battery",
           'max by (instance) (upsBasicOutputStatus{upsBasicOutputStatus="onBattery"} '
           'or (upsOutputSource == bool 5) or network_ups_tools_ups_status{flag="OB"})',
           "bool", ("eq", 1), "on battery"),
        _r("battery_bad", "battery low, faulted or due for replacement",
           'max by (instance) (upsBasicBatteryStatus{upsBasicBatteryStatus=~"batteryLow|batteryInFaultCondition"} '
           'or (upsBatteryStatus >= bool 3) or network_ups_tools_ups_status{flag=~"LB|RB"})',
           "bool", ("eq", 1), "battery low, faulted or due for replacement"),
        _r("charge", "battery charge",
           "min by (instance) (upsAdvBatteryCapacity or upsEstimatedChargeRemaining "
           "or network_ups_tools_battery_charge)",
           "%", ("lt", 50), "battery at {v}"),
        _r("runtime", "runtime left",
           "min by (instance) (upsAdvBatteryRunTimeRemaining_seconds / 60 or upsEstimatedMinutesRemaining "
           "or network_ups_tools_battery_runtime / 60)",
           "min", ("lt", 10), "{v} of runtime left"),
        _r("load", "load",
           "max by (instance) (upsAdvOutputLoad or upsOutputPercentLoad or network_ups_tools_ups_load)",
           "%", ("gt", 80), "load {v}"),
    )),
    Kind("bmc_ipmi", "Server BMC (IPMI)", "ipmi_up", (
        _r("bmc_up", "BMC answering", "min by (instance) (ipmi_up)",
           "bool", ("eq", 0), "the BMC did not answer every collector"),
        _r("sensors_bad", "sensors not nominal",
           "count by (instance) (ipmi_temperature_state > 0 or ipmi_fan_speed_state > 0 "
           "or ipmi_voltage_state > 0 or ipmi_current_state > 0 or ipmi_power_state > 0 "
           "or ipmi_sensor_state > 0)",
           "", ("gt", 0), "{v} sensor{s} in warning or critical"),
        _r("hottest", "hottest sensor", "max by (instance) (ipmi_temperature_celsius)",
           "°C", ("gt", 90), "a sensor at {v}"),
        _r("power", "drawing", "max by (instance) (ipmi_dcmi_power_consumption_watts)", "W"),
        _r("powered_off", "chassis off", "max by (instance) (ipmi_chassis_power_state == bool 0)",
           "bool", ("eq", 1), "chassis powered off"),
    )),
    Kind("bmc_redfish", "Server BMC (Redfish: iDRAC, iLO, XClarity)",
         "idrac_system_health or idrac_system_power_on", (
        _r("health", "system health", "max by (instance) (idrac_system_health)",
           "state", ("gt", 0), "system health {v}"),
        _r("parts_bad", "parts not OK",
           "count by (instance) (idrac_power_supply_health > 0 or idrac_sensors_fan_health > 0 "
           "or idrac_storage_drive_health > 0 or idrac_memory_module_health > 0 or idrac_cpu_health > 0 "
           "or idrac_storage_controller_health > 0 or idrac_storage_volume_health > 0)",
           "", ("gt", 0), "{v} part{s} in warning or critical (PSU, fan, drive, DIMM, CPU or controller)"),
        _r("hottest", "hottest sensor", "max by (instance) (idrac_sensors_temperature)",
           "°C", ("gt", 90), "a sensor at {v}"),
        _r("power", "drawing", "max by (instance) (idrac_power_control_consumed_watts)", "W"),
        _r("drive_life", "most worn drive, life left",
           "min by (instance) (idrac_storage_drive_life_left_percent)", "%", ("lt", 10),
           "a drive has {v} of its life left"),
        _r("powered_off", "powered off", "max by (instance) (idrac_system_power_on == bool 0)",
           "bool", ("eq", 1), "powered off"),
    )),
    Kind("proxmox", "Proxmox VE", "pve_node_info", (
        _r("nodes_down", "nodes down", 'count by (instance) (pve_up{id=~"node/.*"} == 0)',
           "", ("gt", 0), "{v} node{s} down"),
        _r("guests_running", "guests running", 'count by (instance) (pve_up{id=~"(qemu|lxc)/.*"} == 1)'),
        _r("onboot_stopped", "guests set to start at boot but stopped",
           'count by (instance) ((pve_up{id=~"(qemu|lxc)/.*"} == 0) and on (instance, id) (pve_onboot_status == 1))',
           "", ("gt", 0), "{v} guest{s} set to start at boot stopped"),
        _r("storage", "fullest storage",
           'max by (instance) (100 * pve_disk_usage_bytes{id=~"storage/.*"} '
           '/ (pve_disk_size_bytes{id=~"storage/.*"} > 0))',
           "%", ("gt", 85), "a storage is {v} full"),
        _r("node_cpu", "busiest node CPU", 'max by (instance) (100 * pve_cpu_usage_ratio{id=~"node/.*"})',
           "%", ("gt", 90), "a node's CPU at {v}"),
        _r("node_mem", "fullest node memory",
           'max by (instance) (100 * pve_memory_usage_bytes{id=~"node/.*"} '
           '/ (pve_memory_size_bytes{id=~"node/.*"} > 0))',
           "%", ("gt", 90), "a node's memory at {v}"),
        _r("not_backed_up", "guests in no backup job", "max by (instance) (pve_not_backed_up_total)",
           "", ("gt", 0), "{v} guest{s} in no backup job"),
    )),
    Kind("probe", "Reachability and websites (blackbox probes)", "probe_success", (
        _r("failing", "answering", "min by (instance) (probe_success)",
           "bool", ("eq", 0), "not answering"),
        _r("latency", "probe took", "max by (instance) (probe_duration_seconds) * 1000",
           "ms", ("gt", 1000), "took {v}"),
        _r("cert_days", "TLS certificate expires in",
           "min by (instance) ((probe_ssl_earliest_cert_expiry - time()) / 86400)",
           "days", ("lt", 14), "TLS certificate expires in {v}"),
        _r("http_status", "HTTP status", "max by (instance) (probe_http_status_code)",
           "", ("gt", 399), "HTTP {v}"),
    )),
    Kind("containers", "Containers (cAdvisor)", 'container_start_time_seconds{name!=""}', (
        _r("running", "containers", 'count by (instance) (container_start_time_seconds{name!=""})'),
        _r("restarting", "containers restarting",
           'count by (instance) (changes(container_start_time_seconds{name!=""}[1h]) > 1)',
           "", ("gt", 0), "{v} container{s} restarted more than once in the last hour"),
        _r("near_limit", "containers near their memory limit",
           'count by (instance) (container_memory_working_set_bytes{name!=""} '
           '/ (container_spec_memory_limit_bytes{name!=""} > 0) > 0.9)',
           "", ("gt", 0), "{v} container{s} above 90% of the memory limit"),
        _r("busiest", "busiest container CPU, of one core",
           'max by (instance) (100 * rate(container_cpu_usage_seconds_total{name!=""}[5m]))', "%"),
    )),
    Kind("kubernetes", "Kubernetes (kube-state-metrics)", "kube_node_info", (
        _r("nodes_not_ready", "nodes not ready",
           'count by (instance) (kube_node_status_condition{condition="Ready",status="true"} == 0)',
           "", ("gt", 0), "{v} node{s} not ready"),
        _r("crashlooping", "containers in CrashLoopBackOff",
           'count by (instance) (kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff"} == 1)',
           "", ("gt", 0), "{v} container{s} in CrashLoopBackOff"),
        _r("pending", "pods pending", 'count by (instance) (kube_pod_status_phase{phase="Pending"} == 1)',
           "", ("gt", 0), "{v} pod{s} pending"),
        _r("unavailable", "deployments short of replicas",
           "count by (instance) (kube_deployment_status_replicas_unavailable > 0)",
           "", ("gt", 0), "{v} deployment{s} short of replicas"),
        _r("restarts", "container restarts in the last hour",
           "sum by (instance) (increase(kube_pod_container_status_restarts_total[1h]))",
           "", ("gt", 3), "{v} container restart{s} in the last hour"),
    )),
    Kind("postgres", "PostgreSQL", "pg_up", (
        _r("down", "answering", "min by (instance) (pg_up)", "bool", ("eq", 0), "the exporter cannot reach it"),
        _r("connections", "connections used",
           "100 * sum by (instance) (pg_stat_activity_count) / max by (instance) (pg_settings_max_connections)",
           "%", ("gt", 80), "{v} of max_connections in use"),
        _r("lag", "replication lag", "max by (instance) (pg_replication_lag_seconds or pg_replication_lag)",
           "s", ("gt", 60), "a replica is {v} behind"),
    )),
    Kind("mysql", "MySQL / MariaDB", "mysql_up", (
        _r("down", "answering", "min by (instance) (mysql_up)", "bool", ("eq", 0), "the exporter cannot reach it"),
        _r("connections", "connections used",
           "100 * max by (instance) (mysql_global_status_threads_connected) "
           "/ max by (instance) (mysql_global_variables_max_connections)",
           "%", ("gt", 80), "{v} of max_connections in use"),
        _r("lag", "replication lag", "max by (instance) (mysql_slave_status_seconds_behind_master)",
           "s", ("gt", 60), "a replica is {v} behind"),
    )),
    Kind("redis", "Redis / Valkey", "redis_up", (
        _r("down", "answering", "min by (instance) (redis_up)", "bool", ("eq", 0), "the exporter cannot reach it"),
        _r("memory", "memory used of maxmemory",
           "max by (instance) (100 * redis_memory_used_bytes / (redis_memory_max_bytes > 0))",
           "%", ("gt", 90), "{v} of maxmemory used"),
        _r("rejected", "connections rejected", "sum by (instance) (rate(redis_rejected_connections_total[5m]))",
           "/s", ("gt", 0), "rejecting connections, {v}"),
        _r("clients", "clients", "max by (instance) (redis_connected_clients)"),
    )),
    Kind("mongodb", "MongoDB", "mongodb_up", (
        _r("down", "answering", "min by (instance) (mongodb_up)", "bool", ("eq", 0), "the exporter cannot reach it"),
    )),
    Kind("elasticsearch", "Elasticsearch / OpenSearch", "elasticsearch_cluster_health_status", (
        _r("red", "cluster red", 'max by (instance) (elasticsearch_cluster_health_status{color="red"})',
           "bool", ("eq", 1), "cluster is red"),
        _r("yellow", "cluster yellow", 'max by (instance) (elasticsearch_cluster_health_status{color="yellow"})',
           "bool", ("eq", 1), "cluster is yellow"),
    )),
    Kind("web", "Web servers and proxies (nginx, Apache, Traefik)",
         "nginx_up or apache_up or traefik_service_server_up", (
        _r("down", "answering", "min by (instance) (nginx_up or apache_up)",
           "bool", ("eq", 0), "the exporter cannot reach it"),
        _r("backends_down", "backends down", "count by (instance) (traefik_service_server_up == 0)",
           "", ("gt", 0), "{v} backend{s} down"),
    )),
    Kind("gpu_nvidia", "NVIDIA GPUs (DCGM or nvidia-smi)",
         "DCGM_FI_DEV_GPU_TEMP_CELSIUS or DCGM_FI_DEV_GPU_TEMP or nvidia_smi_temperature_gpu", (
        _r("hottest", "hottest GPU",
           "max by (instance) (DCGM_FI_DEV_GPU_TEMP_CELSIUS or DCGM_FI_DEV_GPU_TEMP or nvidia_smi_temperature_gpu)",
           "°C", ("gt", 85), "a GPU at {v}"),
        _r("busiest", "busiest GPU",
           "max by (instance) (100 * DCGM_FI_DEV_GPU_UTIL_RATIO or DCGM_FI_DEV_GPU_UTIL "
           "or 100 * nvidia_smi_utilization_gpu_ratio)", "%"),
        _r("vram", "fullest GPU memory",
           "max by (instance) (100 * DCGM_FI_DEV_FB_USED_BYTES / (DCGM_FI_DEV_FB_USED_BYTES + DCGM_FI_DEV_FB_FREE_BYTES) "
           "or 100 * DCGM_FI_DEV_FB_USED / (DCGM_FI_DEV_FB_USED + DCGM_FI_DEV_FB_FREE))",
           "%", ("gt", 95), "a GPU's memory is {v} full"),
        _r("xid", "last XID error", "max by (instance) (DCGM_FI_DEV_XID_ERRORS or DCGM_FI_DEV_XID_ERROR)",
           "", ("gt", 0), "a GPU reported XID error {v}"),
    )),
    Kind("gpu_amd", "AMD GPUs (ROCm device-metrics-exporter)",
         '{__name__=~"(?i)gpu_gfx_activity|gpu_edge_temperature|gpu_junction_temperature"}', (
        _r("hottest", "hottest GPU",
           'max by (instance) ({__name__=~"(?i)gpu_edge_temperature|gpu_junction_temperature"})',
           "°C", ("gt", 95), "a GPU at {v}"),
        _r("busiest", "busiest GPU", 'max by (instance) ({__name__=~"(?i)gpu_gfx_activity"})', "%"),
        _r("vram", "fullest GPU memory",
           'max by (instance) (100 * {__name__=~"(?i)gpu_used_vram"} / {__name__=~"(?i)gpu_total_vram"})',
           "%", ("gt", 95), "a GPU's memory is {v} full"),
        _r("ecc", "uncorrectable ECC errors", 'max by (instance) ({__name__=~"(?i)gpu_ecc_uncorrect_total"})',
           "", ("gt", 0), "{v} uncorrectable ECC error{s}"),
    )),
    Kind("disks", "Disk health (SMART)", "smartctl_device_smart_status", (
        _r("failing", "disks failing SMART", "count by (instance) (smartctl_device_smart_status == 0)",
           "", ("gt", 0), "{v} disk{s} failing the SMART check"),
        _r("hottest", "hottest disk",
           'max by (instance) (smartctl_device_temperature{temperature_type="current"})',
           "°C", ("gt", 60), "a disk at {v}"),
        _r("worn", "most worn SSD", "max by (instance) (smartctl_device_percentage_used)",
           "%", ("gt", 90), "an SSD has used {v} of its rated life"),
    )),
    Kind("telegraf_host", "Hosts reporting through Telegraf", "mem_used_percent", (
        _r("cpu", "CPU busy", '100 - min by (host) (cpu_usage_idle{cpu="cpu-total"})', "%", ("gt", 90), "CPU {v}"),
        _r("mem", "memory used", "max by (host) (mem_used_percent)", "%", ("gt", 90), "memory {v}"),
        _r("disk", "fullest disk", "max by (host) (disk_used_percent)", "%", ("gt", 85), "a disk is {v} full"),
    ), who="host"),
    Kind("otel_host", "Hosts reporting through OpenTelemetry", "system_cpu_time_seconds_total", (
        _r("cpu", "CPU busy",
           '100 * (1 - avg by (host_name) (rate(system_cpu_time_seconds_total{state="idle"}[5m])))',
           "%", ("gt", 90), "CPU {v}"),
        _r("mem", "memory used",
           '100 * sum by (host_name) (system_memory_usage_bytes{state="used"}) '
           '/ sum by (host_name) (system_memory_usage_bytes)',
           "%", ("gt", 90), "memory {v}"),
        _r("disk", "fullest disk",
           'max by (host_name) (100 * sum by (host_name, mountpoint) (system_filesystem_usage_bytes{state="used"}) '
           '/ sum by (host_name, mountpoint) (system_filesystem_usage_bytes))',
           "%", ("gt", 85), "a disk is {v} full"),
    ), who="host_name"),
)

KIND_IDS = tuple(k.id for k in KINDS)
_BY_ID = {k.id: k for k in KINDS}


@dataclass
class Device:
    kind: str
    title: str
    name: str
    readings: Dict[str, float] = field(default_factory=dict)
    attention: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "title": self.title, "name": self.name,
                "readings": self.readings, "attention": self.attention}


def _num(raw: Any) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return math.nan


def _finite(v: float) -> bool:
    return not (math.isnan(v) or math.isinf(v))


def _by(data: Any, label: str) -> Dict[str, float]:
    """{device name: value} from an instant vector; a series without the
    device label is not a device and is skipped."""
    out: Dict[str, float] = {}
    if not isinstance(data, dict) or data.get("resultType") != "vector":
        return out
    for r in data.get("result") or []:
        name = (r.get("metric") or {}).get(label)
        value = _num((r.get("value") or [None, None])[1])
        if name and _finite(value):
            out[name] = value
    return out


async def _ask(source: Dict[str, Any], promql: str) -> Any:
    from src import telemetry_sources as T
    try:
        return await T.ask(source, "query", {"query": promql})
    except T.TelemetryError:
        return None


def show(value: float, unit: str) -> str:
    if unit == "s":
        for div, word in ((86400, "d"), (3600, "h"), (60, "m")):
            if value >= div:
                return f"{value / div:.0f}{word}"
        return f"{value:.0f}s"
    if unit == "min":
        return f"{value:.0f} min"
    if unit == "days":
        return f"{value:.0f} days"
    if unit == "ms":
        return f"{value:.0f} ms"
    if unit in ("%", "°C"):
        return f"{value:.0f}{unit}"
    if unit == "state":
        return {0: "OK", 1: "warning", 2: "critical"}.get(int(value), f"{value:.0f}")
    if unit == "W":
        return f"{value:.0f} W"
    if unit == "/s":
        return f"{value:.2g}/s"
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.3g}"


def _past(value: float, flag: Optional[Tuple[str, float]]) -> bool:
    if not flag:
        return False
    op, bound = flag
    return (op == "gt" and value > bound) or (op == "lt" and value < bound) or (op == "eq" and value == bound)


async def present(source: Dict[str, Any]) -> Dict[str, int]:
    """{kind id: devices} for the kinds this source carries."""
    answers = await asyncio.gather(*[_ask(source, f"count by ({k.who}) ({k.detect})") for k in KINDS])
    return {k.id: len(_by(a, k.who)) for k, a in zip(KINDS, answers) if _by(a, k.who)}


async def devices(source: Dict[str, Any], *, kind: Optional[str] = None,
                  name: Optional[str] = None) -> Tuple[List[Device], int]:
    """Every device of every kind the source carries (or of `kind`), problem
    devices first; `name` keeps the devices whose name contains it. Returns
    (devices, readings that did not answer)."""
    kinds = [_BY_ID[kind]] if kind in _BY_ID else list(KINDS)
    detected = await asyncio.gather(*[_ask(source, f"count by ({k.who}) ({k.detect})") for k in kinds])
    live = [(k, _by(d, k.who)) for k, d in zip(kinds, detected)]
    live = [(k, names) for k, names in live if names]
    jobs = [(k, r) for k, _ in live for r in k.readings]
    answers = await asyncio.gather(*[_ask(source, r.promql) for _, r in jobs])
    failed = sum(1 for a in answers if a is None)

    found: Dict[Tuple[str, str], Device] = {}
    for k, names in live:
        for n in names:
            found[(k.id, n)] = Device(k.id, k.title, n)
    for (k, r), data in zip(jobs, answers):
        for n, value in _by(data, k.who).items():
            d = found.setdefault((k.id, n), Device(k.id, k.title, n))
            d.readings[r.key] = value
            if _past(value, r.flag):
                d.attention.append(r.says.format(v=show(value, r.unit), s="" if value == 1 else "s"))

    wanted = (name or "").strip().lower()
    out = [d for d in found.values() if not wanted or wanted in d.name.lower()]
    out.sort(key=lambda d: (not d.attention, d.kind, d.name))
    return out, failed


def line_for(d: Device) -> str:
    """The device's readings in words, without its attention lines; the
    Hosts card shows the same words the model reads."""
    k = _BY_ID[d.kind]
    # A yes/no reading speaks only through its attention line, and a count of
    # things wrong says nothing when it is zero.
    parts = [f"{r.words} {show(d.readings[r.key], r.unit)}" for r in k.readings
             if r.key in d.readings and r.unit != "bool"
             and not (r.flag and r.flag[0] == "gt" and r.flag[1] == 0 and r.unit == ""
                      and not d.readings[r.key])]
    return ", ".join(parts)


def devices_text(found: List[Device], failed: int, *, limit: int = 60) -> str:
    if not found:
        return ("No devices beyond hosts: this source carries none of the exporters Pantheon knows "
                "(SNMP, UPS, IPMI, Redfish, Proxmox, blackbox, cAdvisor, Kubernetes, databases, GPUs, "
                "SMART, Telegraf, OpenTelemetry).")
    flagged = sum(1 for d in found if d.attention)
    lines = [f"{len(found)} devices, {flagged} needing attention"
             + (f"; the first {limit}:" if len(found) > limit else ":")]
    for d in found[:limit]:
        line = f"- {d.name} ({d.title}): " + (line_for(d) or "no readings")
        if d.attention:
            line += ". Attention: " + "; ".join(d.attention)
        lines.append(line)
    if failed:
        lines.append(f"({failed} readings did not answer; a metric this install does not export is left out.)")
    return "\n".join(lines)


def kinds_text(counts: Dict[str, int]) -> str:
    if not counts:
        return ("This source carries none of the device exporters Pantheon reads beyond hosts. "
                "Hosts (node_exporter, windows_exporter) are read by `health`.")
    lines = ["Device kinds on this source:"]
    for k in KINDS:
        if k.id in counts:
            lines.append(f"- {k.id}: {k.title}, {counts[k.id]} devices")
    lines.append("Ask `devices` with `kind` for one of these.")
    return "\n".join(lines)


# ── alert rules ──────────────────────────────────────────────────────────────
# `B2623`, phase 9. The store's alert rules for devices are made from the
# readings above, so an alert, the agent's attention line and the Hosts card
# use one query and one bound. `python -m src.telemetry_kinds --rules` writes
# `docker/prometheus/rules/devices.yml`; a test keeps that file equal to this.

# Past these, someone should act now; every other bound is a warning.
_CRITICAL = frozenset({
    ("ups", "on_battery"), ("ups", "battery_bad"), ("ups", "runtime"),
    ("bmc_ipmi", "sensors_bad"), ("bmc_redfish", "parts_bad"),
    ("proxmox", "nodes_down"), ("probe", "failing"), ("kubernetes", "nodes_not_ready"),
    ("postgres", "down"), ("mysql", "down"), ("redis", "down"), ("mongodb", "down"),
    ("elasticsearch", "red"), ("web", "down"), ("disks", "failing"),
    ("gpu_nvidia", "xid"), ("gpu_amd", "ecc"),
})
# How long a bound must hold before the alert fires.
_FOR_FAST = frozenset({("ups", "on_battery"), ("ups", "runtime"), ("probe", "failing")})  # 2m
_FOR_SLOW = frozenset({("probe", "cert_days"), ("proxmox", "not_backed_up"),    # 1h
                       ("disks", "worn"), ("bmc_redfish", "drive_life"), ("network", "uptime")})
_OPS = {"gt": ">", "lt": "<", "eq": "=="}
_VALUE = {
    "%": '{{ $value | printf "%.0f" }}%',
    "°C": '{{ $value | printf "%.0f" }} °C',
    "/s": '{{ $value | printf "%.2f" }}/s',
    "s": "{{ $value | humanizeDuration }}",
    "min": '{{ $value | printf "%.0f" }} minutes',
    "ms": '{{ $value | printf "%.0f" }} ms',
    "W": '{{ $value | printf "%.0f" }} W',
    "days": '{{ $value | printf "%.1f" }} days',
}


def _alert_name(kind: Kind, reading: Reading) -> str:
    return "Device" + "".join(w.capitalize() for w in f"{kind.id}_{reading.key}".split("_"))


def alert_rules() -> Dict[str, Any]:
    """Every flagged reading as a Prometheus alert rule, grouped by kind. A
    "state" reading (0 OK, 1 warning, 2 critical) is two rules, one per
    severity."""
    groups = []
    for kind in KINDS:
        rules = []
        for r in kind.readings:
            if not r.flag:
                continue
            op, bound = r.flag
            key = (kind.id, r.key)
            text = (r.says.replace("{v}", "{{ $value | printf \"%.0f\" }}" if r.unit == "state"
                                   else _VALUE.get(r.unit, '{{ $value | printf "%.0f" }}'))
                    .replace("{s}", "{{ if ne $value 1.0 }}s{{ end }}"))
            summary = f"{{{{ $labels.{kind.who} }}}}: {text}"
            wait = "2m" if key in _FOR_FAST else "1h" if key in _FOR_SLOW else "10m"
            levels = ((("== 1", "warning"), ("== 2", "critical")) if r.unit == "state"
                      else ((f"{_OPS[op]} {bound:g}", "critical" if key in _CRITICAL else "warning"),))
            for test, severity in levels:
                summary_here = summary.replace("{{ $value | printf \"%.0f\" }}",
                                               severity) if r.unit == "state" else summary
                rules.append({
                    "alert": _alert_name(kind, r) + (severity.capitalize() if r.unit == "state" else ""),
                    "expr": f"({r.promql}) {test}",
                    "for": wait,
                    "labels": {"severity": severity, "device_kind": kind.id},
                    "annotations": {"summary": summary_here, "reading": r.words},
                })
        if rules:
            groups.append({"name": f"devices-{kind.id}", "rules": rules})
    return {"groups": groups}


RULES_HEADER = """\
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# `B2623`. Alert rules for devices: UPSes, BMCs, Proxmox, probes and
# certificates, containers, Kubernetes, databases, GPUs and disks. Made from
# the readings in `src/telemetry_kinds.py`, so an alert and the agent's
# attention line use the same query and bound. Do not edit by hand:
#   python -m src.telemetry_kinds --rules > docker/prometheus/rules/devices.yml
# To change a bound for this install only, add your own file beside this one.
# A rule over metrics no sender pushes stays quiet.
"""


def rules_yaml() -> str:
    """The rules file: the header, then the rules as JSON (JSON is YAML), one
    rule per block so a diff reads."""
    import json
    return RULES_HEADER + json.dumps(alert_rules(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--rules"]:
        sys.stdout.write(rules_yaml())
    else:
        sys.exit("usage: python -m src.telemetry_kinds --rules")
