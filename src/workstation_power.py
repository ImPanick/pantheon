# SPDX-License-Identifier: AGPL-3.0-or-later
"""The power switch of a person's VM, in an agent's hands and in theirs. `B2762`.

The owner, 2026-12-25: *"Give Apollo further controls. It should be able to
power cycle the VM as well. If prompted to use the VM, and its off... Apollo
should turn the VM on. It should notify the User, but ultimately it should be
able to power on/off and reboot the VM as it needs to. This is a part of
automation.. sometimes things will need a reboot."*

So there is no approval card here; the person is told. What stands in place of
the card (`D-2026-12-25-10`):

  * **Only their own.** The account is derived from who the run is for, as
    everywhere in `workstation_access`; there is no parameter for another's. On
    a machine several people share, "restart" is this person's desktop and
    "power off" is refused, by the daemon (`agentd.power`, `VmStation.power`).
  * **Not under anyone.** An agent doesn't cut the power while the person holds
    the screen, while a command is running in the VM (it waits, then says so),
    or while another chat or goal of theirs is working in it.
  * **Not over open work.** With windows, terminals or background jobs of its
    own still open the first ask says what they are and does nothing; asked
    again with `anyway`, once it has saved what matters, it goes ahead.
  * **Said.** Every switch files a notice (`notifications`, kind `vm`) and is in
    the chat as the step it is.
  * **Bounded.** `AGENT_SWITCHES` an hour, so a job that fails in a loop, or a
    page that steers it, can't keep a VM bouncing.
  * **Off by an admin is not off.** The feature switched off, not set up or not
    allowed for this person is said as it is (`workstation_for`), never worked
    around.

A person's own press (the VM window's menu, `POST /api/workstation/power`) goes
through :func:`switch` with `by="person"`: they saw what is open and chose.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from src.background_tasks import spawn_tracked
from src.jitter import sleep_jittered
from src.workstation_client import WorkstationError
from workstation import protocol as P

logger = logging.getLogger(__name__)

AGENT_SWITCHES = 6
WINDOW_S = 3600.0
#: How long after its last step in the VM another run still counts as working there.
RECENT_S = 120.0
#: How long the VM is taken to be up without asking again, between an agent's steps.
SEEN_UP_S = 20.0

_lock = threading.Lock()
_switches: Dict[str, Deque[float]] = {}
_used: Dict[str, Dict[str, float]] = {}      # account -> {session: when it last worked there}
_seen_up: Dict[Tuple[str, str], float] = {}  # (daemon, account) -> when
_waking: Set[Tuple[str, str]] = set()        # being turned on now, for an agent's step


# ── who is working in it ─────────────────────────────────────────────────────

def note_use(account: Optional[str], session_id: Optional[str]) -> None:
    """A step of this chat or goal ran in this VM."""
    if not account or not session_id:
        return
    now = time.monotonic()
    with _lock:
        seen = _used.setdefault(str(account), {})
        seen[str(session_id)] = now
        for sid in [s for s, at in seen.items() if now - at > RECENT_S]:
            seen.pop(sid, None)


def _others_working(account: str, session_id: Optional[str]) -> List[str]:
    """The other chats, goals and scheduled jobs that worked in this VM just now
    and are still running."""
    from src import agent_runs
    now = time.monotonic()
    with _lock:
        recent = [s for s, at in (_used.get(account) or {}).items()
                  if now - at <= RECENT_S and s != str(session_id or "")]
    return [s for s in recent if agent_runs.is_running(s)]


def _jobs(account: str) -> List[Dict[str, Any]]:
    """The background jobs still running in this VM."""
    from src import bg_jobs
    try:
        return [r for r in bg_jobs.refresh().values()
                if r.get("status") == "running" and r.get("where") == bg_jobs.WORKSTATION
                and r.get("account") == account]
    except Exception:  # noqa: BLE001 — an unreadable list is not a reason to stop
        logger.warning("could not read the jobs running in %s's VM", account, exc_info=True)
        return []


def _title(session_id: str) -> str:
    try:
        from core.database import Session, SessionLocal
        db = SessionLocal()
        try:
            row = db.query(Session.name).filter(Session.id == session_id).first()
            return " ".join(str(row[0] or "").split())[:80] if row else ""
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — a name is a nicety
        return ""


# ── asking and switching ─────────────────────────────────────────────────────

OLD_DAEMON = ("This VM's software is older than the power switch. Update it: docker compose up -d "
              "--build where Pantheon runs.")
TOO_OFTEN = (f"The VM was switched {AGENT_SWITCHES} times in the last hour, which is the most an agent does "
             "without the person. Stop here and tell them what keeps needing it.")
BUSY_ELSEWHERE = ("Another job of this person's is working in the VM now{names}, so it wasn't turned off or "
                  "restarted. Wait for it to finish, or tell the person and let them decide.")

DONE_WORDS = {
    ("on", "machine"): "The VM is on.",
    ("on", "desktop"): "The VM is on.",
    ("off", "machine"): "The VM is off. Its files and everything installed are kept.",
    ("restart", "machine"): "The VM shut down cleanly, started again and is ready. Its files and "
                            "everything installed are as they were; open windows are gone.",
    ("restart", "desktop"): "The VM's desktop started again. The computer under it is shared with other "
                            "people, so it was not restarted. Files are as they were; open windows are gone.",
}
NOTICE = {
    "on": ("Your VM was turned on", "An agent of yours needed it for a job and turned it on."),
    "off": ("Your VM was turned off", "An agent of yours turned it off. Your files and everything installed "
                                      "are kept, and it comes back on when a job needs it."),
    "restart": ("Your VM was restarted", "An agent of yours restarted it for a job. Your files and everything "
                                         "installed are as they were."),
}
NOTICE_DESKTOP = ("Your VM's desktop was restarted", "An agent of yours restarted your own desktop for a job. "
                                                     "Nobody else's was touched, and your files are as they were.")


def view(answer: Dict[str, Any]) -> Dict[str, Any]:
    """A daemon's answer, as the window and the tool read it."""
    state = answer.get("state") if answer.get("state") in P.POWER_STATES else "on"
    scope = answer.get("scope") if answer.get("scope") in P.RESTART_KINDS else "desktop"
    return {"state": state, "scope": scope, "held": bool(answer.get("held")),
            "holder": answer.get("holder"), "fresh": bool(answer.get("fresh")),
            "windows": [str(w)[:200] for w in (answer.get("windows") or [])][:P.MAX_POWER_WINDOWS],
            "terminals": int(answer.get("procs") or 0), "working": int(answer.get("working") or 0),
            "acted": answer.get("acted"), "blind": bool(answer.get("blind"))}


