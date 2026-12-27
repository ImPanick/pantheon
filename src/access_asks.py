# SPDX-License-Identifier: AGPL-3.0-or-later
"""When Apollo lacks access the person in front of it may give, it asks there and
then, on the card of the very thing it wants to do. `B3040` to `B3043`.

The owner, 2026-12-26: *"When Apollo needs elevated permissions or privilege.. It
should ask for it. Not be outright denied."* Until now a plan was approved and then
refused, and the way out was a settings page a model described in its own words.

WHAT IS ASKED (`for_plan`, `for_fix`), each worked out by Pantheon from the sealed
call and the map, never from what a model says of it:

  * **root** on a machine, for the exact commands on the card and this plan alone;
  * **gate**: the machine's own setup is older than what the plan needs;
  * **way_in**: Apollo has no way into the machine yet;
  * **login**: a saved login this agent was not given;
  * **vault**: the person's vault is locked.

WHO MAY ANSWER. Someone who could change that very thing in Settings (`_may_set_up`),
signed in and pressing it themselves (`routes/access_ask_routes.py`). An ask nobody in the
chat can answer is not asked: the plan goes back with who can (`NotTheirs`).

WHAT A YES IS. Kept here, in memory, for one card (`_given`), used by the one run that
card starts and taken back when it ends. On a machine the narrowest thing that does the
job: an account that may run those lines as root and nothing else, held to that by the
machine itself (`host_ssh.gate_script`). *From now on* is a box of its own, off, and is
the same switch Settings has.

WHAT IS NEVER ASKED. An out-of-band network, a zone kept apart, an untrusted network,
the hold file and the compiled guard refuse before any of this is reached, and nothing
here can answer for them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.background_tasks import spawn_tracked
from src.infra import InfraRefused

logger = logging.getLogger(__name__)

#: How long a machine lets anything start on what was lent, where nobody could tell it that the
#: plan is over: a job may take hours (`B3060`), and the plan's end takes it back long before.
MINUTES = 1440
#: A yes to more access that no run has used by then is taken back. A scheduled run that
#: waited for it may stand in line first.
UNUSED_SECONDS = 900.0
#: How many machines are set up side by side for one yes.
MACHINES_AT_ONCE = 6
#: How often it is asked whether the card it was for ended without a yes.
LOOK_SECONDS = 2.0
#: What `ssh` says (it ends with 255), and what `sudo` says, when nobody got as far as the setup.
_NO_WAY_IN = ("permission denied", "too many authentication", "connection refused", "no route to host", "could not resolve")
_NOT_ROOT = ("incorrect password", "a password is required", "sorry, try again", "not in the sudoers")
#: How long what a machine's gate can do is taken as known.
GATE_KNOWN_SECONDS = 900.0
#: What nobody signs in to over SSH.
_NOT_A_MACHINE = frozenset(("internet", "site", "cloud", "service", "database", "phone", "printer", "camera", "power"))


def plain(name: Any, most: int = 70) -> str:
    """A name or a line as it may stand inside Pantheon's own sentence: no quote mark that would
    end the one around it, nothing that turns text around, no markup and no link. A thing on the
    map is called what somebody, or a device, called it."""
    text = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in str(name or "") if c not in "“”„‟«»\"`<>[]")
    text = " ".join(text.replace("://", ": //").split())
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


class NotTheirs(ValueError):
    """The sentence for access this person can't give: what is missing, and who can."""


class WhoCan(str):
    """`B3045`. A refusal that ends with who can lift it and where: for the person, in these
    words. The run puts it under the answer itself (`answer_line`), because a model asked
    to pass on six steps makes up two of them."""


#: What the model hears after one.
SHOWN_BELOW = " Pantheon shows the person this under your answer. Say in one sentence what you could not do, and give no steps of your own."


def answer_line(needs: Iterable[str], said: str) -> str:
    """Pantheon's own line under an answer: what it takes, once for each."""
    left = [n for n in dict.fromkeys(str(n).strip() for n in needs) if n and n not in said]
    return "\n\n".join(f"**What it takes:** {n}" for n in left[:3])


class AskFirst(InfraRefused):
    """A press that needs more access than it had: `asks` are for the person, who
    answers them and presses again."""

    def __init__(self, key: str, asks: List[Dict[str, Any]]):
        super().__init__("This needs more access than Apollo has now. Say yes to it here, and it goes on.", 409)
        self.key, self.asks = key, asks


class AccessRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


