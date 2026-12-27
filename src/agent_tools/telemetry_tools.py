# SPDX-License-Identifier: AGPL-3.0-or-later
"""`telemetry` — how the person's servers and network are doing, read from the
Prometheus or Grafana an admin linked. `B2595`, phase 1 of the telemetry plan.

The owner, 2026-12-19: *"giving the agent a real actionable 'hows my
network/servers etc' capability"*. Five actions, every one a read:

  * **sources** — the linked sources the agent may ask, by name.
  * **query** — a PromQL instant query; each series and its value, the
    highest first.
  * **range** — a PromQL range query over the last N minutes, answered as a
    summary per series (min, max, mean, p95, last, change, missing steps)
    worked out here, so a small local model reads facts and not hundreds of
    points. `raw: true` adds a thinned list of points.
  * **alerts** — what is firing and pending, with labels and the summary.
  * **targets** — which scrape targets are up and which are not, and why.
  * **health** (`B2596`) — every host's CPU, memory, fullest disk and any disk
    on course to fill within a day, load per core, NIC errors and drops,
    hottest sensor and uptime, problem hosts first; no PromQL needed
    (`src/telemetry_health.py`).
  * **anomalies** (`B2596`) — readings whose last window stands out against
    the same windows over the last days, most unusual first.
  * **devices** (`B2620`) — everything that is not a host: switches and
    routers (SNMP), UPSes, server BMCs (IPMI, Redfish), Proxmox, blackbox
    probes, containers, Kubernetes, databases, GPUs, SMART disks, and hosts
    that report through Telegraf or OpenTelemetry; problem devices first
    (`src/telemetry_kinds.py`). `health` ends with the same devices that
    need attention, so one call answers "how is everything".
  * **kinds** (`B2620`) — which of those exporters a source carries.

`B2629`, `B2630`, `B2631`: a source may also be InfluxDB, Graphite, Zabbix,
Datadog, Elasticsearch or OpenSearch, New Relic, Amazon CloudWatch or Azure
Monitor (`src/telemetry_backends.py`, `src/telemetry_clouds.py`), or Google
Cloud Monitoring, which answers PromQL. There `query` takes the source's own language
(InfluxQL, Flux or SQL; a Graphite render target; words in a Zabbix item's
name or key), `health` reads Telegraf's hosts or Zabbix's problems, and
`alerts` reads Zabbix's problems.

The tool reads; it never changes a host. Acting on what it finds goes through
the tools that already do that, under their own approvals (the workstation
shell, `shell_with_login`, `network reach`, a Board issue).

Offered to a person who holds `can_query_telemetry` (every admin does) when
at least one source is linked and on.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, Optional, Tuple

TOOL_NAME = "telemetry"
ACTIONS = ("sources", "health", "devices", "kinds", "anomalies", "query", "range", "alerts", "targets")

MAX_SERIES = 50
MAX_RANGE_SERIES = 20
DEFAULT_MINUTES = 60
MAX_MINUTES = 7 * 24 * 60
MAX_POINTS = 240          # per series, when the step is left to us
MIN_STEP = 15             # seconds; Prometheus's usual scrape interval
DEFAULT_DAYS = 7          # anomalies: how much history is "usual"
MAX_DAYS = 14


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        text = str(content or "").strip()
        if not text:
            return {"action": "sources"}, None
        if text.startswith("{"):
            try:
                raw = json.loads(text)
            except ValueError:
                return {}, ('`telemetry` arguments are a JSON object, such as '
                            '{"action": "query", "promql": "up == 0"}.')
        else:
            parts = text.split(None, 1)
            raw = {"action": parts[0]}
            if len(parts) > 1:
                raw["promql"] = parts[1]
    if not isinstance(raw, dict):
        return {}, "`telemetry` arguments are a JSON object."
    action = str(raw.get("action") or "sources").strip().lower()
    if action not in ACTIONS:
        return {}, f"“{raw.get('action')}” is not a `telemetry` action. It is one of {', '.join(ACTIONS)}."
    out: Dict[str, Any] = {"action": action}
    source = str(raw.get("source") or "").strip()
    if source:
        out["source"] = source
    if action in ("query", "range"):
        from src.telemetry_sources import MAX_QUERY_CHARS
        promql = str(raw.get("promql") or raw.get("query") or raw.get("expr") or "").strip()
        if not promql:
            return {}, (f'`{action}` needs “promql”: a PromQL expression, like "up == 0" (or, for a '
                        "source that is not a Prometheus, a query in its own language).")
        if len(promql) > MAX_QUERY_CHARS:
            return {}, f"The query is longer than {MAX_QUERY_CHARS} characters."
        out["promql"] = promql
    if action == "range":
        minutes = raw.get("minutes", DEFAULT_MINUTES)
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            return {}, "“minutes” is a whole number of minutes, like 60."
        if not 1 <= minutes <= MAX_MINUTES:
            return {}, f"“minutes” is between 1 and {MAX_MINUTES} (a week)."
        out["minutes"] = minutes
        if raw.get("step") is not None:
            try:
                step = int(raw["step"])
            except (TypeError, ValueError):
                return {}, "“step” is a whole number of seconds, like 60."
            if step < MIN_STEP:
                return {}, f"“step” is at least {MIN_STEP} seconds."
            out["step"] = step
        if raw.get("raw") in (True, "true", "yes", 1):
            out["raw"] = True
    if action == "targets" and raw.get("all") in (True, "true", "yes", 1):
        out["all"] = True
    if action == "query" and raw.get("minutes") is not None:
        try:
            minutes = int(raw["minutes"])
        except (TypeError, ValueError):
            return {}, "“minutes” is a whole number of minutes, like 60."
        if not 1 <= minutes <= MAX_MINUTES:
            return {}, f"“minutes” is between 1 and {MAX_MINUTES} (a week)."
        out["minutes"] = minutes
    if action in ("health", "anomalies", "devices", "query"):
        host = str(raw.get("host") or raw.get("name")
                   or ("" if action in ("anomalies", "query") else raw.get("promql") or "")).strip()
        if host:
            out["host"] = host
    if action == "devices" and raw.get("kind"):
        from src.telemetry_kinds import KIND_IDS
        kind = str(raw.get("kind")).strip().lower()
        if kind not in KIND_IDS:
            return {}, f"“{raw.get('kind')}” is not a device kind. It is one of {', '.join(KIND_IDS)}."
        out["kind"] = kind
    if action == "anomalies":
        try:
            minutes = int(raw.get("minutes", DEFAULT_MINUTES))
            days = int(raw.get("days", DEFAULT_DAYS))
        except (TypeError, ValueError):
            return {}, "“minutes” and “days” are whole numbers, like 60 and 7."
        if not 15 <= minutes <= 360:
            return {}, "“minutes” is between 15 and 360 for anomalies."
        if not 1 <= days <= MAX_DAYS:
            return {}, f"“days” is between 1 and {MAX_DAYS}."
        out["minutes"] = minutes
        out["days"] = days
    return out, None


def describe(args: Dict[str, Any]) -> str:
    action = args.get("action")
    where = f" on {args['source']}" if args.get("source") else ""
    if action in ("query", "range"):
        promql = args.get("promql", "")
        shown = promql if len(promql) <= 80 else promql[:77] + "…"
        window = f" over {args.get('minutes', DEFAULT_MINUTES)} min" if action == "range" else ""
        return f"{action} {shown}{window}{where}"
    if action == "sources":
        return "list the telemetry sources"
    if action == "health":
        return f"read host health{' for ' + args['host'] if args.get('host') else ''}{where}"
    if action == "devices":
        what = args.get("kind") or "every kind"
        return f"read device health ({what}){' for ' + args['host'] if args.get('host') else ''}{where}"
    if action == "kinds":
        return f"list the device kinds{where}"
    if action == "anomalies":
        return (f"look for anomalies over {args.get('minutes', DEFAULT_MINUTES)} min against "
                f"{args.get('days', DEFAULT_DAYS)} days{where}")
    return f"read the {action}{where}"


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    return str(content or "").strip()[:200] if problem else describe(args)


def _step_for(minutes: int, step: Optional[int]) -> int:
    if step:
        # Prometheus refuses more than 11,000 points a series; stay well under.
        return max(step, -(-minutes * 60 // 11000))
    return max(MIN_STEP, -(-minutes * 60 // MAX_POINTS))


def sources_text(sources) -> str:
    if not sources:
        return ("No telemetry source is linked. An admin links a Prometheus or Grafana in "
                "Settings → Telemetry.")
    lines = ["Telemetry sources you may ask (name it as “source” when there is more than one):"]
    from src import telemetry_backends as B
    other = False
    for s in sources:
        where = s["url"].split("://", 1)[-1].split("/", 1)[0]
        said = s["kind"]
        if s["kind"] in B.KINDS:
            other = True
            said = f"{s['kind']}, asked in {B.language_of(s)}"
        lines.append(f"- “{s['name']}”: {said} at {where}")
    lines.append("Ask with health (every host, and the devices needing attention; no PromQL), devices "
                 "(switches, UPSes, BMCs, Proxmox, probes, containers, databases, GPUs, disks), kinds, "
                 "anomalies, query (PromQL now), range (PromQL over the last minutes, summarised), "
                 "alerts, or targets.")
    if other:
        lines.append("A source that is not a Prometheus answers health and query (in its own language, "
                     "given as promql); Zabbix, Datadog, New Relic, CloudWatch and Azure also answer "
                     "alerts, and Graphite, Datadog, CloudWatch and Azure take range. Google Cloud is "
                     "asked in PromQL like a Prometheus.")
    return "\n".join(lines)


async def run_telemetry(content: Any, *, owner: Optional[str],
                        agent_id: Optional[str] = None) -> Dict[str, Any]:
    from src import telemetry_sources as T

    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    if not await asyncio.to_thread(T.may_query, owner):
        return {"error": "This account may not read telemetry. An admin allows it in Settings → "
                         "Users (“Read telemetry”).", "exit_code": 1}
    action = args["action"]
    if action == "sources":
        # `B2676`: the sources this person's groups were granted, or open ones.
        listed = await asyncio.to_thread(T.list_sources, include_disabled=False, reader=owner or "")
        return {"output": sources_text(listed), "exit_code": 0}
    try:
        source = await asyncio.to_thread(T.pick_source, args.get("source"), owner or "")
        if source.get("kind") not in T.PROMQL_KINDS:
            text = await _other_backend(source, args)
        elif action == "query":
            data = await T.ask(source, "query", {"query": args["promql"]})
            text = T.instant_text(data, limit=MAX_SERIES)
        elif action == "range":
            minutes = args.get("minutes", DEFAULT_MINUTES)
            step = _step_for(minutes, args.get("step"))
            end = time.time()
            start = end - minutes * 60
            data = await T.ask(source, "query_range", {
                "query": args["promql"], "start": f"{start:.3f}", "end": f"{end:.3f}",
                "step": str(step)})
            text = T.range_text(data, step=step, start=start, end=end,
                                limit=MAX_RANGE_SERIES, raw=bool(args.get("raw")))
        elif action == "health":
            from src import telemetry_health as H
            from src import telemetry_kinds as K
            (hosts, failed), (devs, dfailed) = await asyncio.gather(
                H.health(source, args.get("host")), K.devices(source, name=args.get("host")))
            text = H.health_text(hosts, failed) if hosts or not devs else ""
            if source.get("kind") == "gcp" and not hosts and not devs:
                # `B2631`: no host exporter in the project; Compute Engine's own CPU.
                from src import telemetry_clouds as C
                text = await C.gcp_instances(source, args.get("host"))
            needing = [d for d in devs if d.attention]
            if needing:
                text += ("\n\n" if text else "") + "Devices needing attention:\n" + K.devices_text(needing, 0).split("\n", 1)[1]
            elif devs:
                text += ("\n\n" if text else "") + f"{len(devs)} other devices (switches, UPSes, BMCs and the like), none needing attention."
        elif action == "devices":
            from src import telemetry_kinds as K
            devs, failed = await K.devices(source, kind=args.get("kind"), name=args.get("host"))
            text = K.devices_text(devs, failed)
        elif action == "kinds":
            from src import telemetry_kinds as K
            text = K.kinds_text(await K.present(source))
        elif action == "anomalies":
            from src import telemetry_health as H
            found, scored = await H.anomalies(source, minutes=args["minutes"], days=args["days"],
                                              host=args.get("host"))
            text = H.anomalies_text(found, scored, minutes=args["minutes"], days=args["days"])
        elif action == "alerts":
            if source.get("kind") not in T.ALERTS_API_KINDS:
                raise T.TelemetryError(f"“{source['name']}” is Google Cloud Monitoring, whose alerting "
                                       "policies Pantheon does not read; ask health or query.")
            text = T.alerts_text(await T.ask(source, "alerts"), limit=MAX_SERIES)
        else:
            data = await T.ask(source, "targets", {"state": "active"})
            text = T.targets_text(data, show_all=bool(args.get("all")), limit=MAX_SERIES)
    except T.TelemetryError as exc:
        return {"error": str(exc), "exit_code": 1}
    return {"output": f"From “{source['name']}”:\n{text}", "exit_code": 0}


# Backends whose query covers a window of minutes.
_RANGED = ("graphite", "datadog", "cloudwatch", "azuremonitor")


async def _other_backend(source: Dict[str, Any], args: Dict[str, Any]) -> str:
    """`B2629`. An InfluxDB, Graphite or Zabbix source, asked its own way."""
    from src import telemetry_backends as B
    from src import telemetry_sources as T
    action = args["action"]
    kind = source.get("kind")
    if action == "health":
        return await B.health(source, args.get("host"))
    if action == "query" or (action == "range" and kind in _RANGED):
        return await B.query(source, args["promql"], minutes=args.get("minutes", DEFAULT_MINUTES),
                             host=args.get("host"))
    if action == "alerts":
        return await B.alerts_text(source)
    raise T.TelemetryError(
        f"“{source['name']}” is {B.TITLES[kind]}: ask it with health, query ({B.language_of(source)})"
        + (", range (over minutes)" if kind in _RANGED else "")
        + (", or alerts" if kind in B.ALERTING else "") + f". {action} reads a Prometheus.")


class TelemetryTool:
    """The registry's handler; the dispatcher calls `run_telemetry` with the
    turn's owner."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        c = ctx or {}
        return await run_telemetry(content, owner=c.get("owner"), agent_id=c.get("agent_id"))


def withheld_because(owner) -> Optional[str]:
    """`"feature"` when nothing is linked, `"privilege"` when this person may
    not read, None when the tool is offered. Sync, for `asyncio.to_thread`:
    the sources are a table (`B1598`)."""
    from src import telemetry_sources as T
    if not T.any_enabled():
        return "feature"
    if not T.may_query(owner):
        return "privilege"
    return None


def unavailable_reason(owner, *, delegated_credential=False) -> Optional[str]:
    """Why this turn is not offered the tool, or None. Withheld by feature
    when nothing is linked, by privilege when this person may not read."""
    from src import telemetry_sources as T
    if not T.any_enabled():
        return "No telemetry source is linked. An admin links one in Settings → Telemetry."
    if not T.may_query(owner):
        return "This account may not read telemetry; an admin can allow it."
    return None