async def _ready(owner: Optional[str], auth_manager: Any, *, start_service: bool):
    """The client and account, with the admin's settings in force; the service
    the VMs run in started first when it is down and may be (`_start_service`)."""
    from src.workstation_access import sync_config, workstation_for
    client, account = workstation_for(owner, auth_manager=auth_manager)
    try:
        await sync_config(client)
    except WorkstationError as e:
        if not start_service or e.code != "unavailable" or not await _start_service(owner):
            raise
        await _wait_for_service(client)
        await sync_config(client)
    return client, account


async def look(owner: Optional[str], *, auth_manager: Any = None) -> Dict[str, Any]:
    """Whether this person's VM is on, and what is open in it. Starts nothing."""
    client, account = await _ready(owner, auth_manager, start_service=False)
    return view(await _ask(client, account, "status", "agent"))


async def _ask(client, account: str, action: str, by: str) -> Dict[str, Any]:
    try:
        return await client.power(account, action, by=by)
    except WorkstationError as e:
        if not (e.status == 404 and e.code == "not_found"):
            raise
    # A daemon from before the route: it can be started and restarted.
    if action == "status":
        known = await client.account(account)
        return {"state": "off" if known.get("machine") == "stopped" else "on",
                "scope": "machine" if known.get("machine") else "desktop", "blind": True}
    if action == "on":
        await client.ensure(account)
        return {"state": "on", "acted": "on"}
    if action == "restart":
        done = await client.restart(account)
        return {"state": "on", "scope": done.get("restarted"), "acted": "restart"}
    raise WorkstationError("unavailable", OLD_DAEMON)