@dataclass
class Access:
    """What one yes gave, for one card."""
    key: str
    owner: str
    by: str
    plan: str = field(default_factory=lambda: secrets.token_hex(16))
    hosts: Dict[str, str] = field(default_factory=dict)     # name -> id, where its commands run as root
    lent: Dict[str, Dict[str, Any]] = field(default_factory=dict)     # name -> the host, where that ends with the plan
    opened: Dict[str, str] = field(default_factory=dict)    # map entry -> the host made for it
    logins: frozenset = frozenset()
    until: float = field(default_factory=lambda: time.time() + MINUTES * 60)
    used: bool = False
    refused: bool = False       # its card ended without a yes

    def on(self, host: Dict[str, Any]) -> Dict[str, Any]:
        """`host` as a step that may be root signs in to it."""
        return {**host, "lent": self.plan} if (self.lent.get(host["name"]) or {}).get("id") == host["id"] else host

    def root(self, name: Any) -> bool:
        return name in self.hosts


_lock = threading.Lock()
_given: Dict[str, Access] = {}
_gates: Dict[str, Tuple[float, bool]] = {}
_waiting: Dict[str, Tuple[str, List[Dict[str, Any]], float]] = {}     # asks with no card of their own


# ── what a plan lacks ────────────────────────────────────────────────────────

def _may_set_up(host: Dict[str, Any], user: Optional[str], *, admin: bool) -> bool:
    """Whether `user` could change what `host` allows, as Settings → Host access asks."""
    from src import hosts as H
    if host.get("local") or not user or not H.may_use(user):
        return False
    return bool(admin or (host.get("owner") or "").lower() == str(user).lower()
                or (host.get("group_id") and H.runs_group(host["group_id"], user, admin=False, roles=("owner", "manager"))))


def _who_can(host: Dict[str, Any]) -> str:
    if host.get("owner"):
        return f"Its owner, {plain(host['owner'])}, or an admin"
    return "The owner or a manager of its group, or an admin" if host.get("group_id") else "An admin"


def _shut(host: Dict[str, Any], commands: Iterable[str], owner: Optional[str], *, planned: str = "") -> Optional[str]:
    """What refuses these commands on `host` whatever anybody says yes to: its network, a
    zone, the out-of-band mark. Asked before a person is, as the person whose zones hold too."""
    from src import oob, zones
    from src.host_way_in import _refused
    from src.infra import _host_address
    from src.owner_identity import normalize_owner
    from src.tool_execution import _tool_person
    held = _tool_person.set(normalize_owner(owner))
    try:
        no = _refused(_host_address(host) or str(host.get("address") or ""))
        for c in commands:
            no = no or oob.host_refusal(host, c, planned=planned) or (None if planned else zones.host_refusal(host, c))
        return no
    finally:
        _tool_person.reset(held)


def _parts(command: str, names: Iterable[str]) -> List[str]:
    """A command as fixed words around each `{name}` an earlier step fills in."""
    names = [re.escape(n) for n in names]
    return re.split("|".join(rf"\{{{n}\}}" for n in names), command) if names else [command]


