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
  * **read** — ask a thing's own web API something, signed in with the login
    linked to it (`src/infra_request.py`): a GET, or a POST its maker documents as
    only asking (`infra_gear.only_looks`). `find` keeps the rows that hold a word.
  * **addresses** — address sums, and which address in a network is free
    (`src/addressing.py`, `B2903`). Touches nothing.
  * **change** — a plan on the things themselves, across machines: shown whole
    on one card, carried out on a yes, checked, and put back when it fails
    (`src/infra_plan.py`, `B2727`).

No action takes a login, a password or a key: a login is linked by a person in
Settings → My infrastructure.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple

from src import infra as I

TOOL_NAME = "infra"
ACTIONS = ("list", "show", "check", "read", "addresses", "change", "add", "update", "undo", "remove")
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
    elif action in ("show", "read", "add", "update", "remove"):
        return {}, f"`{action}` needs “name”: what the person calls it."
    if action == "change":
        from src import infra_plan as P
        try:
            out["plan"] = P.parse(raw)
        except P.PlanRefused as e:
            return {}, str(e)
    if action == "addresses":
        net = str(raw.get("network") or raw.get("address") or raw.get("cidr") or name or "").strip()
        if not net:
            return {}, "`addresses` needs “network”, like 10.0.0.0/24."
        out.pop("name", None)
        out.update({"network": net}, **{k: raw[k] for k in ("parts", "sizes") if raw.get(k) not in (None, "", [], {})})
    if action == "read":
        out["request"] = {k: raw[k] for k in ("request", "path", "method", "headers", "body", "form", "find") if raw.get(k)}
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
    if action == "addresses":
        return f"addresses in {args['network'][:60]}"
    if action == "change":
        n = len(args["plan"]["steps"])
        return f"{args['plan']['title']} ({n} step{'s' if n != 1 else ''})"
    if action == "read":
        return f"ask {name}: {str(args['request'].get('request') or args['request'].get('path') or '')[:120]}"
    if action in ("add", "update"):
        said = ", ".join(f"{k} {v}" for k, v in args["data"].items() if k != "name" and isinstance(v, (str, int)))
        return f"{action} {name}" + (f" ({said[:120]})" if said else "")
    return f"{action} {name}"


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    return str(content or "").strip()[:200] if problem else describe(args)


def card_summary(content: Any, owner: Optional[str]) -> Optional[Dict[str, Any]]:
    """What the approval card shows for a change: the plan read against the
    person's map (`infra_plan.card`), or None for anything else. A plan that no
    longer fits the map says why, and running it would say the same."""
    from src import infra_plan as P
    args, problem = parse_args(content)
    if problem or args["action"] != "change":
        return None
    try:
        return P.shown(args["plan"], owner)
    except P.PlanRefused as e:
        return {"kind": "infra_plan", "title": args["plan"]["title"], "problem": str(e), "logins": [], "adds": [],
                "steps": [{"on": s["on"], "command": P.say(s), "undo": P.say(s["undo"]) if s.get("undo") else "",
                           "tag": P.tag(s), "why": s.get("why", ""), "where": "", "note": "", "id": ""}
                          for s in args["plan"]["steps"]],
                "checks": [], "back": "", "approve_label": "Go"}


# ── words ────────────────────────────────────────────────────────────────────

def _where(e: Dict[str, Any]) -> str:
    at = f"[{e['at']}]" if ":" in e["at"] and e["port"] else e["at"]
    return (at + (f":{e['port']}" if e["port"] else "")) or "no address"


