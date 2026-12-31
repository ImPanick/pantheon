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

  * **fix** (`B2672`, phase H5) — what was found, the exact commands that
    would fix it, and the diagnose question that proves it worked. It always
    asks: the card shows "Error detected on <host>", the finding, each command
    marked reversible or destructive, and the check, and Approve (or Resolve
    all, for several steps) runs exactly those commands and nothing else. The
    seal binds the whole fix, so an edited command is a new card. Each command
    runs through the host's change gate (`netagent/change.py`: the hold file,
    the guard, the change account), stops at the first that fails, and then
    the check runs. Every step is a row in the hash-chained audit.

  * **playbooks** (`B2678`, phase H7) — a host's named fixes and the
    choices each parameter takes.
  * **play** — a playbook, its parameters and what was found: a fix whose
    commands are the playbook's, rendered from its fixed templates and the
    host's own lists, so every command it can run is known before it is
    proposed. It asks exactly as a fix does, and its card names the playbook.
    It is the only kind of change Autopilot (phase H8) may make.

Offered to a person who holds `can_use_hosts` (every admin does) and may
reach at least one host.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from src.background_tasks import spawn_tracked

TOOL_NAME = "host"
logger = logging.getLogger(__name__)

ACTIONS = ("hosts", "verbs", "diagnose", "fix", "playbooks", "play")
CHANGES = ("fix", "play")
MAX_STEPS = 8
MAX_STEP_CHARS = 2000
MAX_FOUND_CHARS = 300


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
    named = raw.get("host") or raw.get("name") or raw.get("hosts") or ""
    if isinstance(named, list):         # `B2931`: several by name, one question to each
        many = list(dict.fromkeys(str(n).strip() for n in named if str(n).strip()))
        if action == "diagnose" and len(many) > 1:
            out["many"] = many
        elif len(many) > 1:
            return {}, f"`{action}` is for one host at a time. The same change on many machines is one plan with “each” (`infra` change)."
        named = many[0] if many else ""
    host = str(named).strip()
    if host:
        out["host"] = host
    if action == "fix":
        return _parse_fix(raw, out)
    if action == "play":
        return _parse_play(raw, out)
    if action == "playbooks" and not out.get("host"):
        return {}, "`playbooks` needs “host”: which host's playbooks to list."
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
                return {}, ("“arg” is one word: a service, a container, a disk, an address, an address and port, "
                            "or a time back like 6h.")
            # `B2902`. `connects 10.0.0.5` with the port beside it is one place said in two.
            port = str(raw.get("port") or "").strip()
            if port.isdigit() and not arg.endswith(f":{port}"):
                arg = f"[{arg}]:{port}" if ":" in arg else f"{arg}:{port}"
            out["arg"] = arg
    return out, None