def _login_of(entry: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    login = (entry or {}).get("login")
    return {"id": login["id"], "label": login["label"]} if login and login.get("id") else None


def _root(host: Dict[str, Any], on: str, entry: Optional[Dict[str, Any]], acts: List[Dict[str, Any]], names: Iterable[str]) -> Dict[str, Any]:
    commands, on = list(dict.fromkeys(a["do"] for a in acts)), plain(on)
    n, filled = len(commands), any(len(_parts(c, names)) > 1 for c in commands)
    return {"kind": "root", "on": on, "host": host["name"], "host_id": host["id"], "login": _login_of(entry), "minutes": MINUTES,
            "commands": [_parts(c, names) for c in commands],
            "wants": f"To act as root on “{on}”. It may not do that there yet.",
            "allows": (f"With your yes it runs {'the command' if n == 1 else f'the {n} commands'} marked “as root” here, exactly as written, and nothing else. "
                       + ("Where a “…” stands in one, a single word from an earlier step's answer goes in. " if filled else "")
                       + f"“{on}” takes that back once nothing of the plan runs there any more, and starts nothing new on it after a day."),
            "always": f"From now on, let any plan I approve run any command as root on “{on}”."}


def openable(entry: Dict[str, Any], by_id: Dict[str, Dict[str, Any]], owner: Optional[str]) -> Optional[Dict[str, Any]]:
    """`B3042`. The machine `entry` is or runs in, when Apollo has no way into it and this
    person may give one."""
    from src import hosts as H
    at, seen = entry, set()
    while at is not None and at["id"] not in seen:
        seen.add(at["id"])
        if at.get("host") or at.get("cli") or at.get("console") or at.get("ghost"):
            return None
        if at.get("address") and (at.get("shown_kind") or at.get("kind")) not in _NOT_A_MACHINE:
            break
        at = by_id.get(at.get("inside") or "")
    if at is None or not at.get("address") or not owner or not H.may_use(owner):
        return None
    from src.agent_tools.hosts_tools import _admin
    if not (_admin(owner) or H.may_use(owner, H.CHANGE_PRIVILEGE)) or H.backend_refusal("ssh"):
        return None
    net = at.get("network") or {}
    if net.get("closed") or net.get("apart") or net.get("trust") == "untrusted":
        return None
    from src.host_way_in import _refused
    if _refused(at["address"]):
        return None
    return {**at, "host": None, "host_changes": True, "host_sudo": True, "host_root": False, "opening": True}


def for_plan(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]], names: Iterable[str], owner: Optional[str],
             agent: Optional[str]) -> List[Dict[str, Any]]:
    """What a plan that fits the map still lacks and `owner` may give, or `NotTheirs`."""
    from src import hosts as H
    from src.agent_tools.hosts_tools import _admin
    from src.infra_plan import _ROOT, _acts, _root_problem
    acts, names = _acts(steps, checks), list(names)
    machines: Dict[str, List[Dict[str, Any]]] = {}
    for a in acts:
        if a.get("machine"):
            machines.setdefault(a["machine"]["id"], []).append(a)
    admin = _admin(owner) if machines else False
    asks: List[Dict[str, Any]] = []
    for mine in machines.values():
        machine = mine[0]["machine"]
        on = plain(machine["name"])
        on = on if on and all(a["on"] != on for a in asks) else f"{on} ({machine.get('at') or machine.get('address') or len(asks) + 1})"
        as_root = [a for a in mine if _ROOT.search(a["do"])]
        if machine.get("opening"):
            _one_account(steps, machine, lent=True)
            ask = _root({"name": None, "id": None}, on, machine, _held_to(as_root, names), names) if as_root else {
                "on": on, "login": _login_of(machine), "commands": [], "minutes": 0, "allows": "", "host_id": None}
            asks.append({**ask, "kind": "way_in", "id": machine["id"], "at": machine["address"], "always": "",
                         "wants": f"A way into “{on}” at {machine['address']}. Nobody let Apollo in there yet.",
                         "allows": "Yes makes two accounts for Pantheon there: one that only looks, and one that runs a command you said yes to. "
                                   "Pantheon can use them until you remove the machine in Settings → Host access." + (f" {ask['allows']}" if as_root else "")})
            continue
        try:
            host = H.pick(machine["host"], owner, admin=admin)
        except H.HostError:
            continue        # said when it runs, in the host's own words
        lacks = next((p for p in (_root_problem(host, a) for a in as_root) if p), None)
        if lacks:
            shut = _shut(host, [a["do"] for a in as_root], owner, planned="step")
            if shut or host.get("backend") != "ssh" or not _may_set_up(host, owner, admin=admin):
                raise NotTheirs(shut or lacks)
            _one_account(steps, machine, lent=True)
            asks.append(_root(host, on, machine, _held_to(as_root, names), names))
        elif gate_is_old(host) and _needs_new_gate(steps, mine):
            shut = _shut(host, [a["do"] for a in mine], owner, planned="step")
            if shut or host.get("backend") != "ssh" or not _may_set_up(host, owner, admin=admin):
                raise NotTheirs(shut or OLD_GATE.format(name=on, who=_who_can(host)))
            asks.append({"kind": "gate", "on": on, "host": host["name"], "host_id": host["id"], "login": _login_of(machine),
                         "commands": [], "minutes": 0, "always": "",
                         "wants": f"To bring its own setup on “{on}” up to date. The one there can't hold a timer or finish a long job.",
                         "allows": "Yes replaces Pantheon's own program there with the one this Pantheon has. Apollo may do nothing more than before."})
    asks += _logins(acts, owner, agent)
    if any(a["kind"] == "login" or a.get("login") for a in asks) or any(a.get("login") for a in acts):
        asks += _vault(owner)
    return asks


OLD_GATE = ("“{name}” was set up by an older Pantheon, which can't hold a timer or finish a long job there. {who} opens “{name}” on the "
            "Network page and presses “Set up again”.")