def _way_in(e: Dict[str, Any], whole: List[Dict[str, Any]]) -> str:
    """How Apollo gets at a thing: what asks it, what changes it, as whom."""
    from src.infra_plan import doors
    d = doors(e, {k["id"]: k for k in whole})
    ways = []
    if e["host"]:
        ways.append(f"`host` can ask the machine itself (host “{e['host']}”)")
    if d["commands"]:
        ways.append(f"commands in a `change` run on “{d['commands']['name']}”"
                    + (", any of them as root with `sudo -n`" if d["commands"].get("host_root") else ""))
    if d["login"]:
        ways.append(f"`read` and `change` requests to it are signed in with the vault login “{d['login']['label']}” "
                    "(so are `shell_with_login` and the agent browser)")
    elif e["login"]:
        ways.append(f"the vault login “{e['login']['label']}” goes with it but does not name this address; the "
                    f"person allows it in {WHERE}")
    return "; ".join(ways)


#: Over this many things, the whole list is a line each and `show` says the rest.
WHOLE_MAX = 40


def about(e: Dict[str, Any], whole: List[Dict[str, Any]], *, inside: bool = True) -> str:
    """One thing in sentences a model of any size reads right: everything about it
    said here, what is not there said too, and nothing left to work out from other
    lines. Measured against a tree, a table and JSON by `scripts/network_map_suite.py`
    (`B2730`): a small model does not walk a tree, so the walking is done here."""
    from src.infra_plan import doors
    d = doors(e, {k["id"]: k for k in whole})
    said = [f"“{e['name']}” is a {e['shown_kind']} at {_where(e)}."]
    if e["inside_names"]:
        first, *outer = e["inside_names"]
        said.append(f"It runs directly in “{first}”." + (f" “{first}” runs in " + ", which runs in ".join(f"“{n}”" for n in outer) + "."
                                                        if outer else ""))
    within = [k["name"] for k in whole if e["id"] in _above(k, whole)] if inside else []
    if within:
        said.append("Inside it: " + ", ".join(f"“{n}”" for n in within) + ".")
    if e["links"]:
        said.append("Connected to: " + ", ".join(f"“{k['name']}”" + (f" ({k['label']})" if k["label"] else "")
                                                 for k in e["links"]) + ".")
    if e["network"] and e["network"]["trust"] == "untrusted":
        said.append("It is in an untrusted network, which nothing here ever connects to.")
    said.append(f"Last check: {e['seen']['state']}." if e["seen"] else "Not checked yet.")
    said.append(f"Commands for it run on “{d['commands']['name']}”." if d["commands"] else "No machine to run commands for it is set up.")
    said.append(f"Login: “{d['login']['label']}”." if d["login"] else "Login: none.")
    if e["notes"]:
        said.append(f"The person's note: {e['notes']}")
    return " ".join(said)


def _above(e: Dict[str, Any], whole: List[Dict[str, Any]]) -> List[str]:
    by_id, out = {k["id"]: k for k in whole}, []
    at = by_id.get(e["inside"] or "")
    while at is not None and at["id"] not in out:
        out.append(at["id"])
        at = by_id.get(at["inside"] or "")
    return out


def list_text(whole: List[Dict[str, Any]]) -> str:
    if not whole:
        return (f"Nothing is on the map yet. The person can add things in {WHERE}, or tell you a machine's name "
                "and address and you add it.")
    head = [f"The person's infrastructure, {len(whole)} thing{'s' if len(whole) != 1 else ''}."]
    for state, words in (("down", "Down at the last check"), ("error", "Up but not right at the last check")):
        bad = [f"“{e['name']}”" for e in whole if e["seen"] and e["seen"]["state"] == state]
        if bad:
            head.append(f"{words}: {', '.join(bad[:60])}.")
    if len(whole) <= WHOLE_MAX:
        return "\n".join(head + [about(e, whole) for e in whole])
    lines = [f"“{e['name']}” is a {e['shown_kind']} at {_where(e)}" + (f", in “{e['inside_names'][0]}”." if e["inside_names"] else ".")
             for e in whole[:LIST_MAX]]
    more = len(whole) - LIST_MAX
    return "\n".join(head + ["`show` with a name says everything about one."] + lines
                     + ([f"…and {more} more; show or check one by name."] if more > 0 else []))


