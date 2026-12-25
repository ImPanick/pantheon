# SPDX-License-Identifier: AGPL-3.0-or-later
"""`infra` — the person's own map of their infrastructure: read it, check that
something on it is up, and keep it as they talk. `B2722`.

The owner, 2026-12-24: *"So the user can be like 'go into proxmox and see that
arcane is good'. As Apollo talks to the user, it can also add endpoints like
this based on conversation (like memory)"*.

  * **list**, **show** — the map, and one thing on it: where it is, what it
    runs in, what runs in it, and the way in (the `host` tool, a vault login).
  * **check** — is it up (`src/infra_check.py`). The model names it; the
    address is the map's.
  * **add**, **update** — from the person's own words in this chat. Anything
    else is kept as a suggestion they answer (`src/infra_words.py`).
  * **undo** — take back the last change made in this chat.
  * **remove** — always asks the person first (`tool_capabilities`).

No action takes a login, a password or a key: a login is linked by a person in
Settings → My infrastructure.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple

from src import infra as I

TOOL_NAME = "infra"
ACTIONS = ("list", "show", "check", "add", "update", "undo", "remove")
LIST_MAX = 150
WHERE = "Settings → My infrastructure"
_FIELDS = ("address", "port", "scheme", "path", "inside", "kind", "notes", "connects")


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    from src.tool_capabilities import _ACTION_ALIASES
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        try:
            raw = json.loads(str(content or "").strip() or "{}")
        except ValueError:
            raw = None
    if not isinstance(raw, dict):
        return {}, '`infra` arguments are a JSON object, such as {"action": "check", "name": "media server"}.'
    action = str(raw.get("action") or "list").strip().replace("-", "_").casefold()
    action = _ACTION_ALIASES["infra"].get(action, action)
    if action not in ACTIONS:
        return {}, f"“{raw.get('action')}” is not an `infra` action. It is one of {', '.join(ACTIONS)}."
    out: Dict[str, Any] = {"action": action}
    name = " ".join(str(raw.get("name") or "").split())
    if name:
        out["name"] = name
    elif action in ("show", "add", "update", "remove"):
        return {}, f"`{action}` needs “name”: what the person calls it."
    if action in ("add", "update"):
        out["data"] = {k: raw[k] for k in _FIELDS if raw.get(k) not in (None, "", [])}
        if raw.get("new_name"):
            out["data"]["name"] = raw["new_name"]
        if action == "add":
            out["data"]["name"] = name
        elif not out["data"]:
            return {}, "`update` needs what to change: " + ", ".join(_FIELDS) + " or new_name."
    return out, None


def describe(args: Dict[str, Any]) -> str:
    action, name = args["action"], args.get("name", "")
    if action == "list":
        return "read the infrastructure map"
    if action == "check":
        return f"check {name}" if name else "check everything on the map"
    if action == "undo":
        return "undo the last change to the map"
    if action in ("add", "update"):
        said = ", ".join(f"{k} {v}" for k, v in args["data"].items() if k != "name" and isinstance(v, (str, int)))
        return f"{action} {name}" + (f" ({said[:120]})" if said else "")
    return f"{action} {name}"


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    return str(content or "").strip()[:200] if problem else describe(args)


# ── words ────────────────────────────────────────────────────────────────────

def _where(e: Dict[str, Any]) -> str:
    at = f"[{e['at']}]" if ":" in e["at"] and e["port"] else e["at"]
    return (at + (f":{e['port']}" if e["port"] else "")) or "no address"


def _way_in(e: Dict[str, Any]) -> str:
    ways = []
    if e["host"]:
        ways.append(f"`host` can ask the machine itself (host “{e['host']}”)")
    if e["login"] and e["login"]["here"]:
        ways.append(f"the vault login “{e['login']['label']}” is for it (`shell_with_login` or the agent browser)")
    elif e["login"]:
        ways.append(f"the vault login “{e['login']['label']}” goes with it but does not name this address; the "
                    f"person allows it in {WHERE}")
    return "; ".join(ways)


def list_text(whole: List[Dict[str, Any]]) -> str:
    if not whole:
        return (f"Nothing is on the map yet. The person can add things in {WHERE}, or tell you a machine's name "
                "and address and you add it.")
    kids: Dict[Any, List[Dict[str, Any]]] = {}
    for e in whole:
        kids.setdefault(e["inside"], []).append(e)
    lines: List[str] = []

    def _walk(parent: Any, depth: int) -> None:
        for e in kids.get(parent, []):
            net = f", network “{e['network']['name']}”" if e["network"] and not depth else ""
            seen = f", last check: {e['seen']['state']} ({e['seen'].get('at', '')})" if e["seen"] else ""
            lines.append("  " * depth + f"- “{e['name']}”: {_where(e)}{net}{seen}")
            _walk(e["id"], depth + 1)

    _walk(None, 0)
    more = len(lines) - LIST_MAX
    return "\n".join(["The person's infrastructure (indented things run inside the one above):"]
                     + lines[:LIST_MAX] + ([f"…and {more} more; show or check one by name."] if more > 0 else []))


def show_text(e: Dict[str, Any], whole: List[Dict[str, Any]]) -> str:
    lines = [f"“{e['name']}”: {_where(e)}"]
    if e["inside_names"]:
        lines.append("Runs in: " + ", in ".join(f"“{n}”" for n in e["inside_names"]))
    inside = [f"“{k['name']}” ({_where(k)})" for k in whole if k["inside"] == e["id"]]
    if inside:
        lines.append("Inside it: " + ", ".join(inside))
    if e["links"]:
        lines.append("Connected to: " + ", ".join(
            f"“{k['name']}”" + (f" ({k['label']})" if k["label"] else "") for k in e["links"]))
    if e["network"]:
        lines.append(f"Network: “{e['network']['name']}” ({e['network']['trust']})")
    if e["url"]:
        lines.append(f"Its page: {e['url']}{e['path']}")
    if e["notes"]:
        lines.append(f"The person's note: {e['notes']}")
    if e["seen"]:
        lines.append(f"Last check: {e['seen']['state']}, {e['seen'].get('at', '')}. Check again before saying it is up.")
    lines.append("The way in: " + (_way_in(e) or "none is set up. A host goes in Settings → Host access, and a "
                                   f"login in {WHERE}; never ask for a password in the chat."))
    return "\n".join(lines)


def check_text(got: Dict[str, Any], whole: List[Dict[str, Any]]) -> str:
    from src.infra_check import verdict
    by_id = {e["id"]: e for e in whole}
    found = got["found"]
    if got["target"]:
        head = next((f for f in found if f["id"] == got["target"]), None)
        first = verdict(head["name"], head["state"]) if head else f"“{by_id[got['target']]['name']}” has no address."
        others = [f for f in found if f["id"] != got["target"]]
        bad = [f"“{f['name']}”" for f in others if f["state"] in ("down", "error")]
        if bad:
            first += f" Also not right: {', '.join(bad)}."
    else:
        up = sum(f["state"] == "up" for f in found)
        rest = [verdict(f["name"], f["state"]) for f in found if f["state"] != "up"]
        first = f"{up} of {len(found)} are up." + (" " + " ".join(rest[:20]) if rest else "")
    lines = [first, f"Checked from {got['from']} just now:"]
    for f in found:
        e = by_id.get(f["id"], {})
        inside = f", in “{e['inside_names'][0]}”" if e.get("inside_names") else ""
        lines.append(f"- “{f['name']}”{inside}: {f['state']}. {f['said']}")
    if got["left"]:
        lines.append(f"{got['left']} more were not checked; name one to check it.")
    target = by_id.get(got["target"] or "")
    chain = [target] + [e for e in whole if target and e["name"] in target["inside_names"]] if target else []
    ways = [f"“{e['name']}”: {_way_in(e)}" for e in chain if e and _way_in(e)]
    if ways:
        lines.append("To look further, the way in is set up: " + ". ".join(ways) + ".")
    return "\n".join(lines)


# ── the tool ─────────────────────────────────────────────────────────────────

def _labeled(session_id: Optional[str]) -> bool:
    """A labeled chat, or work that has read one: the map holds no labels, so
    nothing from there is written to it."""
    from core.database import SessionLocal
    from core.label_stores import compartment_of
    from src.apollo import label_scope
    if label_scope.labeled():
        return True
    db = SessionLocal()
    try:
        return bool(session_id and compartment_of(db, session_id))
    finally:
        db.close()


def _read(owner: Optional[str], agent_id: Optional[str]) -> List[Dict[str, Any]]:
    from core.database import SessionLocal
    from src.agent_tools.hosts_tools import _admin
    db = SessionLocal()
    try:
        return I.entries(db, owner, admin=_admin(owner), agent=agent_id, for_agent=True)
    finally:
        db.close()


def _changed(owner: Optional[str], session_id: Optional[str], args: Dict[str, Any]) -> Dict[str, Any]:
    from core.database import SessionLocal
    from src import infra_words
    action = args["action"]
    if _labeled(session_id):
        return {"error": f"This chat is labeled, and the map is not. The person changes it in {WHERE}.",
                "exit_code": 1}
    if action in ("add", "update"):
        got = infra_words.put(owner, session_id, action, args["data"], ref=args["name"])
        name = args["data"].get("name") or args["name"]
        if got["state"] == "proposed":
            return {"output": f"Not on the map yet: the person did not say “{name}” with this in the chat, so it "
                              f"waits as a suggestion they can add or dismiss, here and in {WHERE}. Tell them so.",
                    "exit_code": 0, "infra_change": {"id": got["change"], "state": "proposed", "name": name}}
        left = (f" Left off, because the person did not say it: {', '.join(got['left'])}. Ask them if it matters."
                if got["left"] else "")
        if got["state"] == "same":
            return {"output": f"“{name}” already says that; nothing changed.{left}", "exit_code": 0}
        done = "is on the map" if action == "add" else "is updated on the map"
        return {"output": f"“{name}” {done}.{left} The person can undo it on the card, or by saying so.",
                "exit_code": 0, "infra_change": {"id": got["change"], "state": "applied", "name": name}}
    db = SessionLocal()
    try:
        if action == "remove":
            names, change = I.remove(db, owner, args["name"], by="apollo", via="chat", session_id=session_id)
            also = f", with {', '.join(f'“{n}”' for n in names[1:11])} inside it" if len(names) > 1 else ""
            return {"output": f"Took “{names[0]}” off the map{also}. The person can undo it on the card.",
                    "exit_code": 0, "infra_change": {"id": change, "state": "applied", "name": names[0]}}
        change = I.last_change(db, owner, session_id=session_id)
        if not change:
            return {"error": f"Nothing was changed on the map in this chat. Older changes are undone in {WHERE}.",
                    "exit_code": 1}
        return {"output": I.undo(db, owner, change), "exit_code": 0}
    finally:
        db.close()


async def run_infra(content: Any, *, owner: Optional[str], session_id: Optional[str] = None,
                    agent_id: Optional[str] = None, station_workspace: Optional[str] = None) -> Dict[str, Any]:
    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    if not owner:
        return {"error": "The map belongs to a person, and this run has none.", "exit_code": 1}
    try:
        action = args["action"]
        if action in ("add", "update", "undo", "remove"):
            return await asyncio.to_thread(_changed, owner, session_id, args)
        if action == "check":
            from src.agent_tools.hosts_tools import _admin
            from src.infra_check import check
            got = await check(owner, args.get("name"), admin=await asyncio.to_thread(_admin, owner),
                              station_workspace=station_workspace)
            return {"output": check_text(got, await asyncio.to_thread(_read, owner, agent_id)), "exit_code": 0}
        whole = await asyncio.to_thread(_read, owner, agent_id)
        if action == "list":
            return {"output": list_text(whole), "exit_code": 0}
        entry = next((e for e in whole if I.key_of(e["name"]) == I.key_of(args["name"])), None)
        if entry is None:
            names = ", ".join(f"“{e['name']}”" for e in whole[:30])
            return {"error": f"Nothing on the map is called “{args['name'][:I.NAME_MAX]}”."
                             + (f" It has {names}." if names else " Nothing is on it yet."), "exit_code": 1}
        return {"output": show_text(entry, whole), "exit_code": 0}
    except I.InfraRefused as e:
        return {"error": e.sentence, "exit_code": 1}


class InfraTool:
    """The registry's handler; the dispatcher calls `run_infra` with the
    turn's owner, chat and workspace."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        c = ctx or {}
        return await run_infra(content, owner=c.get("owner"), session_id=c.get("session_id"),
                               agent_id=c.get("agent_id"))


__all__ = ["ACTIONS", "InfraTool", "check_text", "command_line", "describe", "list_text", "parse_args",
           "run_infra", "show_text"]