def _held_to(acts: List[Dict[str, Any]], names: List[str]) -> List[Dict[str, Any]]:
    """`acts`, as they may be lent root: what an earlier step's answer fills in is a word of a
    command and never the command, or a device would pick what runs as root after the yes."""
    from src.infra_plan import PlanRefused
    from src.shell_reading import commands_run
    gap = "zzfilledzz"
    for a in acts:
        line = gap.join(_parts(a["do"], names))
        firsts = [next((w for w in run.split() if not re.match(r"[A-Za-z_]\w*=", w)), "") for run in commands_run(line)[0]] if gap in line else []
        if any(gap in first.rsplit("/", 1)[-1] for first in firsts):
            raise PlanRefused(f"`{plain(a['do'], 80)}` lets an earlier step's answer pick which program runs. Write the program itself, "
                              "and fill in only what it is given.")
    return acts


def _one_account(steps: List[Dict[str, Any]], machine: Dict[str, Any], *, lent: bool) -> None:
    """A timer runs a step and its way back from one account (`infra_plan.fit`), and
    which one that is changes with a yes to root."""
    from src.infra_plan import _ROOT, PlanRefused
    for n, s in enumerate(steps, 1):
        if lent and s.get("timer") and (s.get("machine") or {}).get("id") == machine["id"] and s.get("undo", {}).get("do") \
                and bool(_ROOT.search(s["do"])) != bool(_ROOT.search(s["undo"]["do"])):
            raise PlanRefused(f"Step {n} has a timer on “{machine['name']}”, which runs it and its undo from one account. "
                              "Write `sudo -n` in both or in neither.")


#: What is known to take long. It only decides whether a machine set up before jobs ran to
#: their own end (`B3060`) is worth a question first: how a command runs never hangs on it.
_SLOW = re.compile(
    r"\b(?:apt|apt-get|dnf|yum|zypper|pacman|apk|pkg|brew|snap|flatpak|winget|choco|freebsd-update|do-release-upgrade|pveupgrade)\b"
    r"[^|;&]*\b(?:upgrade|dist-upgrade|full-upgrade|install|update|up|patch|refresh|add|-Syu\w*)\b|-Syu"
    r"|\bsoftwareupdate\b[^|;&]*\s-\w*i|\b(?:vzdump|qmrestore|pct\s+restore|qm\s+(?:move[-_]disk|importdisk|clone)|pct\s+clone|zfs\s+(?:send|receive|recv)|rsync|restic|borg|"
    r"proxmox-backup-client|pg_dump(?:all)?|pg_restore|mysqldump|docker\s+(?:compose\s+)?(?:pull|build)|podman\s+pull)\b", re.I)


def _needs_new_gate(steps: List[Dict[str, Any]], mine: List[Dict[str, Any]]) -> bool:
    return any(s.get("timer") for s in steps if any(s is a for a in mine)) or any(_SLOW.search(a["do"]) for a in mine)


def _logins(acts: List[Dict[str, Any]], owner: Optional[str], agent: Optional[str]) -> List[Dict[str, Any]]:
    """`B3043`. The logins this plan signs in with that the person gave to other agents only."""
    from src import vault as V
    agent = agent or V.CHAT_AGENT
    wanted = {a["login"]["id"]: a["login"]["label"] for a in acts if a.get("login") and a["login"].get("id")}
    if not wanted:
        return []
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        held = [r for r in V._rows(db, V.account(owner)) if r.id in wanted and not V.may_use(r, agent)]
        return [{"kind": "login", "on": r.label, "item": r.id, "agent": agent, "commands": [], "minutes": 0, "always": "", "login": None,
                 "wants": f"To sign in with “{plain(r.label)}”, which you gave to other agents and not to this one.",
                 "allows": "Yes lets it do that for this plan alone. It never sees the password."} for r in held]
    finally:
        db.close()


def _vault(owner: Optional[str]) -> List[Dict[str, Any]]:
    from core.database import SessionLocal
    from src import vault as V
    db = SessionLocal()
    try:
        if not V.is_locked(db, owner):
            return []
    finally:
        db.close()
    return [{"kind": "vault", "on": "your vault", "commands": [], "minutes": 0, "always": "", "login": None,
             "wants": "To use a login from your vault, which is locked.",
             "allows": "Your Pantheon password opens it, and it locks itself again as you set it to. Apollo never sees the password."}]


def for_fix(host: Dict[str, Any], commands: List[str], owner: Optional[str], *, admin: bool) -> List[Dict[str, Any]]:
    """The same for a `host` fix: its steps are held to the machine's list too."""
    from src.infra_plan import _ROOT, _root_problem
    acts = [{"do": c, "machine": {"name": host["name"]}} for c in commands if _ROOT.search(c)]
    lacks = next((p for p in (_root_problem(host, a) for a in acts) if p), None)
    if not lacks:
        return []
    shut = _shut(host, commands, owner)
    if shut or host.get("backend") != "ssh" or not _may_set_up(host, owner, admin=admin):
        raise NotTheirs(shut or lacks)
    ask = _root(host, host["name"], _entry_of(host, owner, admin), acts, ())
    # A fix never gets the lasting switch, which is for plans (`D-2026-12-25-09`).
    return [{**ask, "always": ""}, *(_vault(owner) if ask["login"] else [])]