def show_text(e: Dict[str, Any], whole: List[Dict[str, Any]], sheets: Tuple[str, ...] = ()) -> str:
    lines = [about(e, whole)]
    if e["network"]:
        lines.append(f"Network: “{e['network']['name']}” ({e['network']['trust']})")
    if e["url"]:
        lines.append(f"Its page: {e['url']}{e['path']}")
    if e["seen"]:
        lines.append(f"Checked {e['seen'].get('at', '')}. Check again before saying it is up.")
    if sheets:
        lines.append("How its maker's API or commands work is in " + " and ".join(f"“{s}”" for s in sheets) + ": open it with `use_skill` before you ask it "
                     "or change it.")
    lines.append("The way in: " + (_way_in(e, whole) or "none is set up. The person opens one on the Network page: "
                                          "“Let Apollo in” for a machine, a saved login dragged onto anything with a "
                                          "web page. Never ask for a password in the chat."))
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
    ways = [f"“{e['name']}”: {_way_in(e, whole)}" for e in chain if e and _way_in(e, whole)]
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


def read_map(owner: Optional[str], agent_id: Optional[str]) -> List[Dict[str, Any]]:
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
                    agent_id: Optional[str] = None, station_workspace: Optional[str] = None,
                    shown: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`shown` is the card a person said yes to (`PendingToolApproval.shown`); a
    `change` without one, or whose things are not what it showed, does nothing."""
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
            return {"output": check_text(got, await asyncio.to_thread(read_map, owner, agent_id)), "exit_code": 0}
        if action in ("read", "change"):
            from src import infra_plan as P
            if await asyncio.to_thread(_labeled, session_id):
                return {"error": "This chat is labeled, and what a request or a command carries is not. Nothing was "
                                 "sent.", "exit_code": 1}
            if action == "read":
                said = await P.read_one(owner, args["name"], args["request"], session_id=session_id,
                                        agent=agent_id, station_workspace=station_workspace)
                return {"output": said, "exit_code": 0}
            try:
                got = await P.carry_out(args["plan"], owner=owner, seen=(shown or {}).get("targets"), session_id=session_id,
                                        agent=agent_id, station_workspace=station_workspace)
            except P.PlanRefused as e:
                return {"error": f"Nothing was changed. {e}", "exit_code": 1}
            return {"output": got["text"], "exit_code": 0 if got["ok"] else 1, "infra_plan": got["plan"]}
        whole = await asyncio.to_thread(read_map, owner, agent_id)
        if action == "list":
            return {"output": list_text(whole), "exit_code": 0}
        if action == "addresses":
            from src import addressing as A
            from src.agent_tools.hosts_tools import _admin
            try:
                return {"output": await A.about(args["network"], whole, owner=owner, admin=await asyncio.to_thread(_admin, owner),
                                                parts=args.get("parts"), sizes=args.get("sizes")), "exit_code": 0}
            except A.AddressRefused as e:
                return {"error": str(e), "exit_code": 1}
        entry = I.pick(whole, args["name"])
        if entry is None:
            names = ", ".join(f"“{e['name']}”" for e in whole[:30])
            return {"error": f"Nothing on the map is called “{args['name'][:I.NAME_MAX]}”."
                             + (f" It has {names}." if names else " Nothing is on it yet."), "exit_code": 1}
        from src import infra_gear as G
        inside = [k for k in whole if k["name"] in entry["inside_names"][:1]]
        sheets = tuple(s["name"] for s in await asyncio.to_thread(G.of, [entry, *inside], owner))
        return {"output": show_text(entry, whole, sheets), "exit_code": 0}
    except I.InfraRefused as e:
        return {"error": e.sentence, "exit_code": 1}


class InfraTool:
    """The registry's handler; the dispatcher calls `run_infra` with the
    turn's owner, chat and workspace."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        c = ctx or {}
        return await run_infra(content, owner=c.get("owner"), session_id=c.get("session_id"),
                               agent_id=c.get("agent_id"))


__all__ = ["ACTIONS", "InfraTool", "card_summary", "check_text", "command_line", "describe", "list_text", "parse_args",
           "run_infra", "show_text"]
