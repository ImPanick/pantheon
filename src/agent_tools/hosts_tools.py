# SPDX-License-Identifier: AGPL-3.0-or-later
"""`host` — ask a person's own machines how they are. `B2660`, phase H1 of the
host-access plan (`pantheon/host-access/plan.md`).

The owner, 2026-12-19: *"So that way Apollo can read the telemetry, diagnose
any potential issues flagged, and then triage as needed, where applicable"*.

Three actions, every one a read:

  * **hosts** — the hosts this person may reach, by name, and how each is
    reached.
  * **verbs** — the questions a host answers (the diagnose tier,
    `netagent/diag.py`), from the host itself.
  * **diagnose** — one question: a verb, and at most one argument (a
    service, a container, a disk, a time back). The host runs a fixed program
    with fixed flags and no shell, from a table compiled into it.

The model names a host and a verb; it never names an address or a command.
So the diagnose tier is read-only because the host holds it to that, not
because the model said it would only read, and it runs without a card.
Changing a host is a later phase, behind an approval per action.

Offered to a person who holds `can_use_hosts` (every admin does) and may
reach at least one host.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Optional, Tuple

TOOL_NAME = "host"
ACTIONS = ("hosts", "verbs", "diagnose")


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        text = str(content or "").strip()
        if not text:
            return {"action": "hosts"}, None
        if text.startswith("{"):
            try:
                raw = json.loads(text)
            except ValueError:
                return {}, ('`host` arguments are a JSON object, such as '
                            '{"action": "diagnose", "host": "r430", "verb": "disk"}.')
        else:
            # `diagnose r430 journal nginx`, `verbs r430`, `hosts`.
            words = text.split()
            raw = {"action": words[0]}
            if len(words) > 1:
                raw["host"] = words[1]
            if len(words) > 2:
                raw["verb"] = words[2]
            if len(words) > 3:
                raw["arg"] = " ".join(words[3:])
    if not isinstance(raw, dict):
        return {}, "`host` arguments are a JSON object."
    action = str(raw.get("action") or "hosts").strip().lower()
    if action not in ACTIONS:
        return {}, f"“{raw.get('action')}” is not a `host` action. It is one of {', '.join(ACTIONS)}."
    out: Dict[str, Any] = {"action": action}
    host = str(raw.get("host") or raw.get("name") or "").strip()
    if host:
        out["host"] = host
    if action == "diagnose":
        verb = str(raw.get("verb") or raw.get("question") or "").strip().lower()
        if not verb:
            return {}, ('`diagnose` needs “verb”: one of the questions a host answers, like disk, '
                        'failed or journal. `verbs` lists them.')
        out["verb"] = verb
        arg = raw.get("arg", raw.get("argument"))
        if arg not in (None, ""):
            arg = str(arg).strip()
            if any(c.isspace() for c in arg) or len(arg) > 128:
                return {}, "“arg” is one word: a service, a container, a disk or a time back like 6h."
            out["arg"] = arg
    return out, None


def describe(args: Dict[str, Any]) -> str:
    action = args.get("action")
    if action == "hosts":
        return "list the hosts"
    where = f" on {args['host']}" if args.get("host") else ""
    if action == "verbs":
        return f"list the diagnose questions{where}"
    arg = f" {args['arg']}" if args.get("arg") else ""
    return f"diagnose {args.get('verb')}{arg}{where}"


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    return str(content or "").strip()[:200] if problem else describe(args)


def hosts_text(hosts) -> str:
    if not hosts:
        return ("No host is set up for you. An admin, or a host's owner, adds one in Settings → "
                "Host access.")
    from src import hosts as H
    lines = ["Hosts you may diagnose (name one as “host” when there is more than one):"]
    for h in hosts:
        how = H.BACKEND_WORDS.get(h["backend"], h["backend"])
        also = f"; telemetry calls it {', '.join(h['instances'])}" if h.get("instances") else ""
        whose = " (the machine Pantheon's network agent runs on)" if h.get("local") else ""
        lines.append(f"- “{h['name']}”{whose}: {how}{also}")
    lines.append("Ask with verbs (what a host answers) or diagnose (a verb and at most one argument). "
                 "Diagnosing only reads; nothing on a host changes.")
    return "\n".join(lines)


def verbs_text(name: str, listed) -> str:
    lines = [f"“{name}” answers these questions (diagnose with “verb”, and “arg” where it takes one):"]
    for v in listed or []:
        arg = f" [{v.get('arg')}: {v.get('arg_words')}{'' if v.get('required') else ', optional'}]" \
            if v.get("arg") else ""
        lines.append(f"- {v.get('verb')}{arg}: {v.get('says')}")
    return "\n".join(lines)


def answer_text(name: str, verb: str, arg: str, result: Dict[str, Any]) -> str:
    asked = f"{verb} {arg}".strip()
    code = result.get("exit_code")
    head = f"“{name}” answered {asked}"
    head += "" if code in (0, None) else f" (exit {code}{', timed out' if result.get('timed_out') else ''})"
    body = (result.get("output") or "").rstrip()
    err = (result.get("stderr") or "").rstrip()
    parts = [head + ":"]
    parts.append(body if body else "(nothing on standard output)")
    if err:
        parts.append("Standard error:\n" + err)
    return "\n".join(parts)


def _admin(owner: Optional[str]) -> bool:
    """Whether this turn's person is an admin, asked the way every agent
    tool asks it (`tool_execution._owner_is_admin`, the route's mirror)."""
    from src.tool_execution import _owner_is_admin
    return bool(owner) and _owner_is_admin(owner)


async def run_host(content: Any, *, owner: Optional[str],
                   agent_id: Optional[str] = None) -> Dict[str, Any]:
    from src import hosts as H

    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    if not await asyncio.to_thread(H.may_use, owner):
        return {"error": "This account may not reach hosts. An admin allows it in Settings → Users "
                         "(“Reach hosts”).", "exit_code": 1}
    action = args["action"]
    admin = await asyncio.to_thread(_admin, owner)
    if action == "hosts":
        listed = await asyncio.to_thread(H.list_hosts, owner, admin=admin, include_disabled=False)
        return {"output": hosts_text(listed), "exit_code": 0}
    try:
        host = await asyncio.to_thread(H.pick, args.get("host"), owner, admin=admin)
    except H.HostError as exc:
        return {"error": str(exc), "exit_code": 1}
    if host is None:
        return {"error": "That host is not here any more.", "exit_code": 1}
    if action == "verbs":
        result = await H.verbs(host)
        if result.get("error"):
            return {"error": f"“{host['name']}”: {result['error']}", "exit_code": 1}
        return {"output": verbs_text(host["name"], result.get("verbs")), "exit_code": 0}
    result = await H.diagnose(host, args["verb"], args.get("arg", ""))
    if result.get("error"):
        return {"error": f"“{host['name']}”: {result['error']}", "exit_code": 1}
    return {"output": answer_text(host["name"], args["verb"], args.get("arg", ""), result),
            "exit_code": 0, "host": host["name"]}


class HostTool:
    """The registry's handler; the dispatcher calls `run_host` with the turn's
    owner."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        c = ctx or {}
        return await run_host(content, owner=c.get("owner"), agent_id=c.get("agent_id"))


def withheld_because(owner) -> Optional[str]:
    """`"privilege"` when this person may not reach hosts, `"feature"` when
    none is set up for them, None when the tool is offered. Sync, for
    `asyncio.to_thread`: the hosts are a table (`B1598`)."""
    from src import hosts as H
    if not H.may_use(owner):
        return "privilege"
    if not H.any_for(owner, admin=_admin(owner)):
        return "feature"
    return None


def unavailable_reason(owner, *, delegated_credential=False) -> Optional[str]:
    """Why this turn is not offered the tool, or None."""
    why = withheld_because(owner)
    if why == "privilege":
        return "This account may not reach hosts; an admin can allow it."
    if why == "feature":
        return "No host is set up. An admin, or a host's owner, adds one in Settings → Host access."
    return None