def to_put_back(plan_id: str, undos: List[Dict[str, Any]], owner: Optional[str]) -> None:
    """`AskFirst` when putting a plan back needs root that ended with it."""
    try:
        asks = for_plan([], undos, (), owner, None)
    except NotTheirs:
        return      # said by the run, with who can
    asks = [{**a, "always": ""} for a in asks if a["kind"] in ("root", "vault")]
    if any(a["kind"] == "root" for a in asks):
        key = f"back:{plan_id}"
        with _lock:
            for old in [k for k, (_, _, until) in _waiting.items() if until < time.monotonic()]:
                _waiting.pop(old)
            _waiting[key] = (str(owner or ""), asks, time.monotonic() + 1800)
        raise AskFirst(key, asks)


def waiting(key: str) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
    with _lock:
        got = _waiting.get(key)
        return (got[0], got[1]) if got and got[2] > time.monotonic() else None


def _entry_of(host: Dict[str, Any], owner: Optional[str], admin: bool) -> Optional[Dict[str, Any]]:
    from core.database import SessionLocal
    from src import infra as I
    db = SessionLocal()
    try:
        return next((e for e in I.entries(db, owner, admin=admin) if e.get("host") == host["name"]), None)
    except Exception:  # noqa: BLE001 — a person without a map picks the login themselves
        logger.debug("no map to find a login on", exc_info=True)
        return None
    finally:
        db.close()


# ── whether a machine's gate is from before ──────────────────────────────────

def gate_is_old(host: Dict[str, Any]) -> bool:
    with _lock:
        at, old = _gates.get(host.get("id"), (0.0, False))
    return old and time.monotonic() - at < GATE_KNOWN_SECONDS


async def look_at_gate(host: Dict[str, Any]) -> None:
    """`B3041`. Asks a machine whether its gate runs a job to its own end, which changes nothing
    there: a plan that needs one is told so before anybody says yes to it."""
    from src import hosts as H
    with _lock:
        known = time.monotonic() - _gates.get(host["id"], (-1e9, False))[0] < GATE_KNOWN_SECONDS
    if known or host.get("backend") != "ssh":
        return
    got = await asyncio.wait_for(H._sent(host, f"@ended {'0' * 32}", root=False), timeout=20)
    if got.get("v"):
        old = False
    elif got.get("long") or got.get("exit_code") == 127 or "not a guarded change" in str(got.get("error") or ""):
        old = True
    else:
        return          # it does not answer now: said when the plan runs
    with _lock:
        _gates[host["id"]] = (time.monotonic(), old)


def look_first(steps: List[Dict[str, Any]], owner: Optional[str]) -> None:
    """`look_at_gate` for the machines of a plan that needs a new gate. Sync, from a thread."""
    from src import hosts as H
    from src.agent_tools.hosts_tools import _admin
    try:
        admin = _admin(owner)
        names = {s["machine"]["host"] for s in steps if s.get("machine") and s["machine"].get("host") and _needs_new_gate(steps, [s])}
        hosts = [H.pick(n, owner, admin=admin) for n in list(names)[:8]]
        hosts = [h for h in hosts if not _shut(h, ["true"], owner)]      # nothing signs in where nothing may

        async def all_() -> None:
            await asyncio.gather(*(look_at_gate(h) for h in hosts), return_exceptions=True)
        if hosts:
            asyncio.run(all_())
    except Exception:  # noqa: BLE001 — a look ahead is a kindness: the run asks again
        logger.debug("a machine's gate was not looked at", exc_info=True)


# ── a yes ────────────────────────────────────────────────────────────────────

def asks_in(shown: Any) -> List[Dict[str, Any]]:
    return [a for a in (shown or {}).get("asks") or [] if isinstance(a, dict)] if isinstance(shown, dict) else []


def missing(approval_id: Any, shown: Any) -> bool:
    """Whether a card asks for access nobody gave yet: such a card can't be said yes to."""
    if not asks_in(shown):
        return False
    with _lock:
        return str(approval_id or "") not in _given


#: What a surface that can't show the ask is told.
ANSWER_IT_THERE = "This needs more access first. Open its card in the chat or in Apollo, and say yes to that there."


