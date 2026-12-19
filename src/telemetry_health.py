# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-host health and anomalies, worked out here from the linked Prometheus
(`B2596`, phase 2 of the telemetry plan).

The owner wanted *"a real actionable 'hows my network/servers etc'
capability"*. Phase 1 gave the model PromQL; a small local model writes poor
PromQL and reads raw series badly. So this module asks a fixed set of
questions every exporter answers the same way and hands back facts:

  * **health** — per host: up, CPU busy, memory used, the fullest filesystem
    and whether any filesystem is on course to fill within a day
    (`predict_linear`), load per core, NIC errors and drops, the hottest
    sensor, uptime. node_exporter (Linux, the BSDs, OPNsense's
    `os-node_exporter`) and windows_exporter both, keyed by `instance`. A
    host is flagged when a reading crosses a threshold in `THRESHOLDS`.
  * **anomalies** — for the same readings, the last window against the same
    window's history: a range query over the last N days at a step of one
    window, so each series has one value per window. The newest is "now";
    the rest is the baseline, scored with a robust z (median and MAD), and the
    same window yesterday and a week ago are named beside it.

Both return data first (`HostHealth`, `Anomaly`) and text second, so a
dashboard, when it comes (the owner, 2026-12-19: *"The Agent can ingest the
raw data, while the user can ingest visual data"*), draws the same numbers
the model read.

A metric an install does not export comes back empty and its column is left
out; nothing here guesses a value.
"""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

# Filesystems that are not disks.
_FS = 'fstype!~"tmpfs|ramfs|overlay|squashfs|devtmpfs|nsfs|fuse.*|autofs",mountpoint!~"/run.*|/var/lib/docker/.*|/snap/.*"'

# name -> (PromQL, label that names the thing inside the host, or None)
HEALTH_QUERIES: Dict[str, Tuple[str, Optional[str]]] = {
    "up": ("up", None),
    "cpu": ('100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))', None),
    "cpu_win": ('100 - 100 * avg by (instance) (rate(windows_cpu_time_total{mode="idle"}[5m]))', None),
    "mem": ("100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)", None),
    "mem_win": ("100 * (1 - windows_memory_physical_free_bytes / windows_memory_physical_total_bytes)", None),
    "mem_win_old": ("100 * (1 - windows_os_physical_memory_free_bytes / windows_cs_physical_memory_bytes)", None),
    "disk": (f"100 * (1 - node_filesystem_avail_bytes{{{_FS}}} / node_filesystem_size_bytes{{{_FS}}})", "mountpoint"),
    "disk_win": ('100 * (1 - windows_logical_disk_free_bytes{volume!~"HarddiskVolume.*"} '
                 '/ windows_logical_disk_size_bytes{volume!~"HarddiskVolume.*"})', "volume"),
    "fills": (f"predict_linear(node_filesystem_avail_bytes{{{_FS}}}[6h], 86400) < 0", "mountpoint"),
    "load": ('node_load5 / on (instance) count by (instance) (node_cpu_seconds_total{mode="idle"})', None),
    "nic_errs": ('sum by (instance) (rate(node_network_receive_errs_total[5m]) '
                 '+ rate(node_network_transmit_errs_total[5m]))', None),
    "nic_drops": ('sum by (instance) (rate(node_network_receive_drop_total[5m]) '
                  '+ rate(node_network_transmit_drop_total[5m]))', None),
    "temp": ("max by (instance) (node_hwmon_temp_celsius)", None),
    "uptime": ("time() - node_boot_time_seconds", None),
    "uptime_win": ("time() - windows_system_boot_time_timestamp_seconds", None),
}

# A reading past these is called out. Percent, ratio, per second, Celsius.
THRESHOLDS = {"cpu": 90.0, "mem": 90.0, "disk": 85.0, "load": 1.5,
              "nic_errs": 0.0, "temp": 85.0}

# The readings `anomalies` scores: (label, PromQL per instance, unit).
ANOMALY_SERIES: Tuple[Tuple[str, str, str], ...] = (
    ("CPU busy", HEALTH_QUERIES["cpu"][0], "%"),
    ("memory used", HEALTH_QUERIES["mem"][0], "%"),
    ("load per core", HEALTH_QUERIES["load"][0], ""),
    ("NIC errors", HEALTH_QUERIES["nic_errs"][0], "/s"),
    ("NIC drops", HEALTH_QUERIES["nic_drops"][0], "/s"),
    ("network in", 'sum by (instance) (rate(node_network_receive_bytes_total{device!~"lo|veth.*|docker.*|br-.*"}[5m]))', "B/s"),
    ("network out", 'sum by (instance) (rate(node_network_transmit_bytes_total{device!~"lo|veth.*|docker.*|br-.*"}[5m]))', "B/s"),
    ("CPU busy (Windows)", HEALTH_QUERIES["cpu_win"][0], "%"),
)

Z_FLAG = 3.0          # how unusual a window must be to be listed
MIN_BASELINE = 12     # windows of history before a score means anything


@dataclass
class HostHealth:
    instance: str
    up: Optional[bool] = None
    jobs: List[str] = field(default_factory=list)
    readings: Dict[str, float] = field(default_factory=dict)
    fullest: Optional[Tuple[str, float]] = None          # (mountpoint, percent)
    filling: List[str] = field(default_factory=list)     # mountpoints on course to fill in a day
    attention: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {"instance": self.instance, "up": self.up, "jobs": self.jobs,
                "readings": self.readings, "fullest": list(self.fullest) if self.fullest else None,
                "filling": self.filling, "attention": self.attention}


@dataclass
class Anomaly:
    instance: str
    reading: str
    unit: str
    now: float
    usual: float
    z: float
    yesterday: Optional[float] = None
    last_week: Optional[float] = None

    def as_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


def _num(raw: Any) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return math.nan


def _finite(v: float) -> bool:
    return not (math.isnan(v) or math.isinf(v))


def _vector(data: Any) -> List[Tuple[Dict[str, str], float]]:
    if not isinstance(data, dict) or data.get("resultType") != "vector":
        return []
    out = []
    for r in data.get("result") or []:
        v = _num((r.get("value") or [None, None])[1])
        out.append((r.get("metric") or {}, v))
    return out


async def _ask_quietly(source: Dict[str, Any], promql: str) -> Any:
    """An instant query; None when it failed. A failure of one reading never
    sinks the report — an exporter an install lacks is a normal case."""
    from src import telemetry_sources as T
    try:
        return await T.ask(source, "query", {"query": promql})
    except T.TelemetryError:
        return None


async def health(source: Dict[str, Any], host: Optional[str] = None) -> Tuple[List[HostHealth], int]:
    """Every host's readings, problem hosts first; `host` keeps the instances
    whose name contains it. Returns (hosts, readings that failed to answer)."""
    names = list(HEALTH_QUERIES)
    answers = await asyncio.gather(*[_ask_quietly(source, HEALTH_QUERIES[n][0]) for n in names])
    failed = sum(1 for a in answers if a is None)
    hosts: Dict[str, HostHealth] = {}

    def at(metric: Dict[str, str]) -> Optional[HostHealth]:
        inst = metric.get("instance")
        if not inst:
            return None
        return hosts.setdefault(inst, HostHealth(instance=inst))

    for name, data in zip(names, answers):
        label = HEALTH_QUERIES[name][1]
        key = name.split("_win")[0]
        for metric, value in _vector(data):
            h = at(metric)
            if h is None:
                continue
            if name == "up":
                job = metric.get("job")
                if job and job not in h.jobs:
                    h.jobs.append(job)
                # Down if any job scraping it is down.
                h.up = (h.up is not False) and value == 1
                continue
            if name == "fills":
                h.filling.append(metric.get(label) or "?")
                continue
            if not _finite(value):
                continue
            if label:   # the fullest disk is the reading
                if h.fullest is None or value > h.fullest[1]:
                    h.fullest = (metric.get(label) or "?", value)
                continue
            if key not in h.readings:
                h.readings[key] = value

    for h in hosts.values():
        if h.up is False:
            h.attention.append("down")
        for key, limit in THRESHOLDS.items():
            if key == "disk":
                if h.fullest and h.fullest[1] > limit:
                    h.attention.append(f"disk {h.fullest[0]} {h.fullest[1]:.0f}%")
                continue
            v = h.readings.get(key)
            if v is not None and v > limit:
                h.attention.append(_reading_words(key, v))
        for mount in h.filling:
            h.attention.append(f"{mount} fills within a day")

    wanted = (host or "").strip().lower()
    out = [h for h in hosts.values() if not wanted or wanted in h.instance.lower()]
    out.sort(key=lambda h: (h.up is not False, not h.attention, h.instance))
    return out, failed


def _reading_words(key: str, v: float) -> str:
    if key == "cpu":
        return f"CPU {v:.0f}%"
    if key == "mem":
        return f"memory {v:.0f}%"
    if key == "load":
        return f"load {v:.2f} per core"
    if key in ("nic_errs", "nic_drops"):
        return f"NIC {'errors' if key == 'nic_errs' else 'drops'} {v:.2g}/s"
    if key == "temp":
        return f"{v:.0f}°C"
    return f"{key} {v:.3g}"


def _duration(seconds: float) -> str:
    if seconds >= 86400:
        return f"{seconds / 86400:.0f}d"
    if seconds >= 3600:
        return f"{seconds / 3600:.0f}h"
    return f"{seconds / 60:.0f}m"


def health_text(hosts: List[HostHealth], failed: int, *, limit: int = 40) -> str:
    if not hosts:
        return ("No host answered with an `instance` label. Is node_exporter or windows_exporter "
                "being scraped?")
    down = sum(1 for h in hosts if h.up is False)
    flagged = sum(1 for h in hosts if h.attention)
    lines = [f"{len(hosts)} hosts, {down} down, {flagged} needing attention"
             + (f"; the first {limit}:" if len(hosts) > limit else ":")]
    for h in hosts[:limit]:
        parts = ["down" if h.up is False else "up" if h.up else "no up series"]
        r = h.readings
        if "cpu" in r:
            parts.append(f"CPU {r['cpu']:.0f}%")
        if "mem" in r:
            parts.append(f"memory {r['mem']:.0f}%")
        if h.fullest:
            parts.append(f"fullest {h.fullest[0]} {h.fullest[1]:.0f}%")
        if "load" in r:
            parts.append(f"load {r['load']:.2f}/core")
        if "nic_errs" in r or "nic_drops" in r:
            parts.append(f"NIC errs {r.get('nic_errs', 0):.2g}/s drops {r.get('nic_drops', 0):.2g}/s")
        if "temp" in r:
            parts.append(f"hottest {r['temp']:.0f}°C")
        if "uptime" in r:
            parts.append(f"up {_duration(r['uptime'])}")
        jobs = f" [{', '.join(h.jobs)}]" if h.jobs else ""
        line = f"- {h.instance}{jobs}: " + ", ".join(parts)
        if h.attention:
            line += ". Attention: " + "; ".join(h.attention)
        lines.append(line)
    if failed:
        lines.append(f"({failed} of {len(HEALTH_QUERIES)} readings did not answer; "
                     "a metric this install does not export is left out.)")
    return "\n".join(lines)


def _mad_z(now: float, history: List[float]) -> Optional[Tuple[float, float]]:
    """(z, median) of `now` against `history`, robustly; None when the
    history is too short or flat to score."""
    if len(history) < MIN_BASELINE:
        return None
    med = median(history)
    mad = median([abs(x - med) for x in history])
    scale = 1.4826 * mad
    if scale == 0:
        spread = (max(history) - min(history)) or abs(med) * 0.05 or 1e-9
        scale = spread / 2
    return (now - med) / scale, med


async def anomalies(source: Dict[str, Any], *, minutes: int = 60, days: int = 7,
                    host: Optional[str] = None) -> Tuple[List[Anomaly], int]:
    """Readings whose last window stands out against the last `days` days of
    the same windows. Returns (anomalies most unusual first, series scored)."""
    from src import telemetry_sources as T
    step = max(60, minutes * 60)
    end = time.time()
    end = end - (end % step)
    start = end - days * 86400
    inner = max(15, step // 30)

    async def one(label: str, promql: str, unit: str):
        q = f"avg_over_time(({promql})[{minutes}m:{inner}s])"
        try:
            data = await T.ask(source, "query_range", {
                "query": q, "start": f"{start:.0f}", "end": f"{end:.0f}", "step": str(step)})
        except T.TelemetryError:
            return []
        found = []
        for r in (data or {}).get("result") or []:
            inst = (r.get("metric") or {}).get("instance")
            if not inst or (host and host.lower() not in inst.lower()):
                continue
            pts = [(float(t), _num(v)) for t, v in r.get("values") or []]
            pts = [(t, v) for t, v in pts if _finite(v)]
            if len(pts) < 2 or pts[-1][0] < end - step:
                continue
            now = pts[-1][1]
            history = [v for _, v in pts[:-1]]
            scored = _mad_z(now, history)
            if scored is None:
                continue
            z, usual = scored
            by_time = {int(t): v for t, v in pts}
            yday = by_time.get(int(pts[-1][0] - 86400))
            week = by_time.get(int(pts[-1][0] - 7 * 86400))
            found.append(Anomaly(inst, label, unit, now, usual, z, yday, week))
        return found

    results = await asyncio.gather(*[one(*s) for s in ANOMALY_SERIES])
    scored = [a for group in results for a in group]
    flagged = [a for a in scored if abs(a.z) >= Z_FLAG]
    flagged.sort(key=lambda a: -abs(a.z))
    return flagged, len(scored)


def _v(v: Optional[float], unit: str) -> str:
    if v is None:
        return "n/a"
    if unit == "B/s":
        for div, suffix in ((1e9, "GB/s"), (1e6, "MB/s"), (1e3, "kB/s")):
            if abs(v) >= div:
                return f"{v / div:.3g} {suffix}"
        return f"{v:.3g} B/s"
    return f"{v:.3g}{unit}"


def anomalies_text(found: List[Anomaly], scored: int, *, minutes: int, days: int,
                   limit: int = 15) -> str:
    if not scored:
        return (f"Nothing could be scored: fewer than {MIN_BASELINE} past windows of node_exporter "
                "or windows_exporter readings, or none are scraped.")
    if not found:
        return (f"Nothing unusual: {scored} readings over the last {minutes} minutes are within "
                f"the range of the last {days} days.")
    lines = [f"{len(found)} of {scored} readings stand out over the last {minutes} minutes, "
             f"against the last {days} days" + (f"; the {limit} most unusual:" if len(found) > limit else ":")]
    for a in found[:limit]:
        way = "above" if a.z > 0 else "below"
        lines.append(f"- {a.instance} {a.reading}: {_v(a.now, a.unit)} now, usually {_v(a.usual, a.unit)} "
                     f"({abs(a.z):.1f} spreads {way}); yesterday {_v(a.yesterday, a.unit)}, "
                     f"a week ago {_v(a.last_week, a.unit)}")
    return "\n".join(lines)
