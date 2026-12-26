# SPDX-License-Identifier: AGPL-3.0-or-later
"""The console of a thing on the map: opened, signed in to, read, typed on and
left as it was found. `B2794`, `B2795`.

The owner, 2026-12-25: *"I want to add the optional usage for Serial communication
and be able to access the Out-of-Band management stuff"*. His console server is an
example; nothing here knows one. A console is whatever answers with a prompt, at
the end of SSH or of a serial cable (`console_wire`).

A console is not a shell over a network, and what follows from that is here:

  * **No command has a sign-in or an end of its own.** One session, one line at a
    time. A line is typed, read back as the device echoed it, and only then
    entered. The next one waits for the prompt.
  * **Someone may be on it.** A console that shows a prompt instead of asking for
    a login has somebody signed in, and Pantheon does not type into their
    session. Where a device never asks, a person says so once (`open_prompt`).
  * **It may be in the middle of something**: a question, a boot loader, a half
    typed line. Pantheon answers no question and types nothing in a loader. It
    first asks for the screen again, which enters nothing.
  * **The cable may be in another port.** What answers is held against what
    answered when a person set it up (`facts`), before anything is changed.
  * **What it shows is untrusted**, and may hold secrets: cleaned, those taken
    out, and handed on as text (`console_words`).

WHO. An admin, at a screen, sets one up and may type on it. Apollo looks, with
lines that only look, when a person is there; and changes only through a plan
that was rehearsed (`console_trials`). Nobody else: not a token, a schedule, a
hire or a person who is not an admin.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
import time
from datetime import datetime
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from src import console_wire as W
from src import console_words as CW
from src import infra as I
from src import networks as N
from src import oob
from src.background_tasks import spawn_tracked

logger = logging.getLogger(__name__)

APOLLO = ("nothing", "look", "change")
ANSWER_MAX = 60_000
LINE_SECONDS = 180.0
SILENT_SECONDS = 12.0
#: A console a person left open is closed after this.
IDLE_SECONDS = 600.0
#: And after this once their page no longer asks for its screen: a closed tab.
LEFT_SECONDS = 150.0


class ConsoleRefused(ValueError):
    """A sentence, for the person or the model. `typed` is whether something
    may have been entered before it."""

    def __init__(self, sentence: str, status: int = 400, *, typed: bool = False):
        super().__init__(sentence)
        self.sentence, self.status, self.typed = sentence, status, typed


# ── what is kept ─────────────────────────────────────────────────────────────

def _db():
    from core.database import SessionLocal
    return contextlib.closing(SessionLocal())


def _public(row: Any, by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    way = json.loads(row.way)
    via = by_id.get(way.get("via") or "")
    way["via_name"] = via["name"] if via else ""
    shown = {k: v for k, v in way.items() if k != "host_key"}
    return {"entry": row.entry_id, **shown, "host_key": bool(way.get("host_key")), "says": W.describe(way),
            "family": row.family, "apollo": row.apollo, "open_prompt": bool(row.open_prompt), "twin": bool(row.twin),
            "facts": json.loads(row.facts or "{}"),
            "tested_at": row.tested_at.isoformat() + "Z" if row.tested_at else None}


def listing(db, owner: Optional[str], whole: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """`{entry id: its console}`, for the things that are still on the map."""
    from core.database import InfraConsole
    by_id = {e["id"]: e for e in whole}
    return {r.entry_id: _public(r, by_id)
            for r in db.query(InfraConsole).filter(InfraConsole.account == I.account(owner)) if r.entry_id in by_id}


def _whole(db, owner: Optional[str], agent: Optional[str], for_agent: bool) -> List[Dict[str, Any]]:
    from src.agent_tools.hosts_tools import _admin
    return I.entries(db, owner, admin=_admin(owner), agent=agent, for_agent=for_agent, login_ids=True)


class Console:
    """One thing's console, with everything needed to open it. Never shown."""

    def __init__(self, entry: Dict[str, Any], row: Any, by_id: Dict[str, Dict[str, Any]]):
        self.entry, self.id, self.name = entry, entry["id"], entry["name"]
        self.way: Dict[str, Any] = json.loads(row.way)
        self.family, self.apollo = row.family, row.apollo
        self.open_prompt, self.twin = bool(row.open_prompt), bool(row.twin)
        self.facts: Dict[str, str] = json.loads(row.facts or "{}")
        self.via = by_id.get(self.way.get("via") or "")
        #: SSH to the thing itself signs in to it: there is no second login.
        self.direct = self.way["way"] == "ssh" and self.way.get("via") == self.id and not self.way.get("first")

    @property
    def port_key(self) -> str:
        w = self.way
        return (f"serial:{w['device']}" if w["way"] == "serial" else
                f"{w['way']}:{w.get('via')}:{w.get('port')}:{w.get('suffix') or ''}:{w.get('first') or ''}")


def load(owner: Optional[str], entry_id: str, *, agent: Optional[str] = None, for_agent: bool = False) -> Console:
    """The console of an entry, or `ConsoleRefused`. Blocking."""
    from core.database import InfraConsole
    with _db() as db:
        whole = _whole(db, owner, agent, for_agent)
        by_id = {e["id"]: e for e in whole}
        entry = by_id.get(entry_id)
        if entry is None:
            raise ConsoleRefused("That is not on the map any more.", 404)
        row = (db.query(InfraConsole).filter(InfraConsole.account == I.account(owner),
                                             InfraConsole.entry_id == entry_id).first())
        if row is None:
            raise ConsoleRefused(f"“{entry['name']}” has no console set up. A person sets one up on the Network page.", 404)
        return Console(entry, row, by_id)