async def give(key: str, asks: List[Dict[str, Any]], *, owner: str, by: str, admin: bool, body: Dict[str, Any], origin: str) -> Access:
    """`by`, a person, said yes to every one of `asks`. Does what each needs, or raises
    `AccessRefused` with what it did taken back. `body` holds, for each machine by its name on
    the card: `item` (a login in their vault) or `username` and `secret`, used once and not kept;
    `always`; and for a new machine `key` and `port`."""
    with _lock:
        if key in _given and not _given[key].used and not _given[key].refused:      # pressed again: it is given
            return _given[key]
    access = Access(key=key, owner=owner, by=by, logins=frozenset(a["item"] for a in asks if a["kind"] == "login"))
    if any(a["kind"] == "login" for a in asks) and by.casefold() != owner.casefold():
        raise AccessRefused("Only the person whose login it is lets another agent use it.", 403)
    said = body.get("machines") if isinstance(body.get("machines"), dict) else {}
    try:
        line = asyncio.Semaphore(MACHINES_AT_ONCE)

        async def one(a: Dict[str, Any]) -> None:
            mine = said.get(a["on"]) if isinstance(said.get(a["on"]), dict) else {}
            async with line:
                await _on_a_machine(access, a, by=by, admin=admin, said=mine, origin=origin)
        went = await asyncio.gather(*(one(a) for a in asks if a["kind"] in ("root", "gate", "way_in")), return_exceptions=True)
        for no in went:         # every one ended, so nothing is still being set up as it is taken back
            if isinstance(no, BaseException):
                raise no
    except BaseException:
        await asyncio.shield(spawn_tracked(_undone(access)))
        raise
    with _lock:
        _given[key] = access
        _waiting.pop(key, None)
    spawn_tracked(_unless_used(key))
    if access.logins:
        await asyncio.to_thread(_audit_logins, access, asks)
    return access


async def _on_a_machine(access: Access, ask: Dict[str, Any], *, by: str, admin: bool, said: Dict[str, Any], origin: str) -> None:
    from src import host_ssh as S
    from src import host_way_in as W
    from src import hosts as H
    login = await asyncio.to_thread(_login, by, ask, said)
    host = None
    if ask["kind"] == "way_in":
        entry = await asyncio.to_thread(_entry, by, ask["id"], admin)
        if entry is None or entry.get("address") != ask["at"] or entry.get("host"):
            raise AccessRefused(f"“{ask['on']}” is not what it was when you saw this. Ask for the plan again.", 409)
        # Asked again now: a right, or a network's mark, may have changed since the card.
        if not await asyncio.to_thread(openable, entry, {}, by):
            raise AccessRefused(f"This account can't let Apollo into “{ask['on']}” as things stand. Ask for the plan again to see why.", 403)
        if not said.get("key"):
            raise AccessRefused(f"Look at the key “{ask['on']}” shows first, and say it is your machine.")
        try:
            done = await W.open_up(by, entry, key=str(said["key"]), port=said.get("port") or 22, login=login, elevate=[], origin=origin, admin=admin)
        except W.WayInRefused as e:
            raise AccessRefused(e.sentence) from None
        host = await asyncio.to_thread(H.load_by_name, done["host"])
        if done["made"]:
            access.opened[ask["id"]] = done["host"]
        shut = host is None or await asyncio.to_thread(_shut, host, ["{x}".join(c) for c in ask["commands"]], access.owner, planned="step")
        if shut:
            raise AccessRefused(shut if isinstance(shut, str) else f"“{ask['on']}” is not here any more.", 403)
    else:
        host = await asyncio.to_thread(H.load, ask["host_id"])
        if host is None or host["name"] != ask["host"] or host.get("backend") != "ssh":
            raise AccessRefused(f"“{ask['on']}” is not what it was when you saw this. Ask for it again.", 409)
        if not await asyncio.to_thread(_may_set_up, host, by, admin=admin):
            raise AccessRefused(f"This account can't allow that on “{ask['on']}”. {_who_can(host)} can.", 403)
        shut = await asyncio.to_thread(_shut, host, ["{x}".join(c) for c in ask["commands"]], access.owner, planned="step")
        if shut:
            raise AccessRefused(shut, 403)
    if ask["kind"] == "root" and said.get("always") is True and ask.get("always"):
        await _always(access, ask, host, by=by, admin=admin, login=login, origin=origin)
        return
    if ask["kind"] == "way_in" and not ask["commands"]:
        return
    try:
        script = await asyncio.to_thread(S.gate_script, host, access.plan, ask["commands"], ask["minutes"])
        if ask["commands"]:
            # Written down before the machine is touched: a setup that breaks off half way is
            # taken back (`over`) like one that ended well, and both can be read afterwards.
            access.hosts[host["name"]], access.lent[host["name"]] = host["id"], host
            await asyncio.to_thread(H._audit, "host_root_once", by, host, detail={
                "commands": ["{…}".join(c) for c in ask["commands"]], "minutes": ask["minutes"], "plan": access.plan, "approved_by": by})
        got = await W._sign_in(host, login, script)
    except (S.SSHError, OSError) as e:
        raise AccessRefused(str(e) if isinstance(e, S.SSHError) else "SSH could not start here.") from None
    if got["code"] != 0:
        low = str(got["said"]).lower()
        if host["name"] in access.lent and any(s in low for s in (_NO_WAY_IN if got["code"] == 255 else _NOT_ROOT)):
            access.lent.pop(host["name"])
            await asyncio.to_thread(H._audit, "host_root_once_over", by, host, detail={"plan": access.plan, "how": "nothing was let in: the sign-in was refused"})
        raise AccessRefused(W._why(ask["on"], login["username"], got["code"], got["said"], host))
    with _lock:
        _gates.pop(host["id"], None)
    if ask["commands"]:
        problem = await H.guard_problem(access.on(host), root=True)
        if problem:
            raise AccessRefused(f"“{ask['on']}” was set up for it and does not let Pantheon in yet: {problem}")
    else:
        problem = await H.guard_problem(host)
        if problem:
            raise AccessRefused(problem)
        await asyncio.to_thread(H._audit, "host_changed", by, host, detail={"how": "its change gate was brought up to date, with a login used once"})