def _parse_fix(raw: Dict[str, Any], out: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """A fix: the finding, one to eight commands, and the check."""
    if not out.get("host"):
        return {}, "`fix` needs “host”: the host to change."
    found = " ".join(str(raw.get("found") or raw.get("finding") or "").split())
    if not found:
        return {}, ("`fix` needs “found”: one line saying what is wrong and the evidence, like "
                    "“/var at 94%, full in about 6 hours”.")
    out["found"] = found[:MAX_FOUND_CHARS]
    steps = raw.get("steps") or raw.get("commands")
    if isinstance(steps, str):
        steps = [steps]
    if not isinstance(steps, list) or not steps:
        return {}, "`fix` needs “steps”: the exact commands, in order, as a list."
    clean = []
    for step in steps:
        text = step.get("command") if isinstance(step, dict) else step
        text = str(text or "").strip()
        if not text or "\n" in text or "\r" in text or len(text) > MAX_STEP_CHARS:
            return {}, (f"Each step is one command on one line, at most {MAX_STEP_CHARS} characters; "
                        "split a script into steps.")
        if text.startswith("@"):
            return {}, "Each step is a command, and none starts with “@”."
        clean.append(text)
    if len(clean) > MAX_STEPS:
        return {}, f"A fix has at most {MAX_STEPS} steps; propose the first ones and the rest after."
    out["steps"] = clean
    check = raw.get("check")
    if check:
        if isinstance(check, str):
            words = check.split()
            check = {"verb": words[0], "arg": " ".join(words[1:])} if words else {}
        verb = str((check or {}).get("verb") or "").strip().lower()
        arg = str((check or {}).get("arg") or "").strip()
        if not verb or any(c.isspace() for c in arg):
            return {}, "“check” is a diagnose question: a verb and at most one word, like {\"verb\": \"disk\"}."
        out["check"] = {"verb": verb, "arg": arg}
    return out, None


def _parse_play(raw: Dict[str, Any], out: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """`B2678`. A playbook by name, its parameters, and what was found."""
    if not out.get("host"):
        return {}, "`play` needs “host”: the host to fix."
    book = str(raw.get("playbook") or "").strip()
    if not book or len(book) > 60:
        return {}, "`play` needs “playbook”: one of the host's playbooks. `playbooks` lists them."
    out["playbook"] = book
    params = raw.get("params") or {}
    if not isinstance(params, dict) or len(params) > 4 or not all(
            isinstance(v, (str, int)) and len(str(v)) <= 64 for v in params.values()):
        return {}, "“params” is an object of the playbook's parameters and the choice for each."
    out["params"] = {str(k): str(v) for k, v in params.items()}
    found = " ".join(str(raw.get("found") or raw.get("finding") or "").split())
    if not found:
        return {}, ("`play` needs “found”: one line saying what is wrong and the evidence, like "
                    "“nginx failed at 03:12, the site answers 502”.")
    out["found"] = found[:MAX_FOUND_CHARS]
    return out, None


def rendered(args: Dict[str, Any], host: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], Optional[str]]:
    """`B2678`. A `play` as the fix it is: its steps and check from the
    playbook, for the host named (or `host`, as the run resolved it)."""
    from src import host_playbooks as P
    from src import hosts as H
    if host is None:
        host = H.load_by_name(args.get("host"))
    if host is None:
        return {}, f"No host is called “{args.get('host')}”."
    try:
        book, steps, check = P.render(host, args["playbook"], args.get("params"))
    except P.PlaybookError as no:
        return {}, str(no)
    return dict(args, steps=steps, check=check, title=book["title"],
                playbook_id=book.get("id") or book.get("name"), destructive=bool(book["destructive"])), None


def destroys(command: str) -> bool:
    """Whether it is known to delete or end something, or can't be read. The
    same reading the approval gate uses."""
    from src.tool_capabilities import _command_reading
    return _command_reading("bash", command)[0] is not None


def step_tag(command: str, way_back: bool = False) -> str:
    """`reversible` only for a command known to be (`src/step_undo.py`), or a
    known program's with a way back beside it on the card (`way_back`);
    `destructive` for every other, one nobody has listed included."""
    from src.step_undo import can_be_undone, is_known
    if destroys(command):
        return "destructive"
    return "reversible" if can_be_undone(command) or (way_back and is_known(command)) else "destructive"


NOT_THEIRS = "This account may not change “{name}”. Its owner, holding “Fix hosts”, or an admin approves fixes."


def _with_sudo(args: Dict[str, Any], host: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A fix with `sudo -n` where only root can do a step and it left the word out (`B2917`):
    written by Pantheon before the card is drawn, so the yes is for it, and not sent back to
    a model that then asks the person in words instead (`B3040`)."""
    from src import hosts as H
    if args["action"] != "fix" or (host or {}).get("backend") not in ("ssh", "tailscale"):
        return args
    return {**args, "steps": [H.as_root(s) for s in args["steps"]]}


def card_summary(content: Any, owner: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """What the approval card shows for a fix (`B2672`): the header, the
    finding, each step with its tag, and the check. None for anything else. With the
    `owner` it is for, also what it lacks and they may give (`B3040`)."""
    args, problem = parse_args(content)
    if problem or args.get("action") not in CHANGES:
        return None
    playbook = None
    if args["action"] == "play":
        args, problem = rendered(args)
        if problem:
            return None
        playbook = {"name": args["playbook"], "title": args["title"], "params": args.get("params") or {}}
    else:
        from src import hosts as H
        args = _with_sudo(args, H.load_by_name(args.get("host")))
    check = args.get("check")
    tags = ["destructive" if (playbook and args.get("destructive")) else step_tag(c) for c in args["steps"]]
    asks = _asks(args, owner) if owner and args["action"] == "fix" else []
    return {**({"asks": asks} if asks else {}), "kind": "host_fix", "title": f"Error detected on {args['host']}: {args['found']}",
            "host": args["host"], "found": args["found"], "playbook": playbook,
            "steps": [{"command": c, "tag": t} for c, t in zip(args["steps"], tags)],
            "check": f"{check['verb']} {check['arg']}".strip() if check else "",
            "approve_label": "Allow and go" if asks else "Resolve all" if len(args["steps"]) > 1 else "Approve"}


def _asks(args: Dict[str, Any], owner: str) -> List[Dict[str, Any]]:
    from src import access_asks as Q
    from src import hosts as H
    admin = _admin(owner)
    try:
        return Q.for_fix(H.pick(args.get("host"), owner, admin=admin), args["steps"], owner, admin=admin)
    except (H.HostError, Q.NotTheirs):
        return []       # `early` says why, before any card


def early(content: Any, owner: Optional[str]) -> Optional[str]:
    """`B2907`. Why a fix can't run, before a card is shown for it, or None: it is not
    one, no such host is theirs, or this account may not change it."""
    from src import hosts as H
    args, problem = parse_args(content)
    if problem:
        return problem
    if args["action"] not in CHANGES or not H.may_use(owner):
        return None                     # said by the tool itself, which asks nobody first
    admin = _admin(owner)
    try:
        host = H.pick(args.get("host"), owner, admin=admin, look=False)
    except H.HostError as exc:
        return str(exc)
    if host is None:
        return "That host is not here any more."
    if args["action"] == "play":
        problem = rendered(args, host)[1]
        if problem:
            return problem
    if not H.may_change(host, owner, admin=admin):
        return NOT_THEIRS.format(name=host["name"])
    if args["action"] == "fix":
        from src import access_asks as Q
        try:
            Q.for_fix(host, _with_sudo(args, host)["steps"], owner, admin=admin)
        except Q.NotTheirs as no:
            return Q.WhoCan(no)
    return None


def describe(args: Dict[str, Any]) -> str:
    action = args.get("action")
    if action == "hosts":
        return "list the hosts"
    where = f" on {args['host']}" if args.get("host") else ""
    if action == "verbs":
        return f"list the diagnose questions{where}"
    if action == "fix":
        n = len(args.get("steps") or [])
        return f"fix{where}: {args.get('found')} ({n} command{'s' if n != 1 else ''})"
    if action == "play":
        params = " ".join(f"{k}={v}" for k, v in (args.get("params") or {}).items())
        return f"play {args.get('playbook')}{(' ' + params) if params else ''}{where}: {args.get('found')}"
    if action == "playbooks":
        return f"list the playbooks{where}"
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
    from netagent.diag import PERSONS
    area = None
    for v in (v for v in listed or [] if v.get("verb") not in PERSONS):
        if v.get("area") and v["area"] != area:       # a table from before `B2902` names no area
            area = v["area"]
            lines.append(f"{area}:")
        arg = f" [{v.get('arg')}: {v.get('arg_words')}{'' if v.get('required') else ', optional'}]" \
            if v.get("arg") else ""
        lines.append(f"- {v.get('verb')}{arg}: {v.get('says')}")
    return "\n".join(lines)


def _diagnostic_exit(result: Dict[str, Any], verb: str) -> int:
    """A response can carry a timeout or refusal without an error string."""
    if result.get("timed_out"):
        return 124
    if result.get("exit_code"):
        return result["exit_code"]
    if verb == "uptime" and not (result.get("output") or "").strip():
        return 1
    if not verb and "verbs" not in result:
        return 1
    return int(bool(result.get("error") or result.get("refused") or result.get("allowed") is False))


def answer_text(name: str, verb: str, arg: str, result: Dict[str, Any]) -> str:
    asked = f"{verb} {arg}".strip()
    code = _diagnostic_exit(result, verb)
    head = f"“{name}” answered {asked}" if not code else f"“{name}” could not confirm {asked}"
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


#: What says which ones there are, for a question that needs one.
_SAYS_WHICH = {"unit": ("failed", "What failed there"), "container": ("containers", "The containers there"), "interface": ("interfaces", "The interfaces there"),
               "address:port": ("listening", "What listens there")}


async def _which_one(host: Dict[str, Any], args: Dict[str, Any]) -> str:
    """`B2915`, `B2919`. What there is to ask about, where a question about one named none:
    a small model asked “service” five times over and was told five times it needs a name."""
    from netagent import diag as D
    from src import hosts as H
    asked = D.VERBS.get(D.named(args["verb"]))
    if asked is None or args.get("arg") or not asked.arg_required:
        return ""
    if asked.arg in _SAYS_WHICH and asked.name != "connects":
        verb, lead = ("certificates", "The certificates it serves") if asked.name == "certificate" else _SAYS_WHICH[asked.arg]
        got = await H.diagnose(host, verb)
        said = str(got.get("output") or "").strip()
        return f" {lead} (`{verb}`):\n{said[:2000]}" if said and not got.get("error") else ""
    if asked.arg != "disk":
        return ""
    got = await H.diagnose(host, "disks")
    rows = [ln.split() for ln in str(got.get("output") or "").splitlines() if ln[:1].isalnum()]
    disks = [r[0] for r in rows if "disk" in r[1:4]]
    return f" It has {', '.join(disks[:24])}: ask for each." if disks else ""


ALL = ("all", "every", "everything", "*", "all hosts", "every host", "each")
ALL_MAX, ALL_AT_ONCE, ALL_SECONDS, ALL_CHARS = 60, 8, 60.0, 24_000


async def _ask_many(names: list[str], verb: str, arg: str, owner: Optional[str], admin: bool) -> Dict[str, Any]:
    """`B2931`. One question to many machines at once: what each answers is under its
    name, those that answer alike are told together, and one that didn't is said to be so."""
    from src import hosts as H
    left, names = names[ALL_MAX:], names[:ALL_MAX]
    gate = asyncio.Semaphore(ALL_AT_ONCE)

    async def ask(name: str) -> Tuple[str, bool, str]:
        async with gate:
            try:
                host = await asyncio.to_thread(H.pick, name, owner, admin=admin, look=True)
                got = await asyncio.wait_for(H.diagnose(host, verb, arg), ALL_SECONDS)
            except H.HostError as exc:
                return name, False, str(exc)
            except asyncio.TimeoutError:
                return name, False, "it did not answer in time"
        if got.get("error"):
            return name, False, str(got["error"])
        said = "\n".join(t for t in ((got.get("output") or "").strip(), (got.get("stderr") or "").strip()) if t) or "nothing to show"
        code = _diagnostic_exit(got, verb)
        if code:
            why = "timed out" if got.get("timed_out") else f"exit {code}"
            return name, False, f"{why}: {said}"
        return name, True, said
    got = await asyncio.gather(*(ask(n) for n in names))
    alike: Dict[str, list[str]] = {}
    for name, ok, said in got:
        if ok:
            alike.setdefault(said, []).append(name)
    room = max(600, ALL_CHARS // max(1, len(alike)))
    out = [f"Asked {len(names)} machines “{f'{verb} {arg}'.strip()}”."]
    for said, who in alike.items():
        cut = said if len(said) <= room else said[:room].rsplit("\n", 1)[0] + "\n(cut here: ask this one alone for all of it)"
        out.append(f"{', '.join(who)}:\n{cut}")
    missing = [f"{name} ({said[:200]})" for name, ok, said in got if not ok]
    if missing:
        out.append("No answer from: " + "; ".join(missing) + ". Say so: how these are is not known.")
    if left:
        out.append(f"Not asked this time: {', '.join(left)}.")
    return {"output": "\n\n".join(out), "exit_code": 0 if alike else 1}


async def _ask_next(host: Dict[str, Any], verb: str, result: Dict[str, Any], owner: Optional[str], admin: bool) -> str:
    """`B2915`. The one question that goes with an answer that is true and not the whole
    of it: how full a pool is says nothing of its health, and a guest is backed up by
    what it runs in."""
    from netagent import diag as D
    said, named = str(result.get("output") or ""), D.named(verb)
    if named == "disk" and any(" zfs " in f" {' '.join(ln.split())} " for ln in said.splitlines()):
        return "\n(This is how full they are. Whether a ZFS pool is healthy is `pools`.)"
    if named in ("proxmox", "guests", "cluster") and (result.get("exit_code") not in (0, None) or not said.strip()):
        around = await asyncio.to_thread(_what_it_runs_in, host["name"], owner, admin)
        if around:
            return f"\n(It runs in “{around}” itself: what is about it as a guest, its disks and snapshots too, is asked and changed on “{around}”.)"
    if named == "backups" and said.startswith("no backup runs are known"):
        around = await asyncio.to_thread(_what_it_runs_in, host["name"], owner, admin)
        if around:
            return f"\n(It runs in “{around}”, and a guest is often backed up there: ask “{around}” `backups` too.)"
    return ""


def _what_it_runs_in(host: str, owner: Optional[str], admin: bool) -> str:
    from core.database import SessionLocal
    from src import infra as I
    db = SessionLocal()
    try:
        entries = {e["id"]: e for e in I.entries(db, owner, admin=admin)}
    except Exception:  # noqa: BLE001 — no map to read is nothing to add
        logger.debug("the map was not read for what a host runs in", exc_info=True)
        return ""
    finally:
        db.close()
    at = next((e for e in entries.values() if e.get("host") == host), None)
    while at:
        at = entries.get(at.get("inside"))
        if at and at.get("host") and at["host"] != host:
            return at["name"]
    return ""


async def run_host(content: Any, *, owner: Optional[str],
                   agent_id: Optional[str] = None, shown: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`shown` is the card a person said yes to, for the access they gave with it (`B3040`)."""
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
    if action == "diagnose":
        from netagent import diag as D
        asked = D.VERBS.get(D.named(args["verb"]))
        if asked is not None and asked.arg is None:
            args = {**args, "arg": ""}      # `B2919`: “pools tank”. It tells of all of them, tank among them.
        many = args.get("many")
        if not many and str(args.get("host") or "").lower() in ALL:
            many = [h["name"] for h in await asyncio.to_thread(H.list_hosts, owner, admin=admin, include_disabled=False)]
            if args["host"].lower() in (n.lower() for n in many):
                many = None         # a machine with that very name
        if many:
            return await _ask_many(many, args["verb"], args.get("arg", ""), owner, admin)
    try:
        host = await asyncio.to_thread(H.pick, args.get("host"), owner, admin=admin,
                                       look=action not in CHANGES)
    except H.HostError as exc:
        return {"error": str(exc), "exit_code": 1}
    if host is None:
        return {"error": "That host is not here any more.", "exit_code": 1}
    if action == "playbooks":
        from src import host_playbooks as P
        return {"output": P.text_for(host), "exit_code": 0}
    if action == "play":
        args, problem = rendered(args, host)
        if problem:
            return {"error": problem, "exit_code": 1}
    if action in CHANGES:
        from src import access_asks as Q
        if action == "fix" and (shown or {}).get("steps"):
            args = {**args, "steps": [s["command"] for s in shown["steps"]]}        # what the yes was for, as the card had it
        access = Q.take((shown or {}).get("access_key"), owner)
        try:
            return await _run_fix(host, args, owner=owner, admin=admin, agent_id=agent_id, access=access)
        finally:
            await asyncio.shield(spawn_tracked(Q.over(access)))
    if action == "verbs":
        result = await H.verbs(host)
        if code := _diagnostic_exit(result, ""):
            why = result.get("error") or ("timed out" if result.get("timed_out") else f"exit {code}")
            return {"error": f"“{host['name']}”: could not list diagnostics ({why}).", "exit_code": code}
        return {"output": verbs_text(host["name"], result.get("verbs")), "exit_code": 0}
    result = await H.diagnose(host, args["verb"], args.get("arg", ""))
    if result.get("error"):
        there = await _which_one(host, args)
        return {"error": f"“{host['name']}”: {result['error']}{there}", "exit_code": _diagnostic_exit(result, args["verb"])}
    return {"output": answer_text(host["name"], args["verb"], args.get("arg", ""), result)
            + await _ask_next(host, args["verb"], result, owner, admin),
            "exit_code": _diagnostic_exit(result, args["verb"]), "host": host["name"]}


def _audit(host: Dict[str, Any], owner: Optional[str], agent_id: Optional[str], step: int,
           command: str, result: Dict[str, Any], playbook: Optional[str] = None,
           autopilot: Optional[Dict[str, Any]] = None, tier: str = "change", plan: str = "") -> None:
    """One step of a fix, in the hash-chained audit: the host, the exact
    command, who approved it (the person whose turn ran it), its exit code."""
    from src.events import record_access_audit
    record_access_audit("host_change", actor=owner or "", actor_id=str(agent_id or ""),
                        subject="host", subject_id=str(host.get("id") or ""),
                        detail={"host": host.get("name"), "tier": tier, "step": step,
                                "command": command[:MAX_STEP_CHARS],
                                "approved_by": (f"autopilot (window {autopilot['window_id']}, "
                                                f"turned on by {autopilot['created_by']})"
                                                if autopilot else owner or ""),
                                # "exit", not "exit_code": the audit drops any key with "code" in it.
                                "exit": result.get("exit_code"),
                                "refused": bool(result.get("refused") or result.get("allowed") is False),
                                "error": str(result.get("error") or "")[:300],
                                **({"playbook": playbook} if playbook else {}), **({"plan": plan} if plan else {})})


async def _run_fix(host: Dict[str, Any], args: Dict[str, Any], *, owner: Optional[str], admin: bool,
                   agent_id: Optional[str], access: Any = None) -> Dict[str, Any]:
    """The approved fix: each step through the host's change gate, in order,
    stopping at the first that fails; then the check. `access` (`B3040`): what the person
    let it run as root with their yes, and nothing but that."""
    from src import hosts as H
    if not await asyncio.to_thread(H.may_change, host, owner, admin=admin):
        return {"error": NOT_THEIRS.format(name=host["name"]), "exit_code": 1}
    from src import host_autopilot as AP
    from src.device_secrets import said
    held = AP.current_claim.get()
    if held is not None and (held.get("host_id") != host.get("id") or args.get("action") != "play"):
        held = None     # a claim is for its own play on its own host
    lines = [f"Fix on “{host['name']}”: {args['found']}"
             + (f" (playbook {args['playbook']}: {args['title']})" if args.get("playbook") else "")]
    if held is not None:
        lines.append("Run by Autopilot, without asking: its window covers this host and this playbook "
                     "removes nothing.")
    failed = False
    refused = False
    for n, command in enumerate(args["steps"], 1):
        root = bool(access and access.root(host["name"]) and re.search(r"\bsudo\b", command))
        job = {"owner": owner, "agent": agent_id, "step": n}
        result = await (H.change(access.on(host), command, root=True, job=job) if root else H.change(host, command, job=job))
        await asyncio.to_thread(_audit, host, owner, agent_id, n, command, result,
                                args.get("playbook_id"), held, **({"tier": "once"} if root else {}))
        # What a command prints may hold a password, as a log may (`hosts._shaped`).
        result = {**result, **{k: said(result[k]) for k in ("output", "stderr", "error") if isinstance(result.get(k), str)}}
        code = result.get("exit_code")
        if result.get("error") or code not in (0,):
            refused = bool(result.get("refused") or result.get("held") or result.get("allowed") is False)
            why = result.get("error") or f"exit {code}"
            lines.append(f"{n}. {command}\n   failed: {why}")
            out = (result.get("output") or "").rstrip()
            err = (result.get("stderr") or "").rstrip()
            if out:
                lines.append(out)
            if err:
                lines.append("Standard error:\n" + err)
            skipped = len(args["steps"]) - n
            if skipped:
                lines.append(f"The {skipped} step{'s' if skipped != 1 else ''} after it did not run.")
            failed = True
            break
        lines.append(f"{n}. {command}\n   done (exit 0)")
        out = (result.get("output") or "").rstrip()
        if out:
            lines.append(out)
    check = args.get("check")
    checked = True
    if check and not failed:
        result = await H.diagnose(host, check["verb"], check.get("arg", ""))
        if result.get("error"):
            checked = False
            lines.append(f"The check ({check['verb']}) could not run: {result['error']}")
        else:
            checked = result.get("exit_code") in (0, None)
            lines.append("Check: " + answer_text(host["name"], check["verb"], check.get("arg", ""), result))
    if held is not None:
        outcome = ("refused" if refused else "failed") if failed else ("fixed" if checked else "unverified")
        await asyncio.to_thread(AP.finish, held, outcome=outcome,
                                why="" if outcome == "fixed" else lines[-1][:200])
        if outcome != "fixed":
            lines.append("Autopilot has stopped on this host or counted a failure; the person has been told.")
    lines.append("Say whether the check shows it fixed; if not, propose the next step." if not failed
                 else "Nothing after the failed step ran. Diagnose again before proposing another fix.")
    return {"output": "\n".join(lines), "exit_code": 1 if failed else 0, "host": host["name"]}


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