async def _act(client, account: str, owner: Optional[str], action: str, *, by: str,
               session_id: Optional[str], tell: bool) -> Dict[str, Any]:
    """The switch itself, and the person told. Both go through though the run
    that asked is stopped meanwhile: the daemon doesn't stop half way either."""
    async def through():
        try:
            after = view(await _ask(client, account, action, by))
        except WorkstationError as e:
            return e
        with _lock:
            _seen_up.pop((client.base, account), None)
        if tell:
            await asyncio.to_thread(_tell, owner, action, after["scope"], session_id)
        return after
    got = await asyncio.shield(spawn_tracked(through()))
    if isinstance(got, WorkstationError):
        raise got
    return got


async def switch(owner: Optional[str], action: str, *, by: str = "agent", session_id: Optional[str] = None,
                 anyway: bool = False, auth_manager: Any = None) -> Dict[str, Any]:
    """Turn this person's own VM on or off, or restart it. Answers `view` with
    `sentence`; `done` is False, with why, when it did not go ahead. Raises
    `WorkstationError` — a sentence — for what stops it."""
    if action not in ("on", "off", "restart"):
        raise WorkstationError("bad_request", "The VM is turned on, off or restarted.")
    client, account = await _ready(owner, auth_manager, start_service=action != "off")
    before = view(await _ask(client, account, "status", by))
    if action == "on" and before["state"] == "on":
        return {**before, "done": True, "acted": None, "sentence": "The VM is already on."}
    if action == "off" and before["state"] == "off" and before["held"]:
        return {**before, "done": True, "acted": None, "sentence": "The VM is already off."}
    if by == "agent":
        if action != "on" and before["state"] == "on":
            await _may_cut(account, session_id, before)
            if not anyway:
                open_now = await asyncio.to_thread(_still_open, account, session_id, before)
                if open_now:
                    return {**before, "done": False, "acted": None, "sentence": _first_save(open_now)}
        _count(account)
    logger.info("VM of %s: %s, by %s", account, action, by)
    after = await _act(client, account, owner, action, by=by, session_id=session_id, tell=by == "agent")
    return {**after, "done": True, "acted": action,
            "sentence": DONE_WORDS.get((action, after["scope"]), DONE_WORDS[("on", "machine")])}


async def wake(client, account: str, owner: Optional[str], *, session_id: Optional[str] = None,
               if_held: bool = False) -> str:
    """Before an agent's step in it: the VM on. Empty when it already was; else
    the sentence that says it was turned on, and the person told.

    Turning on what somebody turned off is a switch like any other, and counts
    as one (`AGENT_SWITCHES`).

    `if_held`, for the shell and file tools: only a VM somebody turned off is
    turned on and said. One that stopped for being unused starts under their
    next call as it always has, which is no news to anyone."""
    key = (client.base, account)
    with _lock:
        if time.monotonic() - _seen_up.get(key, -1e9) < SEEN_UP_S:
            return ""
    now = view(await _ask(client, account, "status", "agent"))
    said = ""
    if now["state"] == "off" and if_held and not now["held"]:
        return ""
    if now["state"] == "off":
        # Two steps that find it off are one switch: the second waits for the
        # same start, and the person is told once.
        first = key not in _waking
        if first and now["held"]:
            _count(account)
        _waking.add(key)
        try:
            await _act(client, account, owner, "on", by="agent", session_id=session_id, tell=first)
        finally:
            if first:
                _waking.discard(key)
        said = "The VM was off, so it was turned on; the person has been told."
    with _lock:
        _seen_up[key] = time.monotonic()
    return said