async def _always(access: Access, ask: Dict[str, Any], host: Dict[str, Any], *, by: str, admin: bool, login: Dict[str, str], origin: str) -> None:
    """The box: the very switch and setup of *Let Apollo in*, with all else as it was."""
    from src import host_way_in as W
    options = host.get("options") or {}
    entry = {"name": ask["on"], "host": host["name"], "at": host["address"]}
    if not (admin or (host.get("owner") or "").lower() == by.lower()):
        raise AccessRefused(f"For good, that is turned on in Settings → Host access. Untick it to allow this plan alone on “{ask['on']}”.")
    try:
        await W.open_up(by, entry, key=str(options.get("host_key") or ""), port=options.get("port") or 22, login=login,
                        elevate=list(options.get("elevate") or []), origin=origin, admin=admin, any_root=True,
                        root_reads=options.get("root_reads") is True)
    except W.WayInRefused as e:
        raise AccessRefused(e.sentence) from None
    access.hosts[host["name"]] = host["id"]


def _entry(owner: str, entry_id: str, admin: bool) -> Optional[Dict[str, Any]]:
    from core.database import SessionLocal
    from src import infra as I
    db = SessionLocal()
    try:
        return next((e for e in I.entries(db, owner, admin=admin) if e["id"] == entry_id), None)
    finally:
        db.close()


def _login(by: str, ask: Dict[str, Any], said: Dict[str, Any]) -> Dict[str, str]:
    """The login a person picked or typed: read as theirs, used once, in no answer."""
    from core.database import SessionLocal
    from src import vault as V
    typed = {"username": str(said.get("username") or "").strip(), "secret": str(said.get("secret") or "")}
    ref = said.get("item") or (None if typed["secret"] else (ask.get("login") or {}).get("id"))
    if not ref:
        if not typed["username"] or not typed["secret"]:
            raise AccessRefused(f"It signs in to “{ask['on']}” once for this. Pick a login, or type the user name and password of an account there.")
        return typed
    why = "you (a yes on a plan's card)"
    db = SessionLocal()
    try:
        item = V.for_use(db, by, str(ref), by=why)
    except V.VaultRefused as e:
        raise AccessRefused(e.sentence, e.status) from None
    finally:
        db.close()
    V.record_use(by, item, by=why)
    return {"username": typed["username"] or item["username"], "secret": item["secret"]}


def _audit_logins(access: Access, asks: List[Dict[str, Any]]) -> None:
    from src.events import record_access_audit
    for a in asks:
        if a["kind"] == "login":
            record_access_audit("login_lent", actor=access.by, subject=a["on"], subject_id=a["item"],
                                detail={"agent": a["agent"], "plan": access.plan, "approved_by": access.by})


# ── the run it is for, and its end ───────────────────────────────────────────

def take(key: Any, owner: Optional[str]) -> Optional[Access]:
    """The access given with the card `key`, for the one run it starts."""
    with _lock:
        got = _given.get(str(key or ""))
        if got is None or got.used or got.refused or got.owner.casefold() != str(owner or "").strip().casefold():
            return None
        got.used = True
        return got