def may(owner: Optional[str]) -> Optional[str]:
    """Why this account may not use consoles now, or None. Blocking."""
    from src.agent_tools.hosts_tools import _admin
    if not _admin(owner):
        return "Only an admin uses consoles: they are the way in to everything else."
    return oob.refusal()


def _clean_way(data: Dict[str, Any], entry: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    if data.get("way") == "serial":
        device, baud = str(data.get("device") or ""), data.get("baud") or 9600
        if device not in W.serial_ports():
            raise ConsoleRefused(f"There is no serial port {device[:80] or 'chosen'} on the machine Pantheon runs on.")
        if baud not in W.BAUDS:
            raise ConsoleRefused(f"The speed is one of {', '.join(map(str, W.BAUDS))}.")
        return {"way": "serial", "device": device, "baud": baud}
    if data.get("way") != "ssh":
        if data.get("way") != "clear":
            raise ConsoleRefused("A console is reached over “ssh”, a “serial” cable or, for old gear, “clear”: Telnet.")
    via = by_id.get(str(data.get("via") or entry["id"]))
    if via is None:
        raise ConsoleRefused("Pick the console server on the map. If it is not there yet, add it first.")
    closed_way(via)
    clear = data["way"] == "clear"
    classical = data.get("classical") is True and not clear
    old_way({"way": data["way"], "classical": classical})
    port = (23 if clear else 22) if data.get("port") in (None, "") else data["port"]
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ConsoleRefused("The port is a number from 1 to 65535.")
    suffix, first = str(data.get("suffix") or "").strip(), str(data.get("first") or "").strip()
    if suffix and not re.fullmatch(r"[\w.:+@/-]{1,64}", suffix):
        raise ConsoleRefused("What goes after the user name is letters, digits and : . + @ / - only, such as :port03.")
    if first:
        try:
            CW.plain(first)
        except CW.LineRefused as e:
            raise ConsoleRefused(str(e)) from None
    key = str(data.get("host_key") or "")
    if key:
        from src import host_ssh as S
        try:
            key = S.clean_host_key(key)
        except S.SSHError as e:
            raise ConsoleRefused(str(e)) from None
    if clear:
        return {"way": "clear", "via": via["id"], "port": port, "first": first}
    return {"way": "ssh", "via": via["id"], "port": port, "suffix": suffix, "first": first, "host_key": key,
            "classical": classical}


def old_way(way: Dict[str, Any]) -> None:
    """`ConsoleRefused` for a way that needs what an admin has not allowed:
    asked when it is set up and again each time it opens."""
    level = oob.old_gear()
    if way["way"] == "clear" and level != "clear":
        raise ConsoleRefused("Telnet is off: the login and everything after it cross that network readable. An admin allows it for "
                             "old gear in Settings → Networks, under Out-of-band.")
    if way.get("classical") and level not in ("ssh", "clear"):
        raise ConsoleRefused("A key exchange that is not post-quantum is off. An admin allows it for old gear in Settings → "
                             "Networks, under Out-of-band.")


def closed_way(via: Dict[str, Any]) -> None:
    """A console is reached only inside a network an admin marked, so that
    everything `oob` holds is in place before a login goes there."""
    if not via.get("at"):
        raise ConsoleRefused(f"“{via['name']}” has no address on the map.")
    if N.oob_network_of(via["at"]) is None:
        raise ConsoleRefused(f"“{via['name']}” is not in an out-of-band network. An admin marks that network in Settings → "
                             "Networks first, which closes it to everything but its consoles.")
    if not N.host_allowed(via["at"]):
        raise ConsoleRefused("This run may not reach that network.")


#: What may change without what answered there having to be asked again.
_LOOSE = ("classical", "from")


def save(owner: str, entry_id: str, data: Dict[str, Any]) -> str:
    """Keep how a thing's console is reached: a person's, on the Network page.
    What answered before stays only while the way there does."""
    from core.database import InfraConsole
    with _db() as db:
        whole = _whole(db, owner, None, False)
        by_id = {e["id"]: e for e in whole}
        entry = by_id.get(entry_id)
        if entry is None:
            raise ConsoleRefused("That is not on the map any more.", 404)
        row = db.query(InfraConsole).filter(InfraConsole.account == I.account(owner), InfraConsole.entry_id == entry_id).first()
        before = json.loads(row.way) if row else {}
        if data.get("way") == "ssh" and not data.get("host_key") and before.get("way") == "ssh" \
                and (before.get("via"), before.get("port")) == (data.get("via") or entry_id, data.get("port") or 22):
            data = {**data, "host_key": before.get("host_key")}
        way = _clean_way(data, entry, by_id)
        if data.get("from") in by_id:       # the machine Pantheon runs on (`console_trials.path_problem`)
            way["from"] = data["from"]
        family = data.get("family")
        if family not in CW.FAMILIES:
            raise ConsoleRefused(f"What kind of command line it is: one of {', '.join(CW.FAMILIES)}.")
        apollo = data.get("apollo") or "look"
        if apollo not in APOLLO:
            raise ConsoleRefused(f"What Apollo may do there is one of {', '.join(APOLLO)}.")
        if apollo == "change" and family not in CW.CHANGES:
            raise ConsoleRefused("Apollo can look at this kind of console and never change anything on it.")
        if way["way"] == "clear" and apollo == "change":
            raise ConsoleRefused("Over Telnet anyone on that network can type along, so Apollo looks there and changes nothing.")
        if way["way"] == "ssh" and way["via"] == entry_id and not way["first"] and apollo == "change":
            raise ConsoleRefused(f"“{entry['name']}” is itself what the out-of-band network stands on, so only a person "
                                 "changes it. Apollo can look.")
        if row is None:
            row = InfraConsole(entry_id=entry_id, account=I.account(owner))
            db.add(row)
        elif {k: v for k, v in before.items() if k not in _LOOSE} != {k: v for k, v in way.items() if k not in _LOOSE} \
                or row.family != family:
            row.facts, row.tested_at = "{}", None
        row.way, row.family, row.apollo = json.dumps(way), family, apollo
        row.open_prompt, row.twin = data.get("open_prompt") is True, data.get("twin") is True
        tried = row.tested_at is not None
        db.commit()
    _audit("console_set_up", owner, entry, {"how": way["way"], "apollo": apollo, "twin": data.get("twin") is True,
                                            "classical_ssh": way.get("classical") is True, "in_the_clear": way["way"] == "clear"})
    return f"The console of “{entry['name']}” is kept." + ("" if tried else " Try it once, and Apollo can use it.")


def forget(owner: str, entry_id: str) -> str:
    from core.database import InfraConsole
    c = load(owner, entry_id)
    with _db() as db:
        db.query(InfraConsole).filter(InfraConsole.account == I.account(owner), InfraConsole.entry_id == entry_id).delete()
        db.commit()
    _audit("console_removed", owner, c.entry, {})
    return f"The console of “{c.name}” is gone from here."


def _keep_facts(owner: str, entry_id: str, found: Dict[str, str], way: Dict[str, Any]) -> bool:
    """What answered over `way`, kept while that is still the way there: whether
    it was. Someone may have set the console up anew while it was being asked."""
    from core.database import InfraConsole
    from src.utc_clock import utcnow_naive
    with _db() as db:
        kept = (db.query(InfraConsole).filter(InfraConsole.account == I.account(owner), InfraConsole.entry_id == entry_id,
                                              InfraConsole.way == json.dumps(way))
                .update({"facts": json.dumps(found), "tested_at": utcnow_naive()}, synchronize_session=False))
        db.commit()
        return bool(kept)


def _audit(action: str, owner: Optional[str], entry: Dict[str, Any], detail: Dict[str, Any], agent: Optional[str] = None) -> None:
    from src.events import record_access_audit
    record_access_audit(action, actor=owner or "", actor_id=str(agent or ""), subject="infra", subject_id=entry["id"],
                        detail={"name": entry["name"], **detail})


# ── a session ────────────────────────────────────────────────────────────────

#: One session to a port at a time, in this Pantheon: `{port_key: who has it}`.
_open: Dict[str, str] = {}
#: Ports a plan has from its first session to its last, `{port_key: (it, who)}`:
#: nobody else gets on between two of them, where the way back would not get in.
_kept: Dict[str, Tuple[object, str]] = {}
#: The plan this runs for, in the shape `_kept` holds.
_work: "contextvars.ContextVar[Optional[object]]" = contextvars.ContextVar("pantheon_console_work", default=None)


def _on(key: str) -> Optional[str]:
    """Who else is on a port, or has it for a plan."""
    it, who = _kept.get(key, (None, ""))
    return _open.get(key) or (who if it is not None and it is not _work.get() else None)


@contextlib.contextmanager
def kept_for(consoles: Iterable[Console], who: str) -> Iterator[Optional[str]]:
    """These consoles for one plan while it runs: None, or, with none of them kept,
    the sentence that says who is on one."""
    keys, it = {c.port_key for c in consoles}, object()
    taken = next((on for key in keys for on in [_on(key)] if on), None)
    if taken:
        yield f"{taken} is on that console now. One at a time."
        return
    _kept.update(dict.fromkeys(keys, (it, who)))
    was = _work.set(it)
    try:
        yield
    finally:
        _work.reset(was)
        for key in keys:
            _kept.pop(key, None)


async def _login(owner: Optional[str], entry: Dict[str, Any], *, agent: Optional[str], session_id: Optional[str]
                 ) -> Dict[str, Any]:
    """The login linked to a thing, by the vault's own rules."""
    from src import vault as V
    link = entry.get("login")
    if not link:
        raise ConsoleRefused(f"No login is linked to “{entry['name']}”. A person drags one onto it on the Network page.")

    def locked() -> bool:
        with _db() as db:
            return V.is_locked(db, owner)
    if await asyncio.to_thread(locked):
        raise ConsoleRefused(V.LOCKED_SENTENCE)
    with _db() as db:
        try:
            return await V.resolve(db, owner, link["id"], by="console", session=session_id, agent=agent)
        except V.VaultRefused as e:
            raise ConsoleRefused(e.sentence) from None


class Session:
    """One open console. Everything that types goes through `_type`, which asks
    whether everything there is stopped, every time."""

    def __init__(self, console: Console, who: str):
        self.c, self.who = console, who
        self.wire: Any = None
        self.secrets: List[str] = []
        self.password = ""              # of the device itself, once typed there
        self.at: Dict[str, str] = {"at": "nothing"}
        self.signed_in = self.enabled = self.held = False
        self.ours = False               # whether the session there is Pantheon's to leave
        self.typed = False              # whether a line was entered on the device
        self.screen = ""                # for a person watching
        self.used = self.read_at = time.monotonic()
        self.silent = SILENT_SECONDS    # how long an answer may pause
        self.brisk = False              # a network and not a cable: what is awaited is done when it is there
        self.lock = asyncio.Lock()

    # -- opening and closing

    def _gate(self, owner: Optional[str]) -> None:
        """`ConsoleRefused` where this may not be opened now. Blocking."""
        refused = may(owner)
        if refused:
            raise ConsoleRefused(refused, 409)
        old_way(self.c.way)
        if self.c.way["way"] != "serial":
            if self.c.via is None:
                raise ConsoleRefused(f"What the console of “{self.c.name}” goes through is not on the map any more.")
            closed_way(self.c.via)

    def _stopped(self) -> bool:
        """Whether a person stopped everything this is part of. Blocking."""
        return oob.stopped()

    async def open(self, owner: Optional[str], *, agent: Optional[str] = None, session_id: Optional[str] = None) -> None:
        c = self.c
        await asyncio.to_thread(self._gate, owner)
        taken = _on(c.port_key)
        if taken:
            raise ConsoleRefused(f"{taken} is on that console now. One at a time.", 409)
        _open[c.port_key], self.held = self.who, True
        try:
            if c.way["way"] == "serial":
                self.wire = await W.SerialWire.open(device=c.way["device"], baud=c.way["baud"])
            elif c.way["way"] == "clear":
                self.wire = await W.ClearWire.open(name=c.via["name"], address=c.via["at"], port=c.way["port"])
            else:
                login = await _login(owner, c.via, agent=agent, session_id=session_id)
                self.secrets += [v for v in (login.get("secret"), login.get("otp")) if v]
                self.wire = await W.SSHWire.open(
                    name=c.via["name"], address=c.via["at"], port=c.way.get("port") or 22,
                    user=f"{login.get('username') or ''}{c.way.get('suffix') or ''}", secret=login.get("secret") or "",
                    host_key=c.way.get("host_key") or "", classical=c.way.get("classical") is True)
        except W.WireRefused as e:
            await self.close()
            raise ConsoleRefused(str(e), 502) from None
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Sign out of what was signed in to here, and let go. Never raises."""
        try:
            if self.ours and self.wire is not None and not self.wire.gone and not self._stopped():
                if self.at["at"] == "prompt" and self.at.get("mode"):
                    await self._leave("end")
                if self.enabled and not self.signed_in:
                    await self._leave("disable")
                if self.signed_in and self.at["at"] == "prompt":
                    await self._leave(CW.LEAVE.get(self.c.family, "exit"))
        except Exception:  # noqa: BLE001 — whatever it was, the wire is closed below
            logger.warning("a console was not signed out of", exc_info=True)
        finally:
            if self.held:
                _open.pop(self.c.port_key, None)
                self.held = False
            if self.wire is not None:
                await self.wire.close()

    async def _leave(self, line: str) -> None:
        await self._type(line.encode() + b"\r")
        self.at = CW.where(await self._listen(quiet=0.5, most=4), self.c.family)

    # -- reading and typing

    async def _type(self, data: bytes) -> None:
        if await asyncio.to_thread(self._stopped):
            raise ConsoleRefused(oob.STOPPED, 409, typed=self.typed)
        self.used = time.monotonic()
        try:
            await self.wire.write(data)
        except W.WireRefused as e:
            raise ConsoleRefused(str(e), 502, typed=self.typed) from None

    async def _listen(self, *, quiet: float = 0.8, most: float = 15.0, till_prompt: bool = False, echo: str = "") -> str:
        """What it shows until it is quiet. With `till_prompt`, a pause in the
        middle of a long answer is not the end of it: it goes on until it waits
        for something, or says nothing for `SILENT_SECONDS`."""
        raw, began, last = b"", time.monotonic(), time.monotonic()
        # Waiting for something is quiet enough soon; a pause in an answer is not.
        short = quiet if till_prompt else min(quiet, 0.3)
        while time.monotonic() - began < most and len(raw) < ANSWER_MAX * 4:
            try:
                got = await self.wire.read(short)
            except W.WireRefused as e:
                self._show(raw)
                raise ConsoleRefused(str(e), 502, typed=self.typed) from None
            if got:
                raw += got
                last = time.monotonic()
                if self.brisk and echo and _echoed(CW.clean(raw), echo):
                    break
                continue
            now = CW.where(CW.clean(raw), self.c.family)["at"]
            if not till_prompt:
                if now in ("login", "password", "prompt") or time.monotonic() - last >= quiet:
                    break
                continue
            if now == "more" and not await asyncio.to_thread(self._stopped):
                await self.wire.write(b" ")
                last = time.monotonic()
            elif now not in ("nothing", "unknown") or time.monotonic() - last > self.silent:
                break
        self._show(raw)
        return CW.clean(raw)

    def _show(self, raw: bytes) -> None:
        self.screen = (self.screen + CW.clean(raw))[-ANSWER_MAX:]

    def scrubbed(self, text: str) -> str:
        from src.vault import scrub
        return CW.hide_secrets(scrub(text, self.secrets))

    async def _wait(self, **kw: Any) -> str:
        said = await self._listen(**kw)
        self.at = CW.where(said, self.c.family)
        return said

    # -- signing in

    async def begin(self, owner: Optional[str], *, agent: Optional[str] = None, session_id: Optional[str] = None) -> None:
        """From whatever it shows to a prompt that is ours, or `ConsoleRefused`
        with nothing entered."""
        c = self.c
        await self._wait(quiet=1.2, most=8)
        if c.way.get("first") and self.at["at"] != "loader":
            await self._type(c.way["first"].encode() + b"\r")
            await self._wait(quiet=1.5, most=10)
        if self.at["at"] in ("nothing", "unknown"):
            await self._wake()
        if self.at["at"] == "press":
            await self._type(b"\r")
            await self._wait(quiet=1.2, most=8)
        at = self.at["at"]
        if at == "loader":
            raise ConsoleRefused(f"“{c.name}” is in its boot loader, where one line can erase it. Nothing was typed. A person "
                                 "looks at it on its console.")
        if at in ("question", "more"):
            raise ConsoleRefused(f"“{c.name}” is waiting for an answer to someone: “{self.at.get('asks') or 'more'}”. Nothing "
                                 "was typed. A person answers it on its console.")
        if at == "prompt":
            if self.at.get("mode"):
                raise ConsoleRefused(f"Someone is in the middle of configuring “{c.name}” on this console. Nothing was typed.")
            if c.direct:
                self.signed_in = True
            elif not c.open_prompt:
                raise ConsoleRefused(f"Someone is signed in on the console of “{c.name}”, or it never asks who is there. "
                                     "Nothing was typed. A person signs out there, or says in its Console settings that it "
                                     "never asks.")
            self.ours = True
            return
        if at not in ("login", "password"):
            raise ConsoleRefused(f"“{c.name}” shows nothing Pantheon knows as a prompt, so nothing was typed."
                                 + (f" The last it said: “{self.scrubbed(self.at['last'])}”." if self.at.get("last") else
                                    " Is it on, and is the speed right?"))
        await self.sign_in(owner, agent=agent, session_id=session_id)

    async def _wake(self) -> None:
        """Ask it to show where it is without entering anything; only when it
        says nothing at all, enter a line that means nothing to any of them."""
        await self._type(b"\x0c")
        said = await self._wait(quiet=1.0, most=3)
        if self.at["at"] in ("nothing", "unknown") and not said.replace("^L", "").strip():
            await self._type(b"\x15!")
            await self._wait(quiet=0.8, most=2)
            await self._type(b"\r")
            await self._wait(quiet=1.5, most=6)
            if self.at["at"] == "password":         # it took the mark for a name
                await self._type(b"\r")
                await self._wait(quiet=4.0, most=12)

    async def sign_in(self, owner: Optional[str], *, agent: Optional[str] = None, session_id: Optional[str] = None) -> None:
        """At a login prompt: the name, then the password only where a password
        is asked for."""
        c = self.c
        login = await _login(owner, c.entry, agent=agent, session_id=session_id)
        secret = login.get("secret") or ""
        self.secrets += [v for v in (secret, login.get("otp")) if v]
        if not secret or not all(" " <= ch <= "~" for ch in f"{login.get('username') or ''}{secret}") or len(secret) > 200:
            raise ConsoleRefused(f"The login linked to “{c.name}” is not a user name and a password a console takes.")
        if self.at["at"] == "login":
            await self._type((login.get("username") or "").encode() + b"\r")
            await self._wait(quiet=1.0, most=10)
        if self.at["at"] != "password":
            raise ConsoleRefused(f"“{c.name}” did not ask for a password, so none was typed.")
        self.password = secret
        await self._type(secret.encode() + b"\r")
        await self._wait(quiet=1.5, most=20)
        if self.at["at"] != "prompt":
            raise ConsoleRefused(f"“{c.name}” did not take the login linked to it." if self.at["at"] in ("login", "password")
                                 else f"“{c.name}” took the login and then showed nothing Pantheon knows as a prompt.")
        self.signed_in = self.ours = True

    async def raise_rights(self) -> None:
        """`enable`, where a command line has it and a change needs it. The
        password is the login's; a device that wants another one is a person's."""
        if self.c.family != "show" or self.at.get("end") == "#":
            return
        await self._type(b"enable\r")
        await self._wait(quiet=1.0, most=8)
        # Never the console server's: where nobody signed in here, nothing is typed.
        if self.at["at"] == "password" and self.password:
            await self._type(self.password.encode() + b"\r")
            await self._wait(quiet=1.0, most=8)
        if self.at["at"] == "password":
            await self._type(b"\x03")
            await self._wait(quiet=1.0, most=5)
        if self.at.get("end") != "#":
            raise ConsoleRefused(f"The login for “{self.c.name}” may look and not change anything there.")
        self.enabled = True

    # -- one line

    async def line(self, text: str) -> str:
        """`_line`, as a person or a model may read it."""
        return self.scrubbed(await self._line(text))[:ANSWER_MAX]

    async def _line(self, text: str) -> str:
        """Type one line, see it as the device echoed it, enter it, and answer
        what came until the next prompt. The caller has judged the line."""
        text = CW.plain(text)
        if self.at["at"] != "prompt":
            raise ConsoleRefused(f"“{self.c.name}” is not at a prompt, so nothing was typed.", typed=self.typed)
        before = dict(self.at)
        await self._type(text.encode())
        echo = await self._listen(quiet=0.4, most=6, echo=text)
        if not _echoed(echo, text):
            echo += await self._listen(quiet=1.5, most=4)
        if not _echoed(echo, text):
            await self._type(b"\x15\x03")
            await self._wait(quiet=1.0, most=4)
            raise ConsoleRefused(f"“{self.c.name}” did not show “{text}” as it was typed, so it was not entered.",
                                 typed=self.typed)
        self.typed = True
        await self._type(b"\r")
        said = await self._wait(quiet=0.2 if self.brisk else 0.6, most=LINE_SECONDS, till_prompt=True)
        body = _body(said)
        if self.at["at"] == "question":
            asks = self.at.get("asks", "")
            await self._type(b"\x03")
            await self._wait(quiet=1.0, most=5)
            raise ConsoleRefused(f"“{text}” made “{self.c.name}” ask “{self.scrubbed(asks)}”. Pantheon answers no question, so "
                                 "it was called off.", typed=True)
        if self.at["at"] != "prompt" or (self.c.family == "show" and self.at.get("name") != before.get("name")
                                         and not text.lower().startswith("hostname ")):
            raise ConsoleRefused(f"After “{text}”, “{self.c.name}” did not come back to its prompt, so what it did is not "
                                 f"known. The last it said: “{self.scrubbed(body[-200:].strip())}”.", typed=True)
        return body

    #: The look whose answer is the whole configuration.
    whole = CW.STATE

    async def state(self) -> List[str]:
        """The whole configuration, as two looks at it can be compared. It holds
        what `scrubbed` takes out, so it stays in this process."""
        return CW.state_lines(await self._line(self.whole))

    async def look(self, text: str) -> str:
        if not CW.look(self.c.family, text):
            raise ConsoleRefused(f"“{text}” is not a line that only looks. " + LOOKS.get(self.c.family, LOOKS["other"]),
                                 typed=self.typed)
        return await self.line(text)

    async def who_is_it(self) -> Dict[str, str]:
        """What answers: its name, serial, model and version as it says them."""
        answers = {}
        for ask in CW.IDENTITY[self.c.family]:
            answers[ask] = await self.look(ask)
        found = CW.facts(self.c.family, answers)
        if self.c.family == "show":
            found["name"] = self.at.get("name", "")
        return found


LOOKS = {
    "show": "On this console it is `show …`, with `| include`, `| exclude`, `| begin` or `| section` after it.",
    "display": "On this console it is `display …`, with `| include`, `| exclude` or `| begin` after it.",
    "get": "On this console it is `get …` or `show …`, with `| grep` after it.",
    "print": "On this console it is a menu and `print`, such as `/interface print` or `/ip address print`.",
    "unix": "On this console it is one plain question, such as `ip -br addr`, `systemctl --failed`, `df -h` or "
            "`journalctl -n 50 --no-pager`.",
    "bmc": "On this console it is `racadm get…`, `racadm lclog view` or `show …`.",
    "other": "Pantheon does not know this command line, so only a person types there.",
}


def _echoed(shown: str, typed: str) -> bool:
    """Whether the device shows the line as typed: whole, wrapped at its
    screen's edge, or scrolled sideways with a `$` in front of its end."""
    flat, want = "".join(shown.split()), "".join(typed.split())
    if flat.endswith(want):
        return True
    tail = flat.rsplit("$", 1)[-1] if "$" in flat else ""
    return len(tail) >= 10 and want.endswith(tail)


def _body(said: str) -> str:
    """An answer without the rest of the entered line and without the prompt
    after it."""
    lines = said.split("\n")
    return "\n".join(ln for ln in (lines[1:-1] if len(lines) > 1 else []) if len(ln) > 200 or not CW._MORE.fullmatch(ln.strip() or "."))


@contextlib.asynccontextmanager
async def session(console: Console, owner: Optional[str], *, who: str, agent: Optional[str] = None,
                  session_id: Optional[str] = None):
    """An opened console at a prompt that is ours, signed out of afterwards."""
    s = Session(console, who)
    await s.open(owner, agent=agent, session_id=session_id)
    try:
        await s.begin(owner, agent=agent, session_id=session_id)
        yield s
    finally:
        await asyncio.shield(s.close())


def another(known: Dict[str, str], found: Dict[str, str]) -> Optional[str]:
    """What says this is not the device a person set the console up with."""
    for what in ("serial", "name", "model"):
        if known.get(what) and found.get(what) and known[what] != found[what]:
            return f"its {what} is “{found[what]}”, and was “{known[what]}”"
    if known.get("serial") and not found.get("serial"):
        return "it does not say its serial number, and did"
    return None


# ── what Apollo asks ─────────────────────────────────────────────────────────

def person_is_there(owner: Optional[str], session_id: Optional[str]) -> bool:
    """Whether a person typed in this chat lately: the seal the server puts on
    their messages, which a schedule, a token or another agent's chat has none of."""
    from src.infra_words import person_words
    from src.outbound_fetch import in_token_run
    from src.tool_execution import _hired_call
    return bool(not in_token_run() and not _hired_call.get() and person_words(session_id, owner))


NOBODY = ("Consoles are for when a person is in the chat, and nobody typed in this one. Tell them what you would have looked "
          "at.")


async def ask(owner: Optional[str], entry: Dict[str, Any], line: str, *, agent: Optional[str], session_id: Optional[str]) -> str:
    """`infra read` on a console: one line that only looks."""
    if not await asyncio.to_thread(person_is_there, owner, session_id):
        raise ConsoleRefused(NOBODY)
    c = await asyncio.to_thread(load, owner, entry["id"], agent=agent, for_agent=True)
    if c.apollo == "nothing" or not c.facts:
        raise ConsoleRefused(f"The person " + ("keeps Apollo off" if c.facts else "has not tried") + f" the console of “{c.name}”.")
    try:
        line = CW.plain(line)
    except CW.LineRefused as e:
        raise ConsoleRefused(str(e)) from None
    if not CW.look(c.family, line):
        raise ConsoleRefused(f"“{line}” is not a line that only looks, so it was not typed. " + LOOKS[c.family]
                             + " A change goes through `infra change`, rehearsed on a spare first.")
    outcome = "ok"
    try:
        async with session(c, owner, who="Apollo", agent=agent, session_id=session_id) as s:
            name = s.at.get("name", "")
            if c.family == "show" and c.facts.get("name") and name != c.facts["name"]:
                raise ConsoleRefused(f"What answers calls itself “{s.scrubbed(name)}”, and this console was set up with "
                                     f"“{c.facts['name']}”. Is the cable in another port? A person tries the console again.")
            return await s.look(line)
    except ConsoleRefused as e:
        outcome = e.sentence[:300]
        raise
    finally:
        await asyncio.to_thread(_audit, "console_look", owner, c.entry, {"line": line, "outcome": outcome}, agent)


# ── a person, at the Network page ────────────────────────────────────────────

async def keys(owner: str, entry_id: str, via_id: str, port: Any) -> List[Dict[str, str]]:
    """The SSH keys of what a console goes through, for a person to compare."""
    from src import host_ssh as S
    refused = await asyncio.to_thread(may, owner)
    if refused:
        raise ConsoleRefused(refused, 409)

    def read() -> Dict[str, Any]:
        with _db() as db:
            whole = _whole(db, owner, None, False)
        via = next((e for e in whole if e["id"] == (via_id or entry_id)), None)
        if via is None:
            raise ConsoleRefused("Pick the console server on the map.", 404)
        closed_way(via)
        return via
    via = await asyncio.to_thread(read)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ConsoleRefused("The port is a number from 1 to 65535.")
    try:
        return await S.scan(via["at"], port)
    except S.SSHError as e:
        raise ConsoleRefused(str(e), 502) from None


async def try_it(owner: str, entry_id: str) -> Dict[str, Any]:
    """The person's *Try it*: sign in, ask it who it is, keep that, sign out."""
    c = await asyncio.to_thread(load, owner, entry_id)
    outcome = "ok"
    try:
        async with session(c, owner, who="The console test") as s:
            found = await s.who_is_it() if c.family != "other" else {"name": s.at.get("name", "")}
    except ConsoleRefused as e:
        outcome = e.sentence[:300]
        raise
    finally:
        await asyncio.to_thread(_audit, "console_tried", owner, c.entry, {"outcome": outcome})
    new = another(c.facts, found) if c.facts else None
    if not await asyncio.to_thread(_keep_facts, owner, entry_id, found, c.way):
        raise ConsoleRefused(f"The console of “{c.name}” was set up anew while it was tried, so what answered was not kept. Try it again.", 409)
    said = ", ".join(f"{k} {found[k]}" for k in ("model", "version", "serial") if found.get(k))
    return {"facts": found, "done": f"“{c.name}” answered" + (f": {said}." if said else ".")
            + (f" It is another one than before: {new}." if new else "")
            + ("" if found.get("serial") or c.family == "other" else " It does not say its serial number in a way Pantheon "
               "reads, so Apollo can look there and not change anything.")}


#: Consoles a person has open: `{(account, entry id): Session}`.
_live: Dict[Tuple[str, str], Session] = {}
KEYS = {"enter": b"\r", "ctrl-c": b"\x03", "ctrl-d": b"\x04", "ctrl-z": b"\x1a", "space": b" ", "escape": b"\x1b", "q": b"q"}


async def _sweep(key: Tuple[str, str], s: Session, owner: str) -> None:
    """Closes a console nobody used for a while, or that its person may not be on
    any more: everything was stopped, consoles are off, they are no admin now."""
    while _live.get(key) is s:
        await asyncio.sleep(2)
        now = time.monotonic()
        if s.wire.gone or now - s.used > IDLE_SECONDS or now - s.read_at > LEFT_SECONDS or await asyncio.to_thread(may, owner):
            _live.pop(key, None)
            await s.close()


@contextlib.asynccontextmanager
async def _mine(owner: str, entry_id: str):
    """Their open session, held for one press or one look at a time: two readers
    would each get half of what it says."""
    s = _live.get((I.account(owner), entry_id))
    if s is None:
        raise ConsoleRefused("This console is not open any more.", 409)
    async with s.lock:
        yield s


def _seen(s: Session) -> Dict[str, Any]:
    return {"screen": s.screen[-20_000:], "at": s.at["at"], "signed_in": s.signed_in, "gone": s.wire.gone or ""}


async def person_open(owner: str, entry_id: str) -> Dict[str, Any]:
    c = await asyncio.to_thread(load, owner, entry_id)
    key = (I.account(owner), entry_id)
    s = _live.get(key)
    if s is None:
        s = Session(c, owner)
        await s.open(owner)
        _live[key] = s
        spawn_tracked(_sweep(key, s, owner))
        await asyncio.to_thread(_audit, "console_opened", owner, c.entry, {})
        try:
            async with s.lock:
                await s._wait(quiet=0.8, most=4)
                if c.way.get("first") and s.at["at"] != "loader":
                    await s._type(c.way["first"].encode() + b"\r")
                    await s._wait(quiet=1.0, most=6)
        except ConsoleRefused:
            _live.pop(key, None)
            await s.close()
            raise
    return _seen(s)


async def person_read(owner: str, entry_id: str) -> Dict[str, Any]:
    async with _mine(owner, entry_id) as s:
        s.read_at = time.monotonic()
        said = await s._listen(quiet=0.05, most=0.5)
        if said.strip():
            s.at = CW.where(s.screen[-2000:], s.c.family)
        return _seen(s)


async def person_sign_in(owner: str, entry_id: str) -> Dict[str, Any]:
    """The linked login typed for them, so nobody reads it off a screen."""
    async with _mine(owner, entry_id) as s:
        s.at = CW.where(s.screen[-2000:], s.c.family)
        if s.at["at"] not in ("login", "password"):
            raise ConsoleRefused("It is not asking for a login now.")
        await s.sign_in(owner)
        return _seen(s)


def warns(family: str, line: str) -> Optional[str]:
    """What to say to a person before their line is entered, or None for one
    that only looks. It is their console: they are told, never stopped."""
    if CW.look(family, line):
        return None
    if family == "unix":
        from netagent import guard
        verdict = guard.check(line)
        why = None if verdict.allowed else verdict.reason
    else:
        why = CW.never(line)
    if why:
        _, left, because = why.partition("is left to a person: ")
        return f"Careful: {because if left else why[0].lower() + why[1:]} Nothing puts it back by itself."
    return "This may change the device, and nothing puts it back by itself."


async def person_type(owner: str, entry_id: str, *, line: Optional[str], key: Optional[str], hidden: bool, sure: bool
                      ) -> Dict[str, Any]:
    async with _mine(owner, entry_id) as s:
        if key is not None:
            if key not in KEYS:
                raise ConsoleRefused(f"The keys are {', '.join(KEYS)}. A serial break is not one of them.")
            data, said = KEYS[key], f"[{key}]"
        else:
            text = str(line or "")
            if len(text) > 1000 or not all(" " <= ch <= "~" for ch in text):
                raise ConsoleRefused("One line of plain characters at a time.")
            hidden = hidden or CW.where(s.screen[-2000:], s.c.family)["at"] == "password"
            if hidden:
                s.secrets += [text] if text else []
            elif text.strip() and not sure:
                told = warns(s.c.family, text.strip())
                if told:
                    return {**_seen(s), "asks": told, "line": text}
            data, said = text.encode() + b"\r", "[hidden]" if hidden else CW.hide_secrets(text)
        await asyncio.to_thread(_audit, "console_typed", owner, s.c.entry, {"line": said})
        await s._type(data)
        await s._listen(quiet=0.4, most=3)
        s.at = CW.where(s.screen[-2000:], s.c.family)
        return _seen(s)


async def person_close(owner: str, entry_id: str) -> Dict[str, Any]:
    s = _live.pop((I.account(owner), entry_id), None)
    if s is not None:
        await s.close()
        await asyncio.to_thread(_audit, "console_closed", owner, s.c.entry, {})
    return {"closed": True}


def page(networks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the Network page needs to offer a console, for an admin."""
    return {"why": oob.refusal() or "", "stopped": oob.stopped(), "marked": any(n["trust"] == N.OOB for n in networks),
            "old_gear": oob.old_gear(), "ports": W.serial_ports(), "bauds": list(W.BAUDS)}


def on_now() -> List[Dict[str, str]]:
    """Who is on which console, for the card that can stop it."""
    return [{"console": s.c.name, "who": s.who} for s in _live.values()]


__all__ = ["APOLLO", "Console", "ConsoleRefused", "Session", "another", "ask", "closed_way", "forget", "kept_for", "keys", "listing",
           "load", "may", "on_now", "page", "person_close", "person_is_there", "person_open", "person_read", "person_sign_in",
           "person_type", "save", "session", "try_it", "warns"]