async def _may_cut(account: str, session_id: Optional[str], now: Dict[str, Any]) -> None:
    if now["holder"] == "person":
        raise WorkstationError("busy", "The person has taken over the VM's screen, so it wasn't turned off or "
                                       "restarted under them. Wait for them to hand it back, or ask them.")
    others = _others_working(account, session_id)
    jobs = [j for j in await asyncio.to_thread(_jobs, account)
            if str(j.get("session_id") or "") != str(session_id or "")]
    if others or jobs:
        ids = list(dict.fromkeys(others + [str(j.get("session_id") or "") for j in jobs]))
        names = [n for n in [await asyncio.to_thread(_title, i) for i in ids[:3] if i] if n]
        raise WorkstationError("busy", BUSY_ELSEWHERE.format(
            names=" (" + ", ".join(f"“{n}”" for n in names) + ")" if names else ""))


def _still_open(account: str, session_id: Optional[str], now: Dict[str, Any]) -> List[str]:
    """What of this run's own a power cut would close, a phrase each."""
    # A daemon from before the route can't say what is open: said, not guessed.
    out = ["whatever is open in it (this VM's software is too old to say what)"] if now["blind"] else []
    out += [f"the window “{w}”" for w in now["windows"]]
    if now["terminals"]:
        out.append("1 terminal in the Code window" if now["terminals"] == 1
                   else f"{now['terminals']} terminals in the Code window")
    out += [f"the background job {j.get('id')} (`{str(j.get('command') or '')[:60]}`)" for j in _jobs(account)]
    return out


def _first_save(open_now: List[str]) -> str:
    return ("Not yet: this would close " + "; ".join(open_now[:8])
            + (f"; and {len(open_now) - 8} more" if len(open_now) > 8 else "")
            + ". Save anything unsaved first (nothing unsaved survives), then ask again with "
              "\"anyway\": true.")


def _count(account: str) -> None:
    now = time.monotonic()
    with _lock:
        seen = _switches.setdefault(account, collections.deque())
        while seen and now - seen[0] > WINDOW_S:
            seen.popleft()
        if len(seen) >= AGENT_SWITCHES:
            raise WorkstationError("busy", TOO_OFTEN)
        seen.append(now)


def _tell(owner: Optional[str], action: str, scope: str, session_id: Optional[str]) -> None:
    """The person's notice. The switch has happened whether or not this files."""
    try:
        from src import hosts, notifications
        who = hosts._account(owner)
        if not who:
            return
        title, body = NOTICE_DESKTOP if (action, scope) == ("restart", "desktop") else NOTICE[action]
        name = _title(str(session_id)) if session_id else ""
        notifications.file([who], kind="vm", actor_id=None, title=title,
                           body=f"{body} The job: {name}." if name else body,
                           link="#/workstation", subject=f"vm:{action}")
    except Exception:  # noqa: BLE001
        logger.exception("the notice that the VM was switched %s was not filed", action)


# ── the service the VMs run in ───────────────────────────────────────────────

async def _start_service(owner: Optional[str]) -> bool:
    """Start the workstation's stopped service, for an admin's own agent on an
    install that gave Pantheon the host's Docker: the panel's Start button
    (`workstation_control`), which is an admin's. Everyone else is told what
    the unanswered call said, and who can start it."""
    from src import workstation_control as wctl
    from src.tool_security import owner_is_admin
    from src.workstation_client import effective_backend
    if not await asyncio.to_thread(owner_is_admin, owner) or not wctl.available():
        return False

    def go() -> bool:
        backend = effective_backend()
        api = wctl.DockerAPI()
        project = wctl.own_project(api)
        if not project:
            return False
        started = False
        wanted = set(wctl.SERVICES.get(backend, ()))
        for row in wctl.workstation_containers(api, project):
            if row["service"] in wanted and row["state"] != "running":
                wctl.act(api, project, row["service"], "start")
                started = True
        return started
    try:
        return await asyncio.to_thread(go)
    except wctl.DockerControlError as e:
        logger.info("the workstation service was not started for %r: %s", owner, e)
        return False


async def _wait_for_service(client, seconds: float = 60.0) -> None:
    until = time.monotonic() + seconds
    while True:
        try:
            await client.health()
            return
        except WorkstationError:
            if time.monotonic() >= until:
                raise
            await sleep_jittered(1.0)


__all__ = ["AGENT_SWITCHES", "DONE_WORDS", "NOTICE", "RECENT_S", "look", "note_use", "switch", "view", "wake"]