def written(access: Access) -> str:
    """What a plan keeps of its access while it runs, for a Pantheon that is restarted in the
    middle of it (`src/infra_resume.py`): names, and no secret. The machines hold what it may do."""
    return json.dumps({"key": access.key, "owner": access.owner, "by": access.by, "plan": access.plan, "hosts": access.hosts, "opened": access.opened, "until": access.until,
                       "lent": {n: h["id"] for n, h in access.lent.items()}, "logins": sorted(access.logins)})


def kept(text: Any, owner: Optional[str], late: bool = False) -> Optional[Access]:
    """The access `written` for a plan of `owner`, as far as its machines are still here. None
    once its time is over, but where it is only to be given back (`late`)."""
    from src import hosts as H
    if not text:
        return None
    was = json.loads(str(text))
    if was["owner"].casefold() != str(owner or "").strip().casefold() or not late and time.time() >= was["until"]:
        return None
    lent = {n: H.load(i) for n, i in was["lent"].items()}
    lent = {n: h for n, h in lent.items() if h and h["name"] == n}
    return Access(key=was["key"], owner=was["owner"], by=was["by"], plan=was["plan"], until=was["until"], opened=was["opened"], lent=lent, logins=frozenset(was["logins"]), used=True,
                  hosts={n: i for n, i in was["hosts"].items() if n not in was["lent"] or n in lent})


async def over_there(host: Dict[str, Any], plan: str, by: str) -> None:
    """`over` for one machine, where a job is all that is left of what was lent there."""
    await over(Access(key="", owner=by, by=by, plan=plan, hosts={host["name"]: host["id"]}, lent={host["name"]: host}))


def ended_without_a_yes(key: Any) -> None:
    """The card `key` was refused, ran out or was replaced: what was given with it goes back
    (`_unless_used`), and no run can take it from now on. From any thread."""
    with _lock:
        got = _given.get(str(key or ""))
        if got is not None and not got.used:
            got.refused = True


async def _undone(access: Access) -> None:
    """A yes that could not be carried out leaves the card as it was, to be pressed again: what
    was lent goes back, and a machine let in for it is not one Apollo reaches."""
    from src import hosts as H
    await over(access)
    for name in access.opened.values():
        host = await asyncio.to_thread(H.load_by_name, name)
        if host is not None:
            await asyncio.to_thread(H.delete_host, host["id"])
            await asyncio.to_thread(H._audit, "host_removed", access.by, host, detail={"how": "what it was let in for could not be set up"})


async def over(access: Optional[Access], *, at: Optional[Dict[str, str]] = None) -> None:
    """The plan ended: what was lent is taken back there, by the machine itself as soon as nothing
    of the plan runs on it any more (`netagent/change.py`). `at`: where a step of the plan moved
    a machine to. Never raises."""
    if access is None:
        return
    from src import hosts as H
    from src.host_jobs import LENT_IS_OVER
    with _lock:
        if _given.get(access.key) is access:
            _given.pop(access.key)
    for name, host in list(access.lent.items()):
        access.lent.pop(name, None)
        access.hosts.pop(name, None)
        if (at or {}).get(name):
            host = H.moved_to(host, at[name])
        runs = False
        try:
            got = await H._sent({**host, "lent": access.plan}, f"@over {access.plan}", root=True)
            gone = any(said in str(got.get("error") or "") for said in LENT_IS_OVER)       # it went back by itself, with its last job
            ended, runs = gone or got.get("exit_code") == 0, got.get("once") == "runs"
        except Exception:  # noqa: BLE001 — the machine's own clock ends it all the same
            logger.warning("what was lent on a host was not taken back now", exc_info=True)
            ended = False
        await asyncio.to_thread(H._audit, "host_root_once_over", access.by, host, detail={
            "plan": access.plan, "how": "ends by itself when its time is over" if not ended else
            "something of it still runs there: taken back when that ends" if runs else "taken back"})


async def _unless_used(key: str) -> None:
    until = time.monotonic() + UNUSED_SECONDS
    while True:
        with _lock:
            got = _given.get(key)
            idle = got is not None and not got.used
            now = idle and (got.refused or time.monotonic() >= until)
        if not idle:
            return
        if now:
            return await over(got)
        await asyncio.sleep(min(LOOK_SECONDS, UNUSED_SECONDS))


__all__ = ["ANSWER_IT_THERE", "Access", "AccessRefused", "NotTheirs", "ended_without_a_yes", "plain", "SHOWN_BELOW", "WhoCan", "answer_line", "asks_in", "for_fix", "for_plan", "give", "kept", "look_first", "missing",
           "openable", "over", "over_there", "take", "written"]
