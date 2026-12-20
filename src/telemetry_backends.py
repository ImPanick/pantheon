# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telemetry stores that are not a Prometheus API, read in their own language
(`B2629`, phase 10 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

A great deal of the industry's telemetry never reaches a Prometheus: Telegraf
writes to InfluxDB, collectd and statsd to Graphite, and a whole generation of
monitoring runs on Zabbix. Pantheon links each as a source and asks it the way
it is asked:

  * **InfluxDB** 1.x (InfluxQL at `/query`), 2.x (Flux at `/api/v2/query`)
    and 3.x (SQL at `/api/v3/query_sql`, InfluxQL at
    `/api/v3/query_influxql`). `health` reads Telegraf's own schema (`cpu`,
    `mem`, `disk`) per `host`, with the bounds the `telegraf_host` device
    kind uses.
  * **Graphite** (`/render` and `/metrics/find`). `query` is a render target
    over the last minutes, answered as a summary per series; `health` lists
    the top of the tree, since Graphite has no fixed host schema.
  * **Zabbix** (JSON-RPC at `/api_jsonrpc.php`, 5.4 and later): `health` is
    what Zabbix calls problems, by host, plus hosts with an interface down;
    `query` finds items by name or key with their last value; `alerts` are
    the problems, and the alert watcher reads them like a Prometheus's, so a
    Zabbix disaster can open an Apollo goal.

