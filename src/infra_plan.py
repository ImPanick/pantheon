# SPDX-License-Identifier: AGPL-3.0-or-later
"""A change to a person's infrastructure, whole: what for, what will be new, the
steps, the way back, and what proves it worked. `B2727`, `B2728`.

The owner, 2026-12-25: *"Then tell Apollo "Hey, check on this server.. I need
{some kind of LXC service build, and deployed} and then the firewall rule set on
proxmox." -- then apollo can access everything it needs because that would store
its state in a way an LLM would find most useful.. and the vault is where the
credentials get injected in for Apollo to fully (and I mean fully) automate
NetOps."* His products are examples; nothing here knows one.

ONE PLAN, ONE CARD. A `host` fix is commands on one machine. Setting something up
crosses several: made on one, reached through another, seen from a third. So a
plan names things on the map, in order, and each step is either

  * a **command**, on the machine the thing is or runs in, through that host's
    own change gate (`src/hosts.py:change`): its hold file, its guard, its
    change account, who may fix it; or
  * a **web request** to the thing's own address, signed in with the login the
    person linked to it (`src/infra_request.py`).

The card shows all of it with the way back beside each step, and the yes is for
exactly that: the call is sealed, and an edited step is a new card. So is what
its names stood for: the thing, its address, the machine a command runs on and
the login are kept with the card (`targets`), and when one of them is another by
the time the plan runs, or is put back, nothing runs. It asks in every mode, Auto
included (`tool_capabilities.asks_every_time`), and without a card it is refused.

THE WAY BACK. Each step may say how to undo it. When a step or a check fails, what
was done is undone, last first; the step that failed is not, because its undo
could take away what was there before. A step that touches a firewall, a route,
an interface or SSH must say how (`touches_network`), and as a command it runs
with a timer on the host (`hosts.change_guarded`): if Pantheon can't get back in,
the host undoes it alone. A web API has no such timer, and the card says so.

WHAT IS KEPT (`infra_plans`): the plan as approved and what each step answered,
scrubbed. Never a login's value: a plan holds `{secret}`, not the secret. What
the plan made goes on the map when it worked, and *Put it back* is one press.

NOTHING IS WIDENED. An untrusted network is never connected to, a run's network
scope holds, a host is changed only by whom its owner lets, a login is used only
by the agents it is granted to and only at an address it names, and a locked
vault is locked. Everything is asked for before the first step runs, so a plan
that can't finish for one of those reasons changes nothing.

ONE THING A PERSON CAN WIDEN (`B2731`): on a machine they pick, a plan they
approve may run any command as root, not only the lines listed for it. The step
says so on the card, runs from an account only such a step signs in to, and a
card from before they turned that on does not count for it. A fix, a playbook
and Autopilot keep the list everywhere.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from netagent import guard
from src import infra as I
from src import infra_request as R

logger = logging.getLogger(__name__)

STEPS_MAX = 12
ADDS_MAX = 12
CHECKS_MAX = 8
COMMAND_MAX = 2000
TITLE_MAX = 160
SAID_MAX = 1500
PLANS_KEPT = 50
STATES = ("running", "done", "put_back", "failed", "stopped")
_ADD = ("name", "inside", "address", "port", "kind", "scheme", "path", "notes", "connects")

#: What says a change can cut the way in. Roles and the names every system has
#: for them, never one product's.
NETWORK_WORDS = re.compile(
    r"firewall|\b(ip6?tables|nft(ables)?|ufw|ipset|ebtables|netplan|nmcli|nmstatectl|ifup|ifdown|ifconfig|ifreload|"
    r"brctl|ovs-vsctl|wg(-quick)?|wireguard|tailscale|zerotier-cli|networkmanager|networkd|networking|routes?|routing|"
    r"interfaces?|vlans?|acls?|nat|gateway|bridge|dhcp|sshd?(\.service|\.socket|_config)?)\b"
    r"|\bip\s+(-[\w:/.]+\s+){0,6}(a|addr|address|l|link|r|ro|route|rule|netns|tunnel)\s+(a|add|d|del|delete|change|replace|flush|set)\b"
    r"|/etc/(network|netplan|ssh|sysconfig/network|wireguard|systemd/network|iproute2|resolv\.conf)", re.I)
#: The same words in a command that only looks.
_ONLY_LOOKS = re.compile(r"^\s*(sudo\s+(-n\s+)?)?(cat|ls|grep|head|tail|ss|ping|stat|test|dig|host|"
                         r"systemctl\s+(status|is-active|is-enabled|show|cat))\b[^;&|`$<>]*$", re.I)


class PlanRefused(ValueError):
    """A sentence: what is wrong with the plan, for the model or the person."""


def touches_network(command: str) -> bool:
    return bool(NETWORK_WORDS.search(command)) and not _ONLY_LOOKS.match(command)


# ── what a model writes ──────────────────────────────────────────────────────

def _line(raw: Any, what: str, most: int = COMMAND_MAX) -> str:
    text = str(raw or "").strip()
    if not text or re.search(r"[\r\n\x00]", text) or len(text) > most:
        raise PlanRefused(f"{what} is one line, at most {most} characters. Split a script into steps.")
    if R.unseen(text):
        raise PlanRefused(f"{what} holds letters that can't be seen on a card. Write it without them.")
    if text.startswith("@"):
        raise PlanRefused(f"{what} is a command, and none starts with “@”.")
    return text


def _said(raw: Any) -> str:
    """A model's words on a card: one line, and nothing in them that isn't seen."""
    return "".join(ch for ch in " ".join(str(raw or "").split()) if not R.unseen(ch))


_METHOD = re.compile(rf"^({'|'.join(R.METHODS)})\s+/", re.I)


def _act(raw: Any, what: str) -> Dict[str, Any]:
    """`{"do": command}` or `{"request": {...}}` from either way of writing it."""
    if isinstance(raw, str):
        raw = {"request": raw} if _METHOD.match(raw.strip()) else {"do": raw}
    if not isinstance(raw, dict):
        raise PlanRefused(f"{what} is a command, or a request like “POST /api/rules”.")
    command = raw.get("do") or raw.get("command") or raw.get("run")
    if isinstance(command, str) and _METHOD.match(command.strip()) and not raw.get("request"):
        raw, command = {**raw, "request": command}, None
    if command and (raw.get("request") or raw.get("path")):
        raise PlanRefused(f"{what} is a command or a request, not both. Make it two steps.")
    if command:
        text = _line(command, what)
        if any(f"{{{slot}}}" in text for slot in ("user", "secret", "otp")):
            raise PlanRefused(f"{what} puts a login in a command, where it would be seen on that machine. A login "
                              "goes only in a request to the thing it is linked to.")
        # What every host's own gate refuses, whoever asks: said now, not halfway.
        verdict = guard.check(text)
        if not verdict.allowed:
            raise PlanRefused(f"{what} would be refused on any machine. {verdict.reason}")
        return {"do": text}
    if not raw.get("request") and not raw.get("path"):
        raise PlanRefused(f"{what} does nothing: it needs “do” with a command, or “request” like “POST /api/rules”. What "
                          "to look at after it goes in “check”.")
    try:
        return {"request": R.parse(raw)}
    except R.RequestRefused as e:
        raise PlanRefused(f"{what}: {e}") from None


def parse(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The plan in one shape, or `PlanRefused` with the sentence that fixes it."""
    title = _said(raw.get("title") or raw.get("goal") or raw.get("what"))
    steps = raw.get("steps")
    if isinstance(steps, dict):
        steps = [steps]
    if not isinstance(steps, list) or not steps:
        raise PlanRefused("`change` needs “steps”: a list, each with “on” (a name on the map) and “do” (a command) or "
                          "“request” (like “POST /api/rules”).")
    # A small model often writes “then look whether it is up” as one more step.
    looks = [s for s in steps if isinstance(s, dict) and s.get("check") and not any(
        s.get(k) for k in ("do", "command", "run", "request", "path"))]
    if looks and len(looks) < len(steps):
        steps = [s for s in steps if s not in looks]
        after = raw.get("check") or raw.get("checks") or []
        raw = {**raw, "check": [*(after if isinstance(after, list) else [after]),
                                *(_said(s.get("on") or s.get("name")) for s in looks)]}
    if len(steps) > STEPS_MAX:
        raise PlanRefused(f"A plan has at most {STEPS_MAX} steps. Plan the first part, and the rest after it worked.")
    if not title:       # small models leave it out, and the steps say what it is
        title = next((_said(s.get("why") or s.get("says")) for s in steps if isinstance(s, dict) and (s.get("why") or s.get("says"))), "") or "Change " + (
            ", ".join(dict.fromkeys(_said(s.get("on") or s.get("name")) for s in steps if isinstance(s, dict))) or "something")
    out: Dict[str, Any] = {"title": title[:TITLE_MAX], "steps": [], "add": [], "check": []}
    known: set = set()
    for n, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise PlanRefused(f"Step {n} is an object with “on” and “do” or “request”.")
        on = _said(step.get("on") or step.get("name"))
        if not on:
            raise PlanRefused(f"Step {n} needs “on”: the name of the thing on the map it changes.")
        act = {"on": on, **_act(step, f"Step {n}")}
        why = _said(step.get("why") or step.get("says"))
        if why:
            act["why"] = why[:TITLE_MAX]
        for req in (act.get("request"),):
            if req:
                _known(req, known, f"Step {n}")
                known |= set(req.get("save") or {})
        if step.get("undo"):
            act["undo"] = _act(step["undo"], f"The undo of step {n}")
            if act["undo"].get("request"):
                act["undo"]["request"].pop("save", None)
                _known(act["undo"]["request"], known, f"The undo of step {n}")
        if not act.get("undo") and _risky(act):
            raise PlanRefused(f"Step {n} touches the network or the way in, so it needs “undo”: exactly how to put it "
                              "back if Pantheon can't get in after it.")
        out["steps"].append(act)
    adds = raw.get("add") or raw.get("adds") or []
    if isinstance(adds, dict):
        adds = [adds]
    if not isinstance(adds, list) or len(adds) > ADDS_MAX or not all(isinstance(a, dict) and a.get("name") for a in adds):
        raise PlanRefused(f"“add” is a list of at most {ADDS_MAX} new things, each with a “name”, and “inside”, "
                          "“address” and “port” where it has them.")
    for a in adds:
        try:
            I.clean({k: a[k] for k in _ADD if a.get(k) not in (None, "", []) and k not in ("inside", "connects")})
        except I.InfraRefused as e:
            raise PlanRefused(f"“{str(a['name'])[:60]}”: {e.sentence}") from None
        out["add"].append({k: a[k] for k in _ADD if a.get(k) not in (None, "", [])})
    checks = raw.get("check") or raw.get("checks") or []
    if isinstance(checks, (str, dict)):
        checks = [checks]
    if isinstance(checks, list):
        checks = [c for n, c in enumerate(checks) if c not in checks[:n]]
    if not isinstance(checks, list) or len(checks) > CHECKS_MAX:
        raise PlanRefused(f"“check” is a list of at most {CHECKS_MAX}: names on the map to see are up, or commands.")
    for n, c in enumerate(checks, 1):
        if isinstance(c, str):
            out["check"].append({"on": _said(c)})
            continue
        on = _said(c.get("on") or c.get("name")) if isinstance(c, dict) else ""
        if not on:
            raise PlanRefused(f"Check {n} is a name on the map, or an object with “on” and a command that ends well "
                              "only when it worked.")
        if not any(c.get(k) for k in ("do", "command", "run", "request", "path")):
            out["check"].append({"on": on})
            continue
        act = {"on": on, **_act(c, f"Check {n}")}
        req = act.get("request")
        if req:
            if req["method"] not in (*R.READS, "POST"):     # a POST some makers look with: `fit` knows whose it is
                raise PlanRefused(f"Check {n} only looks, so its request is a GET.")
            req.pop("save", None)
            _known(req, known, f"Check {n}")
        elif _risky(act) or tag(act) == "destructive":
            raise PlanRefused(f"Check {n} would change something, and a check only looks. Make it a step, with its "
                              "“undo”.")
        if c.get("expect"):
            act["expect"] = str(c["expect"])[:200]
        out["check"].append(act)
    return out


def _known(req: Dict[str, Any], known: set, what: str) -> None:
    for name in R.slots(req):
        if name not in known and name not in R.LOGIN_SLOTS:
            raise PlanRefused(f"{what} uses {{{name}}}, which no step before it saves. A step saves a value from its "
                              "answer with “save”.")


def _risky(act: Dict[str, Any]) -> bool:
    return touches_network(act["do"]) if act.get("do") else R.touches_network(act["request"])


def tag(act: Dict[str, Any]) -> str:
    """`destructive` for what removes or overwrites, as a host fix's step is read."""
    if act.get("do"):
        from src.agent_tools.hosts_tools import step_tag
        return step_tag(act["do"])
    return "destructive" if act["request"]["method"] == "DELETE" else "reversible"


def say(act: Dict[str, Any]) -> str:
    return act["do"] if act.get("do") else R.words(act["request"])


# ── against the map ──────────────────────────────────────────────────────────

def doors(entry: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """How a thing can be acted on: `commands`, the thing whose machine runs
    them (itself, or the nearest it runs inside), and `login`, the one its web
    address is signed in to with. Either may be None."""
    at, seen = entry, set()
    runs = None
    while at is not None and at["id"] not in seen:
        seen.add(at["id"])
        if at.get("host") and at.get("host_changes"):
            runs = at
            break
        at = by_id.get(at.get("inside") or "")
    login = entry.get("login") if entry.get("url") else None
    return {"commands": runs, "login": login if login and login.get("here") else None}


def new_entries(plan: Dict[str, Any], whole: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What the plan will put on the map, in the shape of an entry."""
    out: List[Dict[str, Any]] = []
    for n, a in enumerate(plan["add"]):
        if any(I.key_of(e["name"]) == I.key_of(a["name"]) for e in whole + out):
            continue        # it is there already, so there is nothing to add
        inside = I.pick(whole + out, a["inside"]) if a.get("inside") else None
        if a.get("inside") and inside is None:
            raise PlanRefused(f"“{a['name']}” goes inside “{a['inside']}”, which is not on the map.")
        want = I.clean({k: v for k, v in a.items() if k not in ("inside", "connects")})
        e = {"id": f"new:{n}", "name": want["name"], "address": want.get("address", ""), "port": want.get("port"),
             "scheme": want.get("scheme", ""), "path": want.get("path", ""), "notes": want.get("notes", ""),
             "inside": inside["id"] if inside else None,
             "inside_names": [inside["name"], *inside["inside_names"]] if inside else [],
             "at": want.get("address") or (inside["at"] if inside else ""), "kind": want.get("kind", ""), "links": [],
             "seen": None, "network": None, "host": None, "host_changes": False, "login": None, "ghost": True}
        e["shown_kind"] = I.shown_kind(e, False)
        e["url"] = I.url_of(e)
        out.append(e)
    return out


Fit = Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]


#: A command that asks to be root. On a machine whose owner lets plans do that,
#: only a command with this word in it, as the card shows it, runs from the
#: account that may (`host_ssh.ROOT_USER`): one that hid it would find no rights.
_ROOT = re.compile(r"\bsudo\b")


def fit(plan: Dict[str, Any], whole: List[Dict[str, Any]], *, going_back: bool = False) -> Fit:
    """`(new things, each step with what it runs on, each check)` or
    `PlanRefused`, saying what is there instead. Reads only the map: the card and
    the run both ask it."""
    new = new_entries(plan, whole)
    everything = whole + new
    by_id = {e["id"]: e for e in everything}

    def _on(act: Dict[str, Any], what: str) -> Dict[str, Any]:
        entry = I.pick(everything, act["on"])
        if entry is None:
            # What it could mean comes first: a request goes to something signed
            # in to, a check to something the steps change.
            likely = [e["name"] for e in whole if act.get("request") and e.get("url") and doors(e, by_id)["login"]]
            likely += [s["on"] for s in plan["steps"] if what.startswith("Check") and I.pick(everything, s["on"])]
            names = ", ".join(f"“{n}”" for n in dict.fromkeys(likely + [e["name"] for e in whole])) or "nothing yet"
            raise PlanRefused(f"{what} is on “{act['on'][:60]}”, which is not the name of a thing on the map. Write one of "
                              f"these there instead: {names[:900]}.")
        ways = doors(entry, by_id)
        out = {**act, "entry": entry}
        if act.get("do"):
            if ways["commands"] is None:
                raise PlanRefused(_no_commands(entry, what))
            out["machine"] = ways["commands"]
            out["root"] = bool(ways["commands"].get("host_root") and _ROOT.search(act["do"]))
        elif act.get("request"):
            from src import infra_gear as G
            shut = G.never_changed(entry, act["request"])       # `B2904`: a server's own controller is only looked at
            if shut:
                raise PlanRefused(f"{what} can't be done from here. {shut}")
            if not entry.get("url"):
                signs_in = [f"“{e['name']}”" for e in whole if e.get("url") and doors(e, by_id)["login"]][:6]
                raise PlanRefused(f"{what} is a web request, and “{entry['name']}” has no web address on the map (an "
                                  "address and a port)." + (f" These have one and a login: {', '.join(signs_in)}."
                                                            if signs_in else ""))
            out["login"] = ways["login"]
            if any(s in R.slots(act["request"]) for s in R.LOGIN_SLOTS) and not ways["login"]:
                raise PlanRefused(f"{what} signs in to “{entry['name']}”, and no login is linked to it for that "
                                  "address. The person drags one onto it on the Network page.")
        return out

    steps = []
    for n, step in enumerate(plan["steps"], 1):
        s = _on(step, f"Step {n}")
        if step.get("undo"):
            s["undo"] = _on({"on": step["on"], **step["undo"]}, f"The undo of step {n}")
        s["timer"] = bool(step.get("do") and step.get("undo", {}).get("do") and _risky(step))
        if s["timer"] and s["root"] != s["undo"]["root"] and not going_back:
            raise PlanRefused(f"Step {n} has a timer on “{s['machine']['name']}”, which runs it and its undo from one account. "
                              "Write `sudo -n` in both or in neither.")
        steps.append(s)
    checks = [_on(c, f"Check {n}") for n, c in enumerate(plan["check"], 1)]
    from src import infra_gear as G
    for n, c in enumerate(checks, 1):       # `B2904`
        if c.get("request") and not G.only_looks(c["entry"], c["request"]):
            raise PlanRefused(f"Check {n} only looks, and {c['request']['method']} {c['request']['path'][:80]} can change something on "
                              f"“{c['entry']['name']}”. Its request is a GET, or what its maker asks with.")
    return new, steps, checks


def _target(act: Dict[str, Any], new: bool) -> str:
    """What one act stands on, for comparing with what a card showed: never
    shown, so a digest. Something the plan adds has no id until it is there."""
    e, machine, login = act["entry"], act.get("machine") or {}, act.get("login") or {}
    spoken = e["url"] if login or e.get("scheme") else [e["at"], e["port"]]
    stands = [I.key_of(e["name"]) if new else e["id"], spoken, machine.get("host"), machine.get("at"),
              login.get("id") or login.get("label")]
    return hashlib.sha256(json.dumps(stands).encode()).hexdigest()[:24]


def _acts(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [a for s in steps for a in (s, s.get("undo")) if a] + checks


def targets(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> List[List[Any]]:
    """`[is it new, digest, may it be root]` for every step, undo and check, in
    order."""
    return [[bool(a["entry"].get("ghost")), _target(a, bool(a["entry"].get("ghost"))), bool(a.get("root"))]
            for a in _acts(steps, checks)]


def _moved(seen: Any, acts: List[Dict[str, Any]]) -> Optional[str]:
    """The sentence for what is not what the card showed, or None."""
    if not isinstance(seen, list) or len(seen) != len(acts):
        return "This plan was not shown on a card, so it does not run."
    for (new, digest, root), a in zip(seen, acts):
        if a.get("root") and not root:
            return (f"“{a['machine']['name']}” lets a plan run any command as root now, and did not when you saw this "
                    "plan. Ask for the plan again and look at it.")
        if _target(a, new) != digest:
            return (f"“{a['entry']['name']}” is not what it was when you saw this plan: its address, its login or the "
                    "machine under it is another now. Ask for the plan again and look at it.")
    return None


def _no_commands(entry: Dict[str, Any], what: str) -> str:
    if entry.get("host"):
        return (f"{what} runs a command on “{entry['name']}”, which this account may look at and not change. Its owner "
                "lets them in Settings → Host access.")
    return (f"{what} runs a command on “{entry['name']}”, and Apollo has no way into it or anything it runs inside. The "
            "person opens one with “Let Apollo in” on the Network page" + (
                ", or use a request to its web API." if entry.get("url") else "."))


def _where(act: Dict[str, Any]) -> str:
    """Where one act goes, beside it on the card: the machine when it is not the
    thing itself, or the address and the login's name."""
    if act.get("do"):
        machine = act["machine"]
        return ", ".join([f"on “{machine['name']}”"] * (machine["id"] != act["entry"]["id"])
                         + ["as root"] * bool(_ROOT.search(act["do"])))
    if not act.get("request"):
        return ""
    return f"to {act['entry']['url']}" + (f", signed in with “{act['login']['label']}”" if act.get("login") else "")


def card(plan: Dict[str, Any], whole: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the approval card and the drawing show: everything the yes is for."""
    new, steps, checks = fit(plan, whole)
    by_id = {e["id"]: e for e in whole + new}
    rows = []
    logins = list(dict.fromkeys(a["login"]["label"] for a in _acts(steps, checks) if a.get("login")))
    for s in steps:
        risky = _risky(s)
        rows.append({
            "on": s["entry"]["name"], "id": s["entry"]["id"], "command": say(s), "why": s.get("why", ""), "tag": tag(s),
            "where": _where(s),
            "undo": say(s["undo"]) if s.get("undo") else "",
            "note": ("Puts itself back if Pantheon can't get in after it." if s["timer"] else
                     "If this cuts Pantheon off from it, it can't be put back from here." if risky else ""),
        })
    root = list(dict.fromkeys(a["machine"]["name"] for a in _acts(steps, checks) if a.get("root")))
    no_way_back = [n for n, s in enumerate(steps, 1) if not s.get("undo")]
    return {
        "kind": "infra_plan", "title": plan["title"], "steps": rows, "logins": logins,
        "adds": [{"name": e["name"], "id": e["id"], "inside": e["inside"], "kind": e["shown_kind"], "port": e["port"],
                  "at": e["at"], "inside_name": by_id[e["inside"]]["name"] if e["inside"] else ""} for e in new],
        "checks": [c["entry"]["name"] + (f": {say(c)}" + (f" {_where(c)}" if _where(c) else "")
                                         if c.get("do") or c.get("request") else " is up") for c in checks],
        "targets": targets(steps, checks),
        "root": (f"On {' and '.join(f'“{n}”' for n in root)} you let a plan run any command as root, so what you see here is "
                 "the only check." if root else ""),
        "back": ("If a step or a check fails, the steps before it are put back."
                 + (f" Step{'s' if len(no_way_back) > 1 else ''} {', '.join(map(str, no_way_back))} can't be: no way was "
                    "given." if no_way_back else "")),
        "approve_label": "Go",
    }


# ── what is kept ─────────────────────────────────────────────────────────────

def _db(work: Callable[[Any], Any]) -> Any:
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        return work(db)
    finally:
        db.close()


def _map(db, owner: Optional[str], agent: Optional[str]) -> List[Dict[str, Any]]:
    from src.agent_tools.hosts_tools import _admin
    return I.entries(db, owner, admin=_admin(owner), agent=agent, for_agent=True, login_ids=True)


def shown(plan: Dict[str, Any], owner: Optional[str]) -> Dict[str, Any]:
    """The card for `plan`, against `owner`'s map as it is now."""
    return card(plan, _db(lambda db: _map(db, owner, None)))


def _keep(plan_id: str, **fields: Any) -> None:
    from core.database import InfraPlan

    def work(db):
        row = db.query(InfraPlan).filter(InfraPlan.id == plan_id).first()
        if row is not None:
            for k, v in fields.items():
                setattr(row, k, json.dumps(v) if k in ("results", "saved", "made") else v)
            db.commit()
    _db(work)


def _begin(owner: Optional[str], session_id: Optional[str], plan: Dict[str, Any], shown: Dict[str, Any]) -> str:
    from core.database import InfraPlan
    plan_id = uuid.uuid4().hex

    def work(db):
        acct = I.account(owner)
        db.add(InfraPlan(id=plan_id, account=acct, session_id=str(session_id or ""), title=plan["title"],
                         plan=json.dumps(plan), card=json.dumps(shown), state="running"))
        old = (db.query(InfraPlan.id).filter(InfraPlan.account == acct)
               .order_by(InfraPlan.created_at.desc(), InfraPlan.id).offset(PLANS_KEPT).all())
        if old:
            db.query(InfraPlan).filter(InfraPlan.id.in_([o[0] for o in old])).delete(synchronize_session=False)
        db.commit()
    _db(work)
    return plan_id


#: Plans this process is running now. A row that says running and is not here
#: was cut off: the chat was stopped, or Pantheon was.
_running: Dict[str, bool] = {}


def _to_undo(row: Dict[str, Any]) -> bool:
    """A step that ran and was not put back: `ran` is one that did what it does
    and still ended badly, because its answer lacked a value to save."""
    return bool(row.get("step")) and bool(row["ok"] or row.get("ran")) and row.get("back") != "done"


def _now() -> datetime:
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


#: Longer than any step may take between two notes, and since when this process
#: could have been writing them.
_QUIET = timedelta(minutes=6)
_BEGAN = _now()


def _live(row: Any) -> bool:
    """Whether a plan is being carried out: here, or by another copy of Pantheon
    on the same database, which writes down every step as it goes."""
    if row.state not in ("running", "undoing"):
        return False
    return row.id in _running or (row.updated_at > _BEGAN and row.updated_at > _now() - _QUIET)


def _public(row: Any) -> Dict[str, Any]:
    results = json.loads(row.results or "[]")
    state = "running" if _live(row) else "stopped" if row.state in ("running", "undoing") else row.state
    return {"id": row.id, "title": row.title, "state": state, "session_id": row.session_id,
            "card": json.loads(row.card or "{}"), "results": results, "said": row.said or "",
            "can_put_back": state in ("done", "stopped", "failed") and any(_to_undo(r) and r.get("undo") for r in results),
            "at": row.created_at.isoformat() + "Z" if row.created_at else None}


def listing(db, owner: Optional[str], limit: int = 10) -> List[Dict[str, Any]]:
    """The newest plans that ran, newest first."""
    from core.database import InfraPlan
    return [_public(r) for r in db.query(InfraPlan).filter(InfraPlan.account == I.account(owner))
            .order_by(InfraPlan.created_at.desc(), InfraPlan.id).limit(limit).all()]


def waiting(owner: Optional[str]) -> List[Dict[str, Any]]:
    """The plans that wait for this person's yes, as cards for the drawing: each
    the very card its chat shows, taken when it was made."""
    from src.tool_approvals import tool_approval_store
    out = []
    for p in tool_approval_store.pending_for(owner, "infra"):
        if not p.shown:
            continue
        out.append({"id": p.approval_id, "title": p.shown["title"], "state": "waiting", "session_id": p.session_id,
                    "card": p.shown, "results": [], "said": "", "can_put_back": False, "held": p.held_by_run,
                    "expires_at": p.expires_at})
    return out


_SUDO = re.compile(r"(?:^|[;&|(]\s*)sudo((?:\s+-[a-zA-Z]+)*)\s+([^;&|()<>]+)")


def _root_problem(host: Dict[str, Any], act: Dict[str, Any]) -> Optional[str]:
    """A command run as root that this machine would refuse, before anything
    runs: its change account may run as root only the lines its owner listed
    (`host_ssh.elevate_of`), so a plan would stop there halfway."""
    from src import host_ssh as S
    if host.get("backend") not in ("ssh", "tailscale") or act.get("root"):
        return None
    name, command = act["machine"]["name"], act["do"]

    def _same(line: str) -> str:
        first, _, rest = " ".join(line.split()).partition(" ")
        return f"{first.rsplit('/', 1)[-1]} {rest}".strip()
    may = [_same(line) for line in S.elevate_of(host)]
    for _, line in _SUDO.findall(command):
        if _same(line) not in may:
            return (f"“{line.strip()[:200]}” would run as root on “{name}”, which its owner has not allowed. Under “Set up "
                    "again” in its details on the Network page they add that exact line, by its full path, or let the plans "
                    "they approve run any command as root there.")
    return None


# ── running it ───────────────────────────────────────────────────────────────

class _Run:
    """One plan being carried out: where from, as whom, and what was learned."""

    def __init__(self, owner: Optional[str], session_id: Optional[str], agent: Optional[str],
                 station_workspace: Optional[str]):
        self.owner, self.session_id, self.agent, self.station = owner, session_id, agent, station_workspace
        self.admin = False
        self.place: Any = None
        self.saved: Dict[str, str] = {}
        self.secret: List[str] = []           # saved values to keep out of sight
        self.jars: Dict[str, Dict[str, str]] = {}
        self.names: set = set()               # every name a step of the plan saves
        self.pins: Dict[str, Tuple[str, str]] = {}     # entry id -> (vault item id, pinned certificate)
        self.sessions: Dict[str, Dict[str, Any]] = {}  # entry id -> the session opened there (`B2904`)
        self.opened = 0

    async def ready(self, steps: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> Optional[str]:
        """Everything that could stop it, asked before anything changes; the
        sentence, or None."""
        from src import hosts as H
        from src.agent_tools.hosts_tools import _admin
        from src.agent_tools.network_tools import _refusal
        from src.infra_check import From
        self.admin = await asyncio.to_thread(_admin, self.owner)
        acts = [*steps, *(s["undo"] for s in steps if s.get("undo")), *checks]
        for entry in {a["entry"]["id"]: a["entry"] for a in acts if a.get("request")}.values():
            refused = _refusal(entry["at"])
            if refused:
                return refused
        if any(a.get("request") for a in acts) or any(not a.get("do") for a in checks):
            self.place = From(self.owner, self.station)
            problem = await self.place.open()
            if problem:
                return problem
        for a in acts:
            if a.get("login"):
                problem = await asyncio.to_thread(self._login_problem, a)
                if problem:
                    return problem
        for name in dict.fromkeys(a["machine"]["host"] for a in acts if a.get("machine")):
            try:
                host = await asyncio.to_thread(H.pick, name, self.owner, admin=self.admin)
            except H.HostError as e:
                return str(e)
            if not await asyncio.to_thread(H.may_change, host, self.owner, admin=self.admin):
                return (f"This account may not change “{name}”. Its owner, holding “Fix hosts”, or an admin does.")
            here = [a for a in acts if a.get("machine") and a["machine"]["host"] == name]
            for a in here:
                problem = await asyncio.to_thread(_root_problem, host, a)
                if problem:
                    return problem
            # The account a plan is root from, and a timer, are there once the
            # host's setup was run again: asked now, not halfway.
            for root in {bool(a.get("root")) for a in here if a.get("timer") or a.get("root")}:
                problem = await H.guard_problem(host, root=root)
                if problem:
                    return problem
        return None

    def _login_problem(self, act: Dict[str, Any]) -> Optional[str]:
        """Finds the vault item behind a login once, by what the map links: the
        agent's view of the map holds a login's name and never its id."""
        from src import vault as V

        def work(db):
            if V.is_locked(db, self.owner):
                return V.LOCKED_SENTENCE
            whole = I.entries(db, self.owner, admin=self.admin, agent=self.agent, for_agent=True, login_ids=True)
            mine = next((e for e in whole if e["id"] == act["entry"]["id"]), None)
            login = (mine or {}).get("login")
            row = V._find(db, V.account(self.owner), login["id"]) if login else None
            if row is None or not V.may_use(row, self.agent):
                return f"The login for “{act['entry']['name']}” may not be used here any more."
            pin = V.pinned(row).get(V.origin_of(mine["url"]), {}) if mine["url"].startswith("https") else {}
            self.pins[act["entry"]["id"]] = (row.id, str(pin.get("sha256") or ""))
            return None
        return _db(work)

    async def _login(self, entry_id: str) -> Tuple[Dict[str, Any], str]:
        from core.database import SessionLocal
        from src import vault as V
        item, pin = self.pins[entry_id]
        db = SessionLocal()
        try:
            return await V.resolve(db, self.owner, item, by="infra", session=self.session_id, agent=self.agent), pin
        except V.VaultRefused as e:
            raise R.RequestRefused(e.sentence) from None
        finally:
            db.close()

    async def act(self, act: Dict[str, Any], *, timer_undo: str = "") -> Dict[str, Any]:
        """Do one thing: `{ok, said, unknown?, ran?, put_back?}`. Never raises:
        what broke here may have run there, so it is said to be unknown."""
        try:
            return await (self._command(act, timer_undo) if act.get("do") else self._request(act))
        except Exception as e:  # noqa: BLE001 — a plan goes on to its way back, whatever this was
            logger.warning("an infrastructure step broke off", exc_info=True)
            return {"ok": False, "unknown": True, "said": f"It broke off here ({type(e).__name__}), so what it did is not known."}

    async def _command(self, act: Dict[str, Any], timer_undo: str) -> Dict[str, Any]:
        from src import hosts as H
        from src.agent_tools.hosts_tools import _audit
        try:
            command, timer_undo = self._with_saved(act["do"]), self._with_saved(timer_undo)
        except R.RequestRefused as e:
            return {"ok": False, "said": str(e)}
        try:
            host = await asyncio.to_thread(H.pick, act["machine"]["host"], self.owner, admin=self.admin)
        except H.HostError as e:
            return {"ok": False, "said": str(e)}
        root = bool(act.get("root"))
        result = await (H.change_guarded(host, command, timer_undo, root=root) if timer_undo else
                        H.change(host, command, root=root))
        await asyncio.to_thread(_audit, host, self.owner, self.agent, act.get("n", 0), command, result,
                                **({"tier": "root"} if root else {}))
        code = result.get("exit_code")
        ok = not result.get("error") and code == 0
        out = "\n".join(t for t in ((result.get("output") or "").rstrip(), (result.get("stderr") or "").rstrip()) if t)
        said = (str(result.get("error")) if result.get("error") else f"exit {code}") if not ok else ""
        return {"ok": ok, "said": _short("\n".join(t for t in (said, out) if t) or "done"),
                "put_back": bool(result.get("put_back")), "unknown": bool(result.get("unknown") or result.get("timed_out"))}

    def _with_saved(self, command: str) -> str:
        """A command with what earlier steps saved in place of `{name}`: a plain
        id only, so nothing a service answered can add to the command, and never
        a value to keep out of sight. Any other braces are the command's own."""
        for name in self.names | set(self.saved):
            if f"{{{name}}}" in command:
                value = self.saved.get(name)
                if value is None:
                    raise R.RequestRefused(f"Nothing is known for {{{name}}}: it was not kept, or no step got that far.")
                if value in self.secret or not R.PLAIN.match(value):
                    raise R.RequestRefused(f"What came back for “{name}” is not a plain id, so it was not put in a "
                                           "command.")
                command = command.replace(f"{{{name}}}", value)
        return command

    async def _signed(self, entry: Dict[str, Any], req: Dict[str, Any], login: Optional[Dict[str, Any]],
                      pin: str) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """The request, and the login, with the sign-in this maker wants where it says
        none itself (`src/infra_gear.py`, `B2904`): a header for a key, or a session
        opened once and ended with the run."""
        from src import infra_gear as G
        req = await asyncio.to_thread(G.dressed, entry, req)
        how = await asyncio.to_thread(G.sign_in, entry) if login and not R.explicit(req, self.saved) else None
        if how is None:
            return req, login
        name, sign = how
        is_key = login.get("kind") == "key"
        carry = sign.key if is_key else sign.login
        carry = carry(login) if callable(carry) else carry
        if carry and "{basic}" in str(carry):       # a key in two halves, sent as a name and a password
            return req, {**login, "kind": "login"}
        if carry is None and sign.first and (not is_key or "{user}" not in str(sign.first)):
            session = self.sessions.get(entry["id"]) or await self._open(entry, name, sign, login, pin, req)
            carry = self._carrying(session, writes=req["method"] not in R.READS)
            if session["open"]:
                login = None
        return ({**req, "headers": {**carry, **(req.get("headers") or {})}} if carry else req), login

    @staticmethod
    def _carrying(session: Dict[str, Any], *, writes: bool) -> Dict[str, str]:
        sign = session["sign"]
        if session["open"]:
            return {}
        return {h: R._SLOT.sub(lambda m: "{" + session["slots"][m.group(1)] + "}", v)
                for h, v in {**sign.then, **(sign.writes if writes else {})}.items()}

    async def _open(self, entry: Dict[str, Any], name: str, sign: Any, login: Dict[str, Any], pin: str,
                    req: Dict[str, Any]) -> Dict[str, Any]:
        """One session with one thing, for as long as this run: what opens it is fixed in
        `infra_gear.SIGN_INS`, and what it gives is kept out of sight."""
        from src import infra_gear as G
        user = login.get("username") or ""
        who = {**login, "username": f"{user}@pam" if sign.pam and user and "@" not in user else user}
        first = G.dressed(entry, R.parse(sign.first(req) if callable(sign.first) else sign.first))
        got = await R.send(self.place, entry, first, login=who, pin=pin, hidden=self.secret, cookies={})
        self.secret += [h for h in got["hidden"] if h not in self.secret]
        no = None if not got["ok"] else G.failed_inside(got["body"])
        if not got["ok"] or no:
            from src.vault import scrub
            raise R.RequestRefused(f"“{entry['name']}” did not take the login “{login.get('label') or name}”: "
                                   + scrub(no or f"HTTP {got['status']} {got['text'][:200]}", self.secret))
        self.jars.setdefault(entry["id"], {}).update(got["cookies"])
        session = {"slots": {}, "entry": entry, "sign": sign, "pin": pin, "open": False}
        self.opened += 1
        for word, path in sign.keep.items():
            try:
                value = got["heads"].get(path[7:].lower(), "") if path.startswith("header:") else R.dig(got["body"], path)
            except R.RequestRefused:
                value = ""
            if not value:
                if sign.open_door and '"valid":true' in got["body"].replace(" ", ""):
                    session["open"] = True      # it has no password set, and says so
                    break
                raise R.RequestRefused(f"“{entry['name']}” took the login and gave no session, so nothing more was asked of it.")
            slot = f"session_{self.opened}_{word}"
            self.saved[slot], session["slots"][word] = value, slot
            self.secret.append(value)
        self.sessions[entry["id"]] = session
        return session

    async def close(self) -> None:
        """End every session this run opened. One that does not end runs out by itself."""
        while self.sessions:
            _, s = self.sessions.popitem()
            if not s["sign"].last or s["open"]:
                continue
            try:
                from src import infra_gear as G
                req = G.dressed(s["entry"], R.parse(s["sign"].last))
                req["headers"] = {**(req.get("headers") or {}), **self._carrying(s, writes=True)}
                await R.send(self.place, s["entry"], req, pin=s["pin"], saved=self.saved, hidden=self.secret, cookies=self.jars.get(s["entry"]["id"]))
            except Exception:  # noqa: BLE001 — the work is done; the session ends on its own
                logger.debug("a session was not ended", exc_info=True)

    async def _request(self, act: Dict[str, Any]) -> Dict[str, Any]:
        from src.events import record_access_audit
        entry, req = act["entry"], act["request"]
        jar = self.jars.setdefault(entry["id"], {})
        got: Dict[str, Any] = {}
        try:
            login, pin = await self._login(entry["id"]) if act.get("login") else (None, "")
            req, login = await self._signed(entry, req, login, pin)
            got = await R.send(self.place, entry, req, login=login, pin=pin, saved=self.saved, hidden=self.secret,
                               cookies=jar)
            jar.update(got["cookies"])
            self.secret += [h for h in got["hidden"] if h not in self.secret]
            if got["ok"] and act.get("look") is None and req["method"] not in R.READS:
                from src import infra_gear as G
                no = G.failed_inside(got["body"])
                if no:      # it answered 200 and says inside that it did not do it
                    got = {**got, "ok": False, "text": f"it says it failed: {R.shown(no, self.secret)}"}
            saved = {}
            if got["ok"]:
                for name, path in (req.get("save") or {}).items():
                    value = R.dig(got["body"], path)
                    self.saved[name] = value
                    if R.is_secret(name, path, value) or any(h in value for h in self.secret):
                        self.secret.append(value)
                    else:
                        saved[name] = value
            status = f"HTTP {got['status']}" if got["status"] else ""
            more = f", sent on to {got['location']}, which was not followed" if got["location"] and not got["ok"] else ""
            from src.vault import scrub
            said = got["text"]
            if act.get("look") is not None and got["ok"]:
                said = R.answered(got["body"], self.secret, find=act["look"])
            result = {"ok": got["ok"], "said": _short(scrub(f"{status}{more} {said}".strip(), self.secret), R.SHOWN_MAX + 400 if act.get("look") is not None else SAID_MAX),
                      "unknown": got["unknown"], "saved": saved}
        except R.RequestRefused as e:
            # A value that was not in the answer comes after the request ran, so
            # that step is one to put back.
            result = {"ok": False, "said": f"It ran. {e}" if got.get("ok") else str(e), "ran": bool(got.get("ok"))}
        await asyncio.to_thread(
            record_access_audit, "infra_request", actor=self.owner or "", actor_id=str(self.agent or ""),
            subject="infra", subject_id=entry["id"],
            detail={"name": entry["name"], "to": entry["url"], "request": f"{req['method']} {req['path']}"[:300],
                    "login": (act.get("login") or {}).get("label") or "", "answered": got.get("status"),
                    "approved_by": self.owner or "", "error": "" if result["ok"] else result["said"][:300]})
        return result

    async def check(self, c: Dict[str, Any]) -> Dict[str, Any]:
        """One proof: the thing is up, or the command or page says so."""
        from src.infra_check import _one
        if not c.get("do") and not c.get("request"):
            got = await _one(self.place, {**c["entry"], "address": c["entry"]["at"]})
            return {"ok": got["state"] == "up", "said": _short(got["said"])}
        got = await self.act(c)
        if got["ok"] and c.get("expect") and c["expect"].lower() not in got["said"].lower():
            return {"ok": False, "said": _short(f"It does not say “{c['expect']}”: {got['said']}")}
        return got


def _short(text: str, most: int = SAID_MAX) -> str:
    text = str(text)
    return text if len(text) <= most else text[:most] + f"… ({len(text) - most} more characters)"



async def carry_out(plan: Dict[str, Any], *, owner: Optional[str], seen: Any, session_id: Optional[str] = None,
                    agent: Optional[str] = None, station_workspace: Optional[str] = None) -> Dict[str, Any]:
    """Run an approved plan. `{ok, text, plan}`; `text` is what the model reads.
    `seen` is the card's `targets`: what the yes was for."""
    whole = await asyncio.to_thread(_db, lambda db: _map(db, owner, agent))
    _, steps, checks = fit(plan, whole)
    run = _Run(owner, session_id, agent, station_workspace)
    run.names = _saves(plan)
    problem = _moved(seen, _acts(steps, checks))
    if problem and agent:
        _, theirs, looks = fit(plan, await asyncio.to_thread(_db, lambda db: _map(db, owner, None)))
        if _moved(seen, _acts(theirs, looks)) is None:
            problem = ("The person let other agents use a login this plan signs in with, and not this one. They change that "
                       "on the login, in Settings → Vault.")
    problem = problem or await run.ready(steps, checks)
    if problem:
        return {"ok": False, "text": f"Nothing was changed. {problem}", "plan": None}
    plan_id = await asyncio.to_thread(_begin, owner, session_id, plan, card(plan, whole))
    _running[plan_id] = True
    results: List[Dict[str, Any]] = []
    try:
        return await _carry(run, plan, steps, checks, plan_id, results)
    except asyncio.CancelledError:
        # The person pressed Stop, or the chat went away. What ran stays as it
        # is, and is written down, so it can be put back by hand or by a press.
        await asyncio.shield(asyncio.to_thread(_keep, plan_id, state="stopped", results=results,
                                               saved=_plain(run), said="Stopped partway. Nothing was put back."))
        raise
    except Exception:
        await asyncio.to_thread(_keep, plan_id, state="stopped", results=results, saved=_plain(run),
                                said="Pantheon broke off partway. Nothing was put back.")
        raise
    finally:
        _running.pop(plan_id, None)
        await run.close()


def _saves(plan: Dict[str, Any]) -> set:
    return {name for s in plan["steps"] for name in ((s.get("request") or {}).get("save") or {})}


async def _carry(run: _Run, plan, steps, checks, plan_id: str, results: List[Dict[str, Any]]) -> Dict[str, Any]:
    async def note(**more):
        await asyncio.to_thread(_keep, plan_id, results=results, saved=_plain(run), **more)

    failed = ""
    for n, s in enumerate(steps, 1):
        row = {"step": n, "on": s["entry"]["name"], "what": say(s), "state": "running", "ok": False}
        results.append(row)
        await note()
        got = await run.act({**s, "n": n}, timer_undo=s["undo"]["do"] if s["timer"] else "")
        row.update({k: v for k, v in got.items() if v not in (False, {}, None) or k == "ok"})
        row["state"] = "done" if got["ok"] else "put_back" if got.get("put_back") else "unknown" if got.get("unknown") else "failed"
        if _to_undo(row) and s.get("undo"):
            row["undo"] = say(s["undo"])
        await note()
        if not got["ok"]:
            failed = f"Step {n} failed" + (": what it did there is not known" if row["state"] == "unknown" else "") + "."
            break
    if not failed:
        for c in checks:
            row = {"check": c["entry"]["name"], "what": say(c) if c.get("do") or c.get("request") else "is it up",
                   "state": "running", "ok": False}
            results.append(row)
            await note()
            got = await run.check(c)
            row.update(ok=got["ok"], said=got["said"], state="done" if got["ok"] else "failed")
            await note()
            if not got["ok"]:
                failed = f"The check on “{c['entry']['name']}” failed."
                break
    if failed:
        stuck, left = await _undo(run, steps, results, note)
        state = "failed" if stuck else "put_back"
        said = f"{failed} {left}"
        await note(state=state, said=said)
        return {"ok": False, "text": _text(plan, results, said), "plan": plan_id}
    made = await asyncio.to_thread(_put_on_map, run, plan)
    said = "Every step ran" + (" and every check passed." if checks else ". Nothing was checked, so look before saying it works.")
    await note(state="done", said=said, made=[m["change"] for m in made if m.get("change")])
    return {"ok": True, "text": _text(plan, results, said + "".join(f" {m['said']}" for m in made)), "plan": plan_id}


def _plain(run: _Run) -> Dict[str, str]:
    return {k: v for k, v in run.saved.items() if v not in run.secret}


async def _undo(run: _Run, steps, results, note) -> Tuple[bool, str]:
    """Put back what was done, last first: whether an undo failed, and how it
    stands now in a sentence."""
    stuck, without, back = [], [], 0
    unknown = [str(r["step"]) for r in results if r.get("step") and r.get("state") == "unknown"]
    for row in reversed([r for r in results if _to_undo(r)]):
        s = steps[row["step"] - 1]
        if not s.get("undo"):
            without.append(str(row["step"]))
            continue
        got = await run.act({**s["undo"], "n": row["step"]})
        row["back"] = "done" if got["ok"] else "failed"
        row["back_said"] = got["said"]
        back += got["ok"]
        if not got["ok"]:
            stuck.append(f"step {row['step']} ({got['said'][:200]})")
        await note()
    said = "What was done was put back." if back else "" if stuck or without or unknown else "Nothing needed putting back."
    if without:
        said += (f" Step{'s' if len(without) > 1 else ''} {', '.join(sorted(without, key=int))} ran and "
                 f"{'have' if len(without) > 1 else 'has'} no way back in the plan.")
    if stuck:
        said += f" Still changed, because putting it back failed: {'; '.join(stuck)}."
    if unknown:
        said += f" Step {', '.join(unknown)} may have changed something and was not put back, so look at it there."
    return bool(stuck or unknown), said.strip()


def _put_on_map(run: _Run, plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The new things, on the map as the card said they would be."""
    out = []

    def work(db):
        for a in plan["add"]:
            whole = I.entries(db, run.owner)
            if any(I.key_of(e["name"]) == I.key_of(a["name"]) for e in whole):
                continue
            inside = I.pick(whole, a.get("inside"))
            a = {**a, "inside": inside["name"]} if inside else a
            try:
                _, change = I.add(db, run.owner, a, by="apollo", via="plan", session_id=run.session_id)
                out.append({"change": change, "said": f"“{a['name']}” is on the map."})
            except I.InfraRefused as e:
                db.rollback()
                out.append({"said": f"“{a['name']}” was not put on the map: {e.sentence}"})
    _db(work)
    return out


def _text(plan: Dict[str, Any], results: List[Dict[str, Any]], said: str) -> str:
    lines = [f"{plan['title']}: {said}"]
    for r in results:
        head = f"{r['step']}. On “{r['on']}”: {r['what']}" if r.get("step") else f"Check on “{r['check']}”: {r['what']}"
        lines.append(f"{head}\n   {r['state'].replace('_', ' ')}" + (f": {r['said']}" if r.get("said") else ""))
        if r.get("back"):
            lines.append(f"   put back: {r['back']}" + (f" ({r['back_said']})" if r["back"] == "failed" else ""))
    left = len(plan["steps"]) - sum(1 for r in results if r.get("step"))
    if left > 0:
        lines.append(f"The {left} step{'s' if left > 1 else ''} after it did not run.")
    return "\n".join(lines)


async def put_back(owner: Optional[str], plan_id: str) -> str:
    """The person's *Put it back* on a plan that ran: its undos, last first, and
    what it put on the map taken off; the sentence that says how it went."""
    from core.database import InfraPlan

    def _row(db):
        row = db.query(InfraPlan).filter(InfraPlan.account == I.account(owner), InfraPlan.id == plan_id).first()
        if row is None:
            raise I.InfraRefused("That plan is not there any more.", 404)
        if _live(row):
            raise I.InfraRefused("It is running now. Wait until it is done.", 409)
        if not _public(row)["can_put_back"]:
            raise I.InfraRefused("There is nothing of it left to put back.", 409)
        return row

    def read(db):
        row = _row(db)
        return (json.loads(row.plan), json.loads(row.results or "[]"), json.loads(row.saved or "{}"),
                json.loads(row.made or "[]"), row.session_id, _map(db, owner, None), json.loads(row.card or "{}"))
    plan, results, saved, made, session_id, whole, shown_card = await asyncio.to_thread(_db, read)
    names = {I.key_of(e["name"]) for e in whole}
    try:
        _, steps, _ = fit({**plan, "add": [a for a in plan["add"] if I.key_of(a["name"]) not in names], "check": []}, whole, going_back=True)
    except PlanRefused as e:
        raise I.InfraRefused(f"It can't be put back from here any more. {e}", 409) from None
    run = _Run(owner, session_id, None, None)
    run.saved, run.names = saved, _saves(plan)
    need = [steps[r["step"] - 1] for r in results if _to_undo(r) and steps[r["step"] - 1].get("undo")]
    for s in need:
        undo = s["undo"]
        used = R.slots(undo["request"]) if undo.get("request") else [n for n in run.names if f"{{{n}}}" in undo["do"]]
        gone = [n for n in used if n not in saved and n not in R.LOGIN_SLOTS]
        if gone:
            raise I.InfraRefused(f"Undoing it on “{s['entry']['name']}” needs {{{gone[0]}}}, a one-time value that was "
                                 "not kept. Ask Apollo to plan the way back.", 409)
    flags = list(zip(shown_card.get("targets") or [], _acts(steps, [])))
    for (_, _, root), a in flags:
        if not root:        # it ran from the account that has the list, and goes back from there
            a["root"] = False
    seen = [t for t, a in flags if any(a is s["undo"] for s in need)]
    problem = _moved(seen, [s["undo"] for s in steps if any(s is n for n in need)])
    if problem:
        raise I.InfraRefused(f"Nothing was changed. {problem}", 409)
    problem = await run.ready([{**s, "timer": False} for s in need], [])
    if problem:
        raise I.InfraRefused(f"Nothing was changed. {problem}", 409)

    def take(db):
        # In one step, so of two presses, or two copies of Pantheon, one puts it
        # back and the other is told so.
        row = _row(db)
        took = db.query(InfraPlan).filter(
            InfraPlan.id == plan_id, InfraPlan.state == row.state, InfraPlan.updated_at == row.updated_at).update(
            {"state": "undoing", "updated_at": _now()}, synchronize_session=False)
        db.commit()
        if not took:
            raise I.InfraRefused("It is being put back already.", 409)
        _running[plan_id] = True
    await asyncio.to_thread(_db, take)
    try:
        async def note(**more):
            await asyncio.to_thread(_keep, plan_id, results=results, **more)
        stuck, said = await _undo(run, steps, results, note)
        off = await asyncio.to_thread(_off_map, owner, made)
        await note(state="failed" if stuck else "put_back", said=said, made=[])
        return f"{said}{off}"
    finally:
        _running.pop(plan_id, None)
        await run.close()


def _off_map(owner: Optional[str], made: List[str]) -> str:
    out: List[str] = []

    def work(db):
        for change in reversed(made):
            try:
                I.undo(db, owner, change)
            except I.InfraRefused as e:
                db.rollback()
                out.append(f" {e.sentence}")
    _db(work)
    return "".join(out)


def _other_way(owner: Optional[str], agent: Optional[str], name: str) -> str:
    """Where a refused `read` belongs: a command for the machine itself is a question
    to `host`."""
    entry = I.pick(_db(lambda db: _map(db, owner, agent)), name)
    if not entry or not entry.get("host"):
        return ""
    return (f" `read` asks a web API. To ask the machine itself: `host` with action “diagnose”, host “{entry['name']}” and a verb like "
            "“failed”, “service”, “journal” or “disk”.")


def early(content: Any, owner: Optional[str]) -> Optional[str]:
    """`B2907`. Why a plan can't run, before a card is shown for it: a yes to something
    that is then refused teaches a person to press yes, and leaves the model that wrote
    it nothing to put right. The sentence, or None."""
    from src.agent_tools.infra_tools import card_summary, parse_args
    args, problem = parse_args(content)
    if problem:
        return problem
    return (card_summary(content, owner) or {}).get("problem") if args["action"] == "change" else None


async def read_one(owner: Optional[str], name: str, raw: Any, *, session_id: Optional[str] = None,
                   agent: Optional[str] = None, station_workspace: Optional[str] = None) -> str:
    """`infra read`: ask a thing's own web API something, signed in with the
    login linked to it. A GET, so it only looks; what it says, for the model."""
    from src import infra_gear as G
    try:
        find = " ".join(str(raw.get("find") or "").split())[:100] if isinstance(raw, dict) else ""
        req = R.parse(raw)
        req.pop("save", None)
        plan = {"title": "read", "steps": [{"on": name, "request": req}], "add": [], "check": []}
        _, steps, _ = fit(plan, await asyncio.to_thread(_db, lambda db: _map(db, owner, agent)))
        if not await asyncio.to_thread(G.only_looks, steps[0]["entry"], req):
            raise R.RequestRefused("`read` only looks, and that request can change something there. Ask it another way, or put it in a "
                                   "`change`, which the person sees first.")
    except (R.RequestRefused, PlanRefused) as e:
        raise I.InfraRefused(str(e).replace("Step 1 is on", "That is").replace("Step 1 is a", "That is a")
                             + await asyncio.to_thread(_other_way, owner, agent, name)) from None
    run = _Run(owner, session_id, agent, station_workspace)
    problem = await run.ready(steps, [])
    if problem:
        raise I.InfraRefused(problem)
    try:
        got = await run.act({**steps[0], "look": find})
    finally:
        await run.close()
    name = steps[0]["entry"]["name"]
    if not got["ok"]:
        sheets = await asyncio.to_thread(G.sheets_for, steps[0]["entry"], owner)
        raise I.InfraRefused(f"“{name}” answered {req['method']} {req['path']} with: {got['said']}"
                             + (f" Its sheet has the paths that work: `use_skill` with name “{sheets[0]['name']}”." if sheets else ""))
    return f"“{name}” answered: {got['said']}"


__all__ = ["PlanRefused", "carry_out", "card", "doors", "early", "fit", "listing", "parse", "put_back", "read_one", "shown", "tag",
           "touches_network", "waiting"]