Every request goes through `telemetry_sources.request`: the same outbound
checks, address pinning, pacing, sign-in handling and size cap as a
Prometheus. Every call is a read. Answers are written here as text a small
local model can act on, never handed over raw.
"""
from __future__ import annotations

import csv
import io
import json
import math
import time
from typing import Any, Dict, List, Optional, Tuple

from src.telemetry_sources import TelemetryError

KINDS = ("influxdb", "graphite", "zabbix")
TITLES = {
    "influxdb": "InfluxDB (1.x InfluxQL, 2.x Flux, 3.x SQL or InfluxQL)",
    "graphite": "Graphite (render targets)",
    "zabbix": "Zabbix (JSON-RPC API, 5.4 and later)",
}
LANGUAGE = {"influxdb": "the source's query language (InfluxQL, Flux or SQL, as linked)",
            "graphite": "a Graphite render target, like servers.*.cpu.total.user",
            "zabbix": "words in an item's name or key, like CPU utilization or vfs.fs.size"}
INFLUX_VERSIONS = ("1", "2", "3")
INFLUX_V3_LANGUAGES = ("sql", "influxql")
MAX_ROWS = 50
MAX_SERIES = 20
_NAME_FIELD = 80
_ZBX_SEVERITY = ("not classified", "information", "warning", "average", "high", "disaster")
# A Zabbix severity as the alert watcher's critical and warning.
_ZBX_RANK = {0: "info", 1: "info", 2: "warning", 3: "warning", 4: "critical", 5: "critical"}
# Telegraf hosts: the same bounds as the `telegraf_host` device kind.
_BOUNDS = {"cpu": 90.0, "mem": 90.0, "disk": 85.0}


# ── options ──────────────────────────────────────────────────────────────────

def _ident(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 128 or any(c in text for c in '"\\\n\r\'`'):
        raise TelemetryError(f"Give the {what}, without quotes or backslashes.")
    return text


def validate_options(kind: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """The options a backend needs, cleaned, or `TelemetryError`."""
    raw = raw if isinstance(raw, dict) else {}
    if kind != "influxdb":
        return {}
    version = str(raw.get("version") or "1").strip()
    if version not in INFLUX_VERSIONS:
        raise TelemetryError("The InfluxDB version is 1, 2 or 3.")
    if version == "2":
        return {"version": "2", "org": _ident(raw.get("org"), "InfluxDB 2 organization"),
                "bucket": _ident(raw.get("bucket"), "InfluxDB 2 bucket (Telegraf's)")}
    out = {"version": version, "database": _ident(raw.get("database"), "database (Telegraf's is telegraf)")}
    if version == "3":
        language = str(raw.get("language") or "sql").strip().lower()
        if language not in INFLUX_V3_LANGUAGES:
            raise TelemetryError("InfluxDB 3 is asked in sql or influxql.")
        out["language"] = language
    return out


def language_of(source: Dict[str, Any]) -> str:
    if source.get("kind") != "influxdb":
        return LANGUAGE.get(source.get("kind"), "PromQL")
    o = source.get("options") or {}
    return {"1": "InfluxQL", "2": "Flux", "3": "SQL" if o.get("language", "sql") == "sql" else "InfluxQL"}[
        o.get("version", "1")]


# ── numbers and text ─────────────────────────────────────────────────────────

def _num(raw: Any) -> float:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return math.nan
    return v if math.isfinite(v) else math.nan


def _fmt(v: Any) -> str:
    if isinstance(v, str) and v.strip():
        n = _num(v)        # Zabbix sends every value as a string
        if not math.isnan(n) and v.strip().lstrip("-").replace(".", "", 1).isdigit():
            v = n
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if not math.isfinite(float(v)):
            return "none"
        f = float(v)
        if f == int(f) and abs(f) < 1e15:
            return str(int(f))
        return f"{f:.4g}" if abs(f) >= 1e-3 else f"{f:.3g}"
    text = str(v)
    return text if len(text) <= _NAME_FIELD else text[:_NAME_FIELD - 1] + "…"


def _row_line(row: Dict[str, Any]) -> str:
    return ", ".join(f"{k}={_fmt(v)}" for k, v in row.items() if v not in (None, ""))


def rows_text(rows: List[Dict[str, Any]], *, limit: int = MAX_ROWS) -> str:
    if not rows:
        return "No rows."
    lines = [f"{len(rows)} rows" + (f"; the first {limit}:" if len(rows) > limit else ":")]
    lines += [f"- {_row_line(r)}" for r in rows[:limit]]
    return "\n".join(lines)


# ── InfluxDB ─────────────────────────────────────────────────────────────────

def _influx_headers(source: Dict[str, Any]) -> Tuple[Dict[str, str], bool]:
    """(headers, use the source's own sign-in). 2.x signs with `Token`; 1.x
    takes basic; 3.x takes a bearer token."""
    o = source.get("options") or {}
    secret = source.get("secret") or ""
    if o.get("version") == "2" and source.get("auth") == "bearer" and secret:
        return {"Authorization": f"Token {secret}"}, False
    return {}, True


def _influxql_rows(payload: Any) -> List[Dict[str, Any]]:
    """InfluxDB 1.x's `{"results": [{"series": [...]}]}` as flat rows."""
    rows: List[Dict[str, Any]] = []
    for result in (payload or {}).get("results") or []:
        if result.get("error"):
            raise TelemetryError(f"InfluxDB said: {result['error']}")
        for series in result.get("series") or []:
            cols = series.get("columns") or []
            for values in series.get("values") or []:
                row: Dict[str, Any] = {"measurement": series.get("name", "")}
                row.update(series.get("tags") or {})
                row.update(dict(zip(cols, values)))
                rows.append(row)
    return rows


def _flux_rows(text: str) -> List[Dict[str, Any]]:
    """InfluxDB 2.x's CSV (header on, no annotations): one header per table,
    tables separated by a blank line. The bookkeeping columns are dropped."""
    rows: List[Dict[str, Any]] = []
    header: Optional[List[str]] = None
    for rec in csv.reader(io.StringIO(text)):
        if not rec or all(not c for c in rec):
            header = None
            continue
        if header is None:
            header = rec
            if "error" in header and len(header) <= 3:
                header = ["_error"] + header[1:]
            continue
        row = dict(zip(header, rec))
        if "_error" in row or ("error" in row and len(row) <= 3):
            raise TelemetryError(f"InfluxDB said: {row.get('error') or row.get('_error')}")
        for drop in ("", "result", "table", "_start", "_stop"):
            row.pop(drop, None)
        rows.append(row)
    return rows


async def _influx(source: Dict[str, Any], text: str, *, language: Optional[str] = None) -> List[Dict[str, Any]]:
    from src import telemetry_sources as T
    o = source.get("options") or {}
    version = o.get("version", "1")
    headers, signed = _influx_headers(source)
    name = source.get("name") or "InfluxDB"
    if version == "2":
        body = json.dumps({"query": text, "type": "flux",
                           "dialect": {"header": True, "annotations": [], "delimiter": ","}}).encode()
        headers.update({"Content-Type": "application/json", "Accept": "application/csv"})
        status, raw = await T.request(source, "POST", "/api/v2/query", params={"org": o.get("org", "")},
                                      content=body, headers=headers, signed=signed)
        decoded = raw.decode("utf-8", "replace")
        if status >= 400:
            try:
                said = json.loads(decoded).get("message")
            except ValueError:
                said = decoded[:200]
            raise TelemetryError(f"{name} said: {said or f'HTTP {status}'}")
        return _flux_rows(decoded)
    lang = language or (o.get("language", "sql") if version == "3" else "influxql")
    if version == "3":
        path = "/api/v3/query_sql" if lang == "sql" else "/api/v3/query_influxql"
        status, raw = await T.request(source, "GET", path, params={"db": o.get("database", ""), "q": text,
                                                                     "format": "json"},
                                      headers=headers, signed=signed)
    else:
        status, raw = await T.request(source, "GET", "/query",
                                      params={"db": o.get("database", ""), "q": text, "epoch": "s"},
                                      headers=headers, signed=signed)
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except ValueError:
        payload = None
    if status >= 400:
        said = (payload or {}).get("error") if isinstance(payload, dict) else None
        raise TelemetryError(f"{name} said: {said or f'HTTP {status}'}")
    if version == "3":
        if not isinstance(payload, list):
            raise TelemetryError(f"{name} answered with something that is not InfluxDB 3's JSON.")
        rows = []
        for r in payload:
            if isinstance(r, dict):
                if "iox::measurement" in r:
                    r = {"measurement": r["iox::measurement"],
                         **{k: v for k, v in r.items() if k != "iox::measurement"}}
                rows.append(dict(r))
        return rows
    if not isinstance(payload, dict):
        raise TelemetryError(f"{name} answered with something that is not InfluxDB's JSON. "
                             "Check the address and the version.")
    return _influxql_rows(payload)


def _influx_health_queries(source: Dict[str, Any]) -> Dict[str, Tuple[str, Optional[str]]]:
    """{reading: (query, language)} over Telegraf's schema, last 10 minutes,
    one value per host."""
    o = source.get("options") or {}
    if o.get("version") == "2":
        b = o.get("bucket", "")

        def flux(measurement: str, field: str, extra: str, agg: str) -> str:
            return (f'from(bucket: "{b}") |> range(start: -10m) '
                    f'|> filter(fn: (r) => r._measurement == "{measurement}" and r._field == "{field}"{extra}) '
                    f'|> group(columns: ["host"]) |> {agg}() |> keep(columns: ["host", "_value"])')
        return {"cpu": (flux("cpu", "usage_idle", ' and r.cpu == "cpu-total"', "last"), None),
                "mem": (flux("mem", "used_percent", "", "last"), None),
                "disk": (flux("disk", "used_percent", "", "max"), None)}
    q = {"cpu": 'SELECT last("usage_idle") AS "v" FROM "cpu" WHERE "cpu" = \'cpu-total\' '
                'AND time > now() - 10m GROUP BY "host"',
         "mem": 'SELECT last("used_percent") AS "v" FROM "mem" WHERE time > now() - 10m GROUP BY "host"',
         "disk": 'SELECT max("used_percent") AS "v" FROM "disk" WHERE time > now() - 10m GROUP BY "host"'}
    return {k: (v, "influxql") for k, v in q.items()}


def _by_host(rows: List[Dict[str, Any]]) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for r in rows:
        host = r.get("host")
        v = _num(r.get("v", r.get("_value")))
        if host and not math.isnan(v):
            out[str(host)] = v
    return out


async def _influx_health(source: Dict[str, Any], host: Optional[str]) -> str:
    import asyncio
    queries = _influx_health_queries(source)
    results = await asyncio.gather(*[_influx(source, q, language=lang) for q, lang in queries.values()],
                                   return_exceptions=True)
    readings: Dict[str, Dict[str, float]] = {}
    failed = []
    for key, res in zip(queries, results):
        if isinstance(res, BaseException):
            if not isinstance(res, TelemetryError):
                raise res
            failed.append(f"{key}: {res}")
            continue
        readings[key] = _by_host(res)
    if "cpu" in readings:
        readings["cpu"] = {h: 100.0 - v for h, v in readings["cpu"].items()}
    return hosts_text(readings, host, failed,
                      empty=("No Telegraf host wrote cpu, mem or disk here in the last 10 minutes. "
                             "Ask with query in " + language_of(source) + "."))


def hosts_text(readings: Dict[str, Dict[str, float]], host: Optional[str], failed: List[str], *,
               empty: str) -> str:
    hosts = sorted({h for r in readings.values() for h in r})
    if host:
        hosts = [h for h in hosts if host.lower() in h.lower()]
    if not hosts:
        return empty + (("\n(" + "; ".join(failed) + ")") if failed else "")
    words = {"cpu": "CPU", "mem": "memory", "disk": "fullest disk"}
    rows = []
    for h in hosts:
        parts, attention = [], []
        for key in ("cpu", "mem", "disk"):
            v = readings.get(key, {}).get(h)
            if v is None:
                continue
            parts.append(f"{words[key]} {v:.0f}%")
            if v > _BOUNDS[key]:
                attention.append(f"{words[key]} {v:.0f}%")
        rows.append((not attention, h, ", ".join(parts), attention))
    rows.sort()
    flagged = sum(1 for r in rows if r[3])
    lines = [f"{len(rows)} hosts, {flagged} needing attention:"]
    for _, h, parts, attention in rows[:60]:
        lines.append(f"- {h}: {parts}" + (f". Attention: {'; '.join(attention)}" if attention else ""))
    if failed:
        lines.append("(" + "; ".join(failed) + ")")
    return "\n".join(lines)


# ── Graphite ─────────────────────────────────────────────────────────────────

async def _graphite_json(source: Dict[str, Any], path: str, params: Dict[str, Any]) -> Any:
    from src import telemetry_sources as T
    status, raw = await T.request(source, "GET", path, params=params)
    name = source.get("name") or "Graphite"
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except ValueError:
        payload = None
    if status >= 400 or payload is None:
        said = raw.decode("utf-8", "replace").strip().splitlines()[-1][:200] if raw else f"HTTP {status}"
        raise TelemetryError(f"{name} said: {said}")
    return payload


def series_text(series: List[Dict[str, Any]], *, minutes: int, limit: int = MAX_SERIES) -> str:
    """Graphite's `[{"target", "datapoints": [[value, ts]]}]` as one line per
    series: last, min, max, mean and how many points were empty."""
    if not series:
        return f"No series matched over the last {minutes} minutes."
    out = []
    for s in series:
        values = [_num(p[0]) for p in s.get("datapoints") or [] if isinstance(p, (list, tuple)) and p]
        have = [v for v in values if not math.isnan(v)]
        last = next((v for v in reversed(values) if not math.isnan(v)), math.nan)
        out.append((-(max(have) if have else -math.inf), str(s.get("target") or "?"), have, last, len(values)))
    out.sort()
    lines = [f"{len(out)} series over the last {minutes} minutes"
             + (f"; the {limit} highest:" if len(out) > limit else ":")]
    for _, target, have, last, total in out[:limit]:
        if not have:
            lines.append(f"- {target}: no values")
            continue
        lines.append(f"- {target}: last {_fmt(last)}, min {_fmt(min(have))}, max {_fmt(max(have))}, "
                     f"mean {_fmt(sum(have) / len(have))}"
                     + (f", {total - len(have)} of {total} points empty" if total > len(have) else ""))
    return "\n".join(lines)


async def _graphite_query(source: Dict[str, Any], target: str, minutes: int) -> str:
    data = await _graphite_json(source, "/render", {"target": target, "from": f"-{minutes}min",
                                                   "until": "now", "format": "json", "maxDataPoints": "240"})
    if not isinstance(data, list):
        raise TelemetryError(f"{source.get('name')} answered with something that is not a render.")
    return series_text(data, minutes=minutes)


async def _graphite_tree(source: Dict[str, Any], prefix: str = "") -> List[str]:
    query = f"{prefix}.*" if prefix else "*"
    data = await _graphite_json(source, "/metrics/find", {"query": query, "format": "treejson"})
    names = []
    for n in data if isinstance(data, list) else []:
        names.append(str(n.get("id") or n.get("text") or "") + ("" if n.get("leaf") else ".*"))
    return [n for n in names if n]


# ── Zabbix ───────────────────────────────────────────────────────────────────

def _zbx_url(source: Dict[str, Any]) -> str:
    url = source["url"].rstrip("/")
    return url if url.endswith(".php") else url + "/api_jsonrpc.php"


async def _zbx_call(source: Dict[str, Any], method: str, params: Any, *, token: Optional[str],
                    in_body: bool = False) -> Any:
    from src import telemetry_sources as T
    body: Dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    headers = {"Content-Type": "application/json-rpc"}
    if token and in_body:
        body["auth"] = token
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    status, raw = await T.request(source, "POST", "", url=_zbx_url(source), content=json.dumps(body).encode(),
                                  headers=headers, signed=False)
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except ValueError:
        payload = None
    name = source.get("name") or "Zabbix"
    if not isinstance(payload, dict):
        raise TelemetryError(f"{name} answered HTTP {status} with something that is not the Zabbix API. "
                             "Check the address (the frontend's, ending in /zabbix or the API's .php).")
    if payload.get("error"):
        err = payload["error"]
        raise TelemetryError(f"{name} said: {err.get('message', '')} {err.get('data', '')}".strip())
    return payload.get("result")


class _ZabbixSession:
    """A signed-in conversation. An API token goes in the header (6.4 and
    later) or, refused there, in the body (5.4 to 6.2). A user name and
    password signs in, and out again at the end."""

    def __init__(self, source: Dict[str, Any]):
        self.source = source
        self.token: Optional[str] = None
        self.in_body = False
        self.login = False

    async def __aenter__(self) -> "_ZabbixSession":
        s = self.source
        secret = s.get("secret") or ""
        if s.get("auth") == "basic" and secret:
            user = s.get("username") or ""
            try:
                self.token = await _zbx_call(s, "user.login", {"username": user, "password": secret}, token=None)
            except TelemetryError as exc:
                if "username" not in str(exc) and "Invalid parameter" not in str(exc):
                    raise
                self.token = await _zbx_call(s, "user.login", {"user": user, "password": secret}, token=None)
            self.login = True
        elif s.get("auth") == "bearer" and secret:
            self.token = secret
        return self

    async def call(self, method: str, params: Any) -> Any:
        try:
            return await _zbx_call(self.source, method, params, token=self.token, in_body=self.in_body)
        except TelemetryError as exc:
            said = str(exc).lower()
            if self.token and not self.in_body and ("not authori" in said or "session terminated" in said
                                                    or "re-login" in said):
                self.in_body = True
                return await _zbx_call(self.source, method, params, token=self.token, in_body=True)
            raise

    async def __aexit__(self, *exc: Any) -> None:
        if self.login and self.token:
            try:
                await self.call("user.logout", [])
            except TelemetryError:
                pass


_PROBLEMS = {"output": ["triggerid", "description", "priority", "lastchange"],
             "selectHosts": ["name"], "filter": {"value": 1}, "only_true": True, "skipDependent": True,
             "monitored": True, "active": True, "expandDescription": True,
             "sortfield": ["priority", "lastchange"], "sortorder": "DESC", "limit": 200}


async def _zbx_problems(z: _ZabbixSession, host: Optional[str] = None) -> List[Dict[str, Any]]:
    params = dict(_PROBLEMS)
    if host:
        params["search"] = {"host": host}
    out = []
    for t in await z.call("trigger.get", params) or []:
        hosts = [h.get("name") or "" for h in t.get("hosts") or []]
        if host and not any(host.lower() in h.lower() for h in hosts):
            continue
        out.append({"id": str(t.get("triggerid")), "host": ", ".join(hosts) or "?",
                    "what": str(t.get("description") or ""), "priority": int(_num(t.get("priority")) or 0),
                    "since": int(_num(t.get("lastchange")) or 0)})
    return out


def _ago(ts: int) -> str:
    if not ts:
        return "unknown"
    s = max(0, time.time() - ts)
    if s < 5400:
        return f"{max(1, round(s / 60))} min ago"
    if s < 172800:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


async def _zbx_health(source: Dict[str, Any], host: Optional[str]) -> str:
    async with _ZabbixSession(source) as z:
        problems = await _zbx_problems(z, host)
        hosts = await z.call("host.get", {"output": ["name"], "filter": {"status": 0},
                                          "selectInterfaces": ["available", "type"], "limit": 5000})
    hosts = [h for h in hosts or [] if not host or host.lower() in str(h.get("name", "")).lower()]
    down = [h["name"] for h in hosts if any(str(i.get("available")) == "2" for i in h.get("interfaces") or [])]
    lines = [f"{len(hosts)} monitored hosts, {len(down)} with an interface Zabbix cannot reach; "
             f"{len(problems)} problems."]
    for p in problems[:60]:
        lines.append(f"- {p['host']}: {p['what']} ({_ZBX_SEVERITY[min(p['priority'], 5)]}, "
                     f"since {_ago(p['since'])})")
    if down:
        lines.append("Unreachable: " + ", ".join(sorted(down)[:40]) + ("…" if len(down) > 40 else ""))
    return "\n".join(lines)


async def _zbx_items(source: Dict[str, Any], words: str, host: Optional[str]) -> str:
    async with _ZabbixSession(source) as z:
        params: Dict[str, Any] = {"output": ["name", "key_", "lastvalue", "units", "lastclock"],
                                  "selectHosts": ["name"], "search": {"name": words, "key_": words},
                                  "searchByAny": True, "searchWildcardsEnabled": True, "monitored": True,
                                  "sortfield": "name", "limit": MAX_ROWS + 1}
        if host:
            ids = [h["hostid"] for h in await z.call("host.get", {"output": ["hostid"],
                                                                   "search": {"name": host}}) or []]
            if not ids:
                return f"No host's name holds “{host}”."
            params["hostids"] = ids
        items = await z.call("item.get", params) or []
    if not items:
        return f"No item's name or key holds “{words}”."
    lines = [f"{min(len(items), MAX_ROWS)} items" + (f" (the first {MAX_ROWS})" if len(items) > MAX_ROWS else "") + ":"]
    for it in items[:MAX_ROWS]:
        hosts = ", ".join(h.get("name", "") for h in it.get("hosts") or [])
        unit = f" {it.get('units')}" if it.get("units") else ""
        lines.append(f"- {hosts}: {it.get('name')} [{it.get('key_')}] = {_fmt(it.get('lastvalue'))}{unit} "
                     f"({_ago(int(_num(it.get('lastclock')) or 0))})")
    return "\n".join(lines)


async def alerts(source: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """A Zabbix's problems in the alert watcher's shape (labels, annotations,
    since); None for a backend with no alerts of its own."""
    if source.get("kind") != "zabbix":
        return None
    from datetime import datetime, timezone
    async with _ZabbixSession(source) as z:
        problems = await _zbx_problems(z)
    return [{"labels": {"alertname": p["what"][:200], "severity": _ZBX_RANK.get(p["priority"], "warning"),
                        "instance": p["host"], "zabbix_severity": _ZBX_SEVERITY[min(p["priority"], 5)],
                        "zabbix_trigger": p["id"]},
             "annotations": {"summary": f"{p['host']}: {p['what']}"},
             "since": datetime.fromtimestamp(p["since"], timezone.utc).isoformat() if p["since"] else ""}
            for p in problems]


# ── the tool's actions ───────────────────────────────────────────────────────

async def health(source: Dict[str, Any], host: Optional[str] = None) -> str:
    kind = source.get("kind")
    if kind == "influxdb":
        return await _influx_health(source, host)
    if kind == "zabbix":
        return await _zbx_health(source, host)
    tree = await _graphite_tree(source)
    return ("Graphite has no fixed host schema, so there is no health summary. The top of its tree: "
            + (", ".join(tree[:60]) or "empty") + ". Ask with query and a render target, like "
            "sumSeries(servers.*.cpu.total.user) or highestMax(servers.*.loadavg.01, 5).")


async def query(source: Dict[str, Any], text: str, *, minutes: int = 60, host: Optional[str] = None) -> str:
    kind = source.get("kind")
    if kind == "influxdb":
        return rows_text(await _influx(source, text))
    if kind == "graphite":
        return await _graphite_query(source, text, minutes)
    return await _zbx_items(source, text, host)


async def alerts_text(source: Dict[str, Any]) -> str:
    if source.get("kind") != "zabbix":
        return f"{TITLES.get(source.get('kind'), 'This source')} keeps no alerts Pantheon can read."
    found = await alerts(source) or []
    if not found:
        return "No problems in Zabbix."
    lines = [f"{len(found)} problems:"]
    for a in found[:MAX_ROWS]:
        lines.append(f"- {a['annotations']['summary']} ({a['labels']['zabbix_severity']}, "
                     f"since {a['since'] or 'unknown'})")
    return "\n".join(lines)


async def test(source: Dict[str, Any]) -> str:
    name = source.get("name") or "The source"
    kind = source.get("kind")
    try:
        if kind == "influxdb":
            v = (source.get("options") or {}).get("version", "1")
            probe = ('buckets() |> limit(n: 1)' if v == "2"
                     else "SELECT 1" if v == "3" and (source.get("options") or {}).get("language", "sql") == "sql"
                     else "SHOW MEASUREMENTS LIMIT 1")
            await _influx(source, probe)
            return f"{name} answered: InfluxDB {v}.x, {language_of(source)}."
        if kind == "graphite":
            tree = await _graphite_tree(source)
            return f"{name} answered: {len(tree)} names at the top of the tree."
        version = await _zbx_call(source, "apiinfo.version", [], token=None)
        async with _ZabbixSession(source) as z:
            count = await z.call("host.get", {"countOutput": True})
        return f"{name} answered: Zabbix {version}, {count} hosts."
    except TelemetryError as exc:
        return str(exc)
