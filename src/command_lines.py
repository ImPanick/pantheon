# SPDX-License-Identifier: AGPL-3.0-or-later
"""The command line of a switch, router or firewall that has no web API, over SSH on an
ordinary network: read, changed through a plan, and saved once it proved itself. `B2911`.

The owner, 2026-12-25: *"Give Apollo ALL of the tools and skills necessary for full
DcOps/NetOps"*. Most switches in the world are only spoken to this way.

It is the console code (`consoles.Session`, `console_wire`) with another door, and never a
second way of typing: a line is echoed before it is entered, no question is answered, and
what a device shows is untrusted text. What differs is where it goes and what holds it:

  * **Where**: the thing's own address, never one in an out-of-band network (that is its
    console, with its own rules), an untrusted one, or a zone Apollo is not let into.
  * **What holds a change**: the plan a person says yes to; the lines nobody but a person
    types (`cli_dialects.never`); the device's own timer, which puts it back unless
    Pantheon signs in again and keeps it (`cli_dialects`); the typed undo; the checks;
    and saving, which comes last and never takes somebody else's unsaved work with it.

WHO. An admin sets one up, compares its key and tries it. Apollo looks and changes for an
admin, with the vault login a person linked, which no model sees.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import time
from typing import Any, Awaitable, Callable, Dict, List, NamedTuple, Optional, Tuple

from src import cli_dialects as D
from src import console_words as CW
from src import consoles as C
from src import infra as I
from src import networks as N
from src import oob
from src.consoles import ConsoleRefused

logger = logging.getLogger(__name__)

APOLLO = C.APOLLO
#: What a model reads of one answer. More is there to be asked for with `| include`.
SHOWN_MAX = 9_000
LOOKS_MAX = 6
MINUTE = 60.0
#: Another look or change on the same device waits this long for its turn.
TURN_SECONDS = 45.0
#: How long a device may say nothing while it commits or saves.
SILENT_SECONDS = 90.0


# ── what is kept ─────────────────────────────────────────────────────────────

def listing(db, owner: Optional[str], whole: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """`{entry id: its command line}`, for the things that are still on the map."""
    from core.database import InfraCommandLine
    here = {e["id"] for e in whole}
    return {r.entry_id: _public(r) for r in db.query(InfraCommandLine).filter(InfraCommandLine.account == I.account(owner)) if r.entry_id in here}


def _public(row: Any) -> Dict[str, Any]:
    way, facts = json.loads(row.way), json.loads(row.facts or "{}")
    d = D.BY_NAME.get(facts.get("os") or "")
    return {"port": way["port"], "classical": way.get("classical") is True, "copies": way.get("copies") is True, "host_key": bool(way.get("host_key")), "family": row.family,
            "apollo": row.apollo, "facts": facts, "maker": d.says if d else "", "changes": bool(d),
            "timer": D.MINUTES if facts.get("timer") == "yes" else 0, "no_timer": d.timer.needs[2] if d and d.timer and facts.get("timer") != "yes" else "",
            "tested_at": row.tested_at.isoformat() + "Z" if row.tested_at else None}


def nightly(row: Any) -> bool:
    """Whether a copy of its configuration is kept each night (`config_copies`)."""
    return json.loads(row.way).get("copies") is True


def set_up_by(row: Any) -> str:
    return json.loads(row.way)["by"]


class Line(C.Console):
    """One thing's command line, with everything needed to open it. Never shown."""

    def __init__(self, entry: Dict[str, Any], row: Any):
        self.entry, self.id, self.name = entry, entry["id"], entry["name"]
        self.as_kept = row.way
        self.way = {"way": "ssh", "via": entry["id"], **json.loads(row.way)}
        self.family, self.apollo, self.via = row.family, row.apollo, entry
        self.facts: Dict[str, str] = json.loads(row.facts or "{}")
        self.open_prompt, self.twin, self.direct = False, False, True
        self.dialect = D.BY_NAME.get(self.facts.get("os") or "")
        self.timed = bool(self.dialect and self.dialect.timer and self.facts.get("timer") == "yes")


def load(owner: Optional[str], entry_id: str, *, agent: Optional[str] = None, for_agent: bool = False) -> Line:
    """The command line of an entry, or `ConsoleRefused`. Blocking."""
    from core.database import InfraCommandLine
    with C._db() as db:
        entry = next((e for e in C._whole(db, owner, agent, for_agent) if e["id"] == entry_id), None)
        if entry is None:
            raise ConsoleRefused("That is not on the map any more.", 404)
        row = db.query(InfraCommandLine).filter(InfraCommandLine.account == I.account(owner), InfraCommandLine.entry_id == entry_id).first()
        if row is None:
            raise ConsoleRefused(f"“{entry['name']}” has no command line set up. A person sets it up on the Network page.", 404)
        return Line(entry, row)


def way_problem(entry: Dict[str, Any]) -> Optional[str]:
    """Why Pantheon does not sign in at this address, or None. Blocking."""
    at, net = entry.get("at"), entry.get("network") or {}
    if not at:
        return f"“{entry['name']}” has no address on the map."
    if net.get("trust") == N.OOB or N.oob_network_of(at):
        return (f"“{entry['name']}” is in an out-of-band network, where the only way in is its console. The person sets that up on the "
                "Network page.")
    if not N.host_allowed(at):
        return "This run may not reach that network."
    return N.untrusted_refusal(at)


def may(owner: Optional[str]) -> Optional[str]:
    from src.agent_tools.hosts_tools import _admin
    return None if _admin(owner) else "Only an admin signs in to a switch or router here, and Apollo only for one."


def save(owner: str, entry_id: str, data: Dict[str, Any]) -> str:
    """Keep how a thing's command line is reached: a person's, on the Network page."""
    from core.database import InfraCommandLine
    from src import host_ssh as S
    port, apollo = data.get("port") or 22, data.get("apollo") or "look"
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ConsoleRefused("The port is a number from 1 to 65535.")
    if apollo not in APOLLO:
        raise ConsoleRefused(f"What Apollo may do there is one of {', '.join(APOLLO)}.")
    classical = data.get("classical") is True
    C.old_way({"way": "ssh", "classical": classical})
    with C._db() as db:
        entry = next((e for e in C._whole(db, owner, None, False) if e["id"] == entry_id), None)
        if entry is None:
            raise ConsoleRefused("That is not on the map any more.", 404)
        problem = way_problem(entry)
        if problem:
            raise ConsoleRefused(problem)
        row = db.query(InfraCommandLine).filter(InfraCommandLine.account == I.account(owner), InfraCommandLine.entry_id == entry_id).first()
        before = json.loads(row.way) if row else {}
        same = (before.get("at"), before.get("port")) == (entry["at"], port)
        key = str(data.get("host_key") or "") or (before.get("host_key") or "" if same else "")
        try:
            key = S.clean_host_key(key) if key else ""
        except S.SSHError as e:
            raise ConsoleRefused(str(e)) from None
        if not key:
            raise ConsoleRefused(f"Compare the SSH key of “{entry['name']}” first: it is how Pantheon knows it is still talking to it.")
        if row is None:
            row = InfraCommandLine(entry_id=entry_id, account=I.account(owner), family="show", facts="{}")
            db.add(row)
        elif not same or key != before.get("host_key"):
            row.facts, row.tested_at = "{}", None
        row.way, row.apollo = json.dumps({"at": entry["at"], "port": port, "host_key": key, "classical": classical,
                                               "by": owner, "copies": data.get("copies") is not False}), apollo
        tried = row.tested_at is not None
        db.commit()
    C._audit("line_set_up", owner, entry, {"apollo": apollo, "classical_ssh": classical})
    return f"The command line of “{entry['name']}” is kept." + ("" if tried else " Try it once, and Apollo can use it.")


def forget(owner: str, entry_id: str) -> str:
    from core.database import InfraCommandLine
    from src import config_copies as copies
    c = load(owner, entry_id)
    with C._db() as db:
        db.query(InfraCommandLine).filter(InfraCommandLine.account == I.account(owner), InfraCommandLine.entry_id == entry_id).delete()
        copies.forget(db, I.account(owner), entry_id)
        db.commit()
    C._audit("line_removed", owner, c.entry, {})
    return f"The command line of “{c.name}” is gone from here, and the copies of its configuration with it."


# ── a session ────────────────────────────────────────────────────────────────

class Held(NamedTuple):
    """`B2923`. A change that works and is not kept yet: the device's own timer still runs."""
    tag: str
    since: float                    # before the timer began, so it has never less left than this says
    before: List[str]
    after: List[str]

    @property
    def late(self) -> bool:
        return time.monotonic() > self.since + D.MINUTES * MINUTE * 0.9


class LineSession(C.Session):
    """A console session on the thing's own SSH."""

    def __init__(self, line: Line, who: str):
        super().__init__(line, who)
        self.d = line.dialect
        self.guesses: List[str] = []
        self.silent, self.brisk = SILENT_SECONDS, True
        self.whole = self.d.whole if self.d else CW.STATE

    def _gate(self, owner: Optional[str]) -> None:
        problem = may(owner) or way_problem(self.c.entry)
        if problem:
            raise ConsoleRefused(problem, 409)
        if self.c.way.get("at") != self.c.entry["at"]:
            raise ConsoleRefused(f"“{self.c.name}” has another address than when its command line was set up. The person compares its key "
                                 "again on the Network page.")
        C.old_way(self.c.way)

    def _stopped(self) -> bool:
        return False

    async def begin(self, owner: Optional[str], *, agent: Optional[str] = None, session_id: Optional[str] = None) -> None:
        if not self.c.family:           # nobody was asked what kind it is: its prompt says
            self.c.family = "show"
            self.guesses = D.families(await self._wait(quiet=1.2, most=10))
            if self.guesses:
                self.c.family = self.guesses[0]
                self.at = CW.where(self.screen, self.c.family)
                self.signed_in = self.ours = True
            else:
                await super().begin(owner, agent=agent, session_id=session_id)
                self.guesses = D.families(self.screen)
        else:
            await super().begin(owner, agent=agent, session_id=session_id)
        # Its own login, so `enable` may be answered with it.
        self.password = next((s for s in self.secrets if "PRIVATE KEY" not in s), "")
        for line in self.d.quiet if self.d else ():
            await self._line(line)      # where it is not taken, pages are turned one by one

    async def _leave(self, line: str) -> None:
        with contextlib.suppress(ConsoleRefused):       # signing out of it is what ends the connection
            await super()._leave(line)

    async def raise_rights(self) -> None:
        if self.d is None or not self.d.set_lines:
            await super().raise_rights()

    async def own(self, lines: Tuple[str, ...], tag: str = "") -> Optional[str]:
        """Lines of Pantheon's own, from `cli_dialects`: what the device said against
        one, or None."""
        for line in lines:
            said = CW.complaint(await self._line(line.format(id=tag) if tag else line))
            if said:
                return self.scrubbed(f"“{line.format(id=tag) if tag else line}”: {said}")
        return None

    async def leave(self) -> None:
        for _ in range(6):
            if not self.at.get("mode"):
                return
            await self._line(self.d.leave)

    async def who_is_it(self) -> Dict[str, str]:
        answers = {ask: await self.look(ask) for ask in CW.IDENTITY[self.c.family]}
        found = CW.facts(self.c.family, answers)
        if self.at.get("name"):
            found["name"] = self.at["name"]
        d = D.of(self.c.family, answers)
        if d:
            found["os"] = d.name
            look, no, _ = d.timer.needs if d.timer else ("", "", "")
            if look:
                with contextlib.suppress(ConsoleRefused):       # a login that may only look is told so when it changes
                    await self.raise_rights()
            found["timer"] = "no" if not d.timer or (look and D.re.search(no, await self._line(look), D.re.I | D.re.M)) else "yes"
        return found

    async def same(self) -> None:
        """`ConsoleRefused` where this is not the device the person tried."""
        found = await self.who_is_it()
        new = C.another(self.c.facts, found) or next((f"its {what} is “{found.get(k)}”, and was “{self.c.facts.get(k)}”" for k, what in (
            ("os", "command line"), ("version", "version"), ("timer", "own timer")) if found.get(k) != self.c.facts.get(k)), None)
        if new:
            raise ConsoleRefused(f"“{self.c.name}” is not as it was when its command line was tried: {new}. Nothing was changed. A person "
                                 "presses “Try it” on the Network page again.")

    async def is_saved(self, state: List[str]) -> Optional[bool]:
        """Whether a restart would bring back what runs now; None where it does not say."""
        if not self.d.kept:
            return True
        said = await self._line(self.d.kept)
        if CW.complaint(said):
            return None
        return D.as_saved(CW.state_lines(said)) == D.as_saved(state)


@contextlib.asynccontextmanager
async def session(line: Line, *, owner: Optional[str], who: str, agent: Optional[str] = None, session_id: Optional[str] = None):
    """An opened command line at a prompt, signed out of afterwards. One at a time on
    one device: the next waits its turn."""
    ends = time.monotonic() + TURN_SECONDS
    while C._on(line.port_key) and time.monotonic() < ends:
        await asyncio.sleep(0.2)
    s = LineSession(line, who)
    await s.open(owner, agent=agent, session_id=session_id)
    try:
        await s.begin(owner, agent=agent, session_id=session_id)
        yield s
    finally:
        await asyncio.shield(s.close())


# ── a person, at the Network page ────────────────────────────────────────────

async def keys(owner: str, entry_id: str, port: Any) -> List[Dict[str, str]]:
    from src import host_ssh as S

    def read() -> Dict[str, Any]:
        with C._db() as db:
            entry = next((e for e in C._whole(db, owner, None, False) if e["id"] == entry_id), None)
        problem = may(owner) or ("That is not on the map any more." if entry is None else way_problem(entry))
        if problem:
            raise ConsoleRefused(problem, 409)
        return entry
    entry = await asyncio.to_thread(read)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        raise ConsoleRefused("The port is a number from 1 to 65535.")
    try:
        return await S.scan(entry["at"], port)
    except S.SSHError as e:
        raise ConsoleRefused(str(e), 502) from None


async def try_it(owner: str, entry_id: str) -> Dict[str, Any]:
    """The person's *Try it*: sign in, see what kind of command line it is, ask what it
    is, keep that, sign out. Nobody is asked what they would have to look up."""
    from core.database import InfraCommandLine
    from src.utc_clock import utcnow_naive
    c = await asyncio.to_thread(load, owner, entry_id)
    outcome, found = "ok", {}
    c.dialect, c.family = None, ""
    try:
        async with session(c, owner=owner, who="The person's try") as s:
            for family in s.guesses:
                c.family, asked = family, CW.IDENTITY[family]
                s.at = CW.where(s.screen, family)
                if not asked or not CW.complaint(await s.look(asked[0])):
                    found = await s.who_is_it()
                    break
        if not found:
            raise ConsoleRefused(f"“{c.name}” took the login, and Pantheon does not know its command line, so nothing was typed that could "
                                 "change it. If it has a web API, put its port on the map instead.")
        if c.family == "unix":
            raise ConsoleRefused(f"“{c.name}” is a Linux or Unix machine. Use “Let Apollo in” for it, a line above.")
    except ConsoleRefused as e:
        outcome = e.sentence[:300]
        raise
    finally:
        await asyncio.to_thread(C._audit, "line_tried", owner, c.entry, {"outcome": outcome})
    new = C.another(c.facts, found) if c.facts else None

    def keep() -> Dict[str, Any]:
        with C._db() as db:
            row = db.query(InfraCommandLine).filter(InfraCommandLine.account == I.account(owner), InfraCommandLine.entry_id == entry_id).first()
            if row is None:
                raise ConsoleRefused("Its command line was removed meanwhile.", 409)
            if row.way != c.as_kept:
                raise ConsoleRefused(f"The command line of “{c.name}” was set up anew while it was tried, so what answered was not kept. Try it again.", 409)
            row.family, row.facts, row.tested_at = c.family, json.dumps(found), utcnow_naive()
            db.commit()
            return _public(row)
    got = await asyncio.to_thread(keep)
    said = ", ".join(x for x in (got["maker"], *(f"{k} {found[k]}" for k in ("model", "version") if found.get(k))) if x)
    return {"facts": found, "done": f"“{c.name}” answered" + (f": {said}." if said else ".") + (f" It is another one than before: {new}." if new else "")
            + (f" A change there puts itself back after {got['timer']} minutes unless Pantheon can still get in." if got["timer"] else
               f" {got['no_timer'] or 'It has no timer Pantheon knows, so a change that cuts Pantheon off stays until it restarts.'}" if got["changes"]
               else " Pantheon can look there and does not know how to change it safely, so it won’t.")}


# ── what Apollo asks ─────────────────────────────────────────────────────────

def short(text: str, find: str = "") -> str:
    """An answer a model of any size can read: the lines with `find` and the line that
    names the columns, and never more than fits."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if find:
        got = [ln for ln in lines if find.lower() in ln.lower()]
        if not got:
            return f"Nothing in the answer says “{find}” ({len(lines)} lines)."
        lines = [ln for n, ln in enumerate(lines) if ln in got or (n < 3 and ln not in got)]
    out, used = [], 0
    for n, ln in enumerate(lines):
        used += len(ln) + 1
        if used > SHOWN_MAX:
            return "\n".join(out) + f"\n… and {len(lines) - n} more lines. Narrow it with `| include …`, or ask about one thing."
        out.append(ln)
    return "\n".join(out) or "It answered with nothing."


async def ask(owner: Optional[str], entry: Dict[str, Any], raw: Any, *, find: str = "", agent: Optional[str], session_id: Optional[str]) -> str:
    """`infra read` with `say`: up to a few lines that only look, in one session."""
    return "\n\n".join(f"`{line}`:\n" + short(said, find) for line, said in await looks(owner, entry, raw, agent=agent, session_id=session_id))


async def looks(owner: Optional[str], entry: Dict[str, Any], raw: Any, *, agent: Optional[str], session_id: Optional[str]) -> List[Tuple[str, str]]:
    """Each line that only looks, with all it said. Every one is held to that here, and written in the audit."""
    c = await asyncio.to_thread(load, owner, entry["id"], agent=agent, for_agent=True)
    problem = usable(c.entry["name"], _state(c))
    if problem:
        raise ConsoleRefused(problem)
    wanted = [raw] if isinstance(raw, str) else raw
    if not isinstance(wanted, list) or not 0 < len(wanted) <= LOOKS_MAX:
        raise ConsoleRefused(f"“say” is one line that looks, or a list of at most {LOOKS_MAX}.")
    lines = []
    for line in wanted:
        try:
            text = CW.plain(" ".join(str(line).split()))
        except CW.LineRefused as e:
            raise ConsoleRefused(str(e)) from None
        if not CW.look(c.family, text):
            raise ConsoleRefused(f"“{text}” is not a line that only looks, so nothing was typed. " + LOOKS[c.family]
                                 + " A change goes in an `infra change` as “type”, which the person sees first.")
        lines.append(text)
    outcome, out = "ok", []
    try:
        async with session(c, owner=owner, who="Apollo", agent=agent, session_id=session_id) as s:
            for text in lines:
                said = await s.look(text)
                out.append((text, said))
    except ConsoleRefused as e:
        outcome = e.sentence[:300]
        raise
    finally:
        await asyncio.to_thread(C._audit, "line_look", owner, c.entry, {"line": "; ".join(lines), "outcome": outcome}, agent)
    return out


LOOKS = {**{k: v.replace("On this console it is", "Here it is") for k, v in C.LOOKS.items()}}


def _state(c: Line) -> Dict[str, Any]:
    return {"apollo": c.apollo, "facts": c.facts}


def usable(name: str, cli: Dict[str, Any], *, change: bool = False) -> Optional[str]:
    """Why Apollo may not use this command line, or None."""
    if cli["apollo"] == "nothing":
        return f"The person keeps Apollo off the command line of “{name}”."
    if not cli["facts"]:
        return f"The command line of “{name}” was not tried yet. The person presses “Try it” for it on the Network page."
    if change and cli["apollo"] != "change":
        return f"Apollo may look on “{name}” and not change anything there. The person allows it on the Network page, or types the lines."
    if change and cli["facts"].get("os") not in D.BY_NAME:
        return f"Pantheon does not know how to change the command line of “{name}” safely. Write out the lines for the person instead."
    return None


# ── a change ─────────────────────────────────────────────────────────────────

#: How many lines that differ are said. What does not fit is counted.
SAID = 16


def digest(state: List[str]) -> str:
    return hashlib.sha256("\n".join(state).encode()).hexdigest()


def changed(before: List[str], after: List[str]) -> str:
    """What is another now, each line with the part of the configuration it stands in,
    secrets taken out."""
    from difflib import SequenceMatcher
    from src.console_trials import differs

    def placed(lines: List[str]) -> List[str]:
        out, top = [], ""
        for ln in lines:
            top = top if ln[:1].isspace() else ln.strip()
            out.append(f"{top}: {ln.strip()}" if ln[:1].isspace() else top)
        return out
    a, b, out = placed(before), placed(after), []
    for how, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if how != "equal":
            out += [f"- {ln}" for ln in a[i:j]] + [f"+ {ln}" for ln in b[k:m]]
    return "; ".join(CW.hide_secrets(ln) for ln in out[:SAID])[:SAID * 75] + (f"; and {len(out) - SAID} more" if len(out) > SAID else "") if out else differs(before, after)


async def apply(c: Line, lines: List[str], *, owner: str, agent: Optional[str] = None, session_id: Optional[str] = None,
                first: Callable[[str, bool], Awaitable[None]], undo: Optional[List[str]] = None, going_back: str = "",
                hold: bool = False) -> Dict[str, Any]:
    """Type a change, sign in again and keep it: `{ok, said, ran?, put_back?, unknown?,
    after?, held?}`. With `hold` the device's own timer is left running, for `let_stay` once the
    plan's checks passed or `let_go` where one did not. Never raises for what a device does. `first` is given a digest of how it was
    and whether that was saved, before anything is typed. `undo` is held against how it
    was: one that would remove what was there is said, and nothing is typed. `going_back` is the digest an
    undo is to end at: every line is typed whatever is said to one, and none where it is
    there already."""
    from src.config_copies import kept
    who = {"owner": owner, "who": "Apollo", "agent": agent, "session_id": session_id}
    d, timer, tag = c.dialect, c.dialect.timer if c.timed else None, f"pantheon-{secrets.token_hex(3)}"
    before: List[str] = []
    after: List[str] = []
    armed = typed = False
    since = time.monotonic()
    try:
        async with session(c, **who) as s:
            await s.same()
            await s.raise_rights()
            before = await s.state()
            no = D.takes_away(d, undo, before) if undo else None
            if no and D.already(d, lines, before):
                await first(digest(before), await s.is_saved(before) is True)
                return {"ok": True, "said": f"“{c.name}” was already so, and nothing changed there.", "ran": False, "after": digest(before), "now": before}
            if no:
                return {"ok": False, "said": f"Nothing was typed on “{c.name}”. {no}"}
            await first(digest(before), await s.is_saved(before) is True)
            if digest(before) == going_back:        # the device's own timer was there first
                return {"ok": True, "said": "", "ran": False, "after": going_back, "now": before}
            since = time.monotonic()
            no = await s.own(timer.enter if timer else d.enter, tag)
            if no:
                if timer:       # it may have started: it ends by itself, or was never taken
                    await s.leave()
                raise ConsoleRefused(f"“{c.name}” did not let Pantheon start a change. {no}")
            await kept(c, before, "before", owner)
            armed, typed = bool(timer), not (timer and timer.held)
            for line in lines:
                said = CW.complaint(await s.line(line))
                if said and not going_back:
                    no = f"“{c.name}” did not take “{line}”: {s.scrubbed(said)}"
                    break
            if not no and timer and timer.inside:
                no = await s.own(timer.inside, tag)
            if no and d.abandon:
                await s.own(d.abandon, tag)
            await s.leave()
            if not no and timer and timer.start:
                no = await s.own(timer.start, tag)
            if no:
                return await _give_up(s, c, before, no, tag, armed, typed)
            typed, after = True, await s.state()
    except ConsoleRefused as e:
        if not armed and not typed:
            return {"ok": False, "said": e.sentence}
        return await _broken_off(c, before, e.sentence, armed, who, since)
    hold = hold and bool(timer) and before != after
    lost = await _keep(c, tag, who) if timer and not hold else await _still_there(c, who)
    if lost:
        return await _broken_off(c, before, lost, armed, who, since)
    await kept(c, after, "after", owner)
    if before == after:
        return {"ok": True, "said": f"“{c.name}” was already so, and nothing changed there.", "ran": False, "after": digest(after), "now": after}
    return {"ok": True, "said": f"Now different on “{c.name}”: {changed(before, after)}.", "ran": True, "after": digest(after), "now": after,
            **({"held": Held(tag, since, before, after)} if hold else {})}


async def let_stay(c: Line, held: Held, **who: Any) -> Dict[str, Any]:
    """`B2923`. Every check passed: the device is told to keep it, by signing in once more."""
    who = {"who": "Apollo", **who}
    lost = "The checks took longer than the device waits." if held.late else await _keep(c, held.tag, who, held.before)
    return {"ok": True, "said": ""} if not lost else await _broken_off(c, held.before, lost, True, who, held.since)


async def let_go(c: Line, held: Held, undo: List[str], **who: Any) -> Dict[str, Any]:
    """`B2923`. It is not to stay, and nobody told the device to keep it: it goes back at once
    where its maker has a line for that, else by the undo with the timer still behind it, and
    else when the timer ends. `ran` where the undo is still to be typed the ordinary way."""
    who, d = {"who": "Apollo", **who}, c.dialect
    try:
        async with session(c, **who) as s:
            await s.raise_rights()
            now = await s.state()
            if now not in (held.before, held.after):        # the device's own way back would take that too
                await s.own(d.timer.keep, held.tag)
                await s.leave()
                return {"ok": False, "ran": True, "said": "Somebody changed other things there meanwhile."}
            if now != held.before and d.timer.drop:
                await s.own(d.timer.drop, held.tag)
            elif now != held.before:
                await s.own(d.enter)
                for line in undo:
                    await s.line(line)
                if d.set_lines:
                    await s.own(("commit",))
                await s.leave()
                if not d.set_lines and await s.state() == held.before:
                    await s.own(d.timer.keep, held.tag)     # as it was, so the timer has nothing left to do
                    await s.leave()
            if await s.state() == held.before:
                return {"ok": True, "said": "It is as it was, line by line."}
    except ConsoleRefused:
        pass                    # the timer is what is left
    got = await _broken_off(c, held.before, "", True, who, held.since)
    return {**got, "ok": True} if got.get("put_back") else got


async def saw(c: Line, line: str, expect: str, *, owner: str, agent: Optional[str] = None, session_id: Optional[str] = None) -> Dict[str, Any]:
    """A check: a look that says what the plan expects."""
    try:
        async with session(c, owner=owner, who="Apollo", agent=agent, session_id=session_id) as s:
            said = await s.look(line)
    except ConsoleRefused as e:
        return {"ok": False, "said": e.sentence}
    if " ".join(expect.lower().split()) not in " ".join(said.lower().split()):
        return {"ok": False, "said": f"It does not say “{expect}”: {short(said)[:600]}"}
    return {"ok": True, "said": short(said, expect)[:600]}


async def _give_up(s: LineSession, c: Line, before: List[str], no: str, tag: str, armed: bool, typed: bool) -> Dict[str, Any]:
    """A line was not taken. Where the device can go back at once, it does now."""
    timer = c.dialect.timer if armed else None
    if timer and timer.drop:
        await s.own(timer.drop, tag)
    if await s.state() == before:
        return {"ok": False, "said": f"{no} Nothing was changed."}
    if timer:
        await _wait()
        if await s.state() == before:
            return {"ok": False, "said": f"{no} The lines before it were put back by the device itself."}
    return {"ok": False, "ran": True, "said": no}


async def _still_there(c: Line, who: Dict[str, Any]) -> str:
    """Why Pantheon can't get in again after a change, or ""."""
    said = ""
    for wait in (0, 3, 8, 15):
        await asyncio.sleep(wait)
        try:
            async with session(c, **who):
                return ""
        except ConsoleRefused as e:
            said = e.sentence
    return said


async def _keep(c: Line, tag: str, who: Dict[str, Any], before: Optional[List[str]] = None) -> str:
    """Sign in again, as proof the way in still works, and tell the device to keep it.
    Why it was not kept, or "". `before`: how it was, which it is again where the timer was first."""
    said = ""
    for wait in (0, 3, 8, 15):
        await asyncio.sleep(wait)
        try:
            async with session(c, **who) as s:
                await s.raise_rights()
                no = await s.own(c.dialect.timer.keep, tag)
                await s.leave()
                if not no and before is not None and await s.state() == before:
                    no = "Its own timer had ended."
                return f"“{c.name}” did not keep it. {no}" if no else ""
        except ConsoleRefused as e:
            said = e.sentence
    return f"Pantheon could not sign in again after it. {said}"


async def _wait(since: Optional[float] = None) -> None:
    """Until the device's own timer has ended, one that began at `since` or just now."""
    began = time.monotonic() if since is None else since
    await asyncio.sleep(max(0.0, began + D.MINUTES * MINUTE + MINUTE / 4 - time.monotonic()))


async def _broken_off(c: Line, before: List[str], why: str, armed: bool, who: Dict[str, Any], since: Optional[float] = None) -> Dict[str, Any]:
    """The connection went, or the change was not kept: wait for the device's own timer
    and see what is there."""
    if armed:
        await _wait(since)
    try:
        async with session(c, **who) as s:
            await s.raise_rights()
            if await s.state() == before:
                return {"ok": False, "put_back": armed, "said": why + (" The device put itself back, and it is as it was, line by line." if armed
                                                                         else " Nothing is changed there.")}
            return {"ok": False, "ran": True, "said": why}
    except ConsoleRefused as e:
        return {"ok": False, "unknown": True, "said": f"{why} Pantheon can't get in now either: {e.sentence} Nothing was saved on it, so a restart "
                                                      "brings its old configuration back."}


async def _nothing(_state: str, _saved: bool) -> None:
    """Whose work was unsaved there was asked once, before the undo."""


async def take_back(c: Line, lines: List[str], before: str, after: str, *, save_it: bool, owner: str, agent: Optional[str] = None,
                    session_id: Optional[str] = None) -> Dict[str, Any]:
    """Type the undo the same way, and see whether the device is as it was. What the change
    replaced and its undo forgot is typed back from the copy kept before it."""
    from src import config_copies as copies
    now: Dict[str, Any] = {}

    async def first(state: str, saved: bool) -> None:
        now.update(state=state, saved=saved)
    got = await apply(c, lines, owner=owner, agent=agent, session_id=session_id, first=first, going_back=before)
    if not got["ok"]:
        return {"ok": False, "said": got["said"]}
    if after and now["state"] not in (after, before):
        said, ok = "The undo was entered. Somebody changed other things there since, so it can't be held against how it was.", True
    else:
        ok, more = got["after"] == before, ""
        was = None if ok else await asyncio.to_thread(copies.as_it_was, owner, c.id, before)
        if was:
            lines, left = D.missing(c.dialect, was, got["now"])
            again = await apply(c, lines, owner=owner, agent=agent, session_id=session_id, first=_nothing, going_back=before) if lines else {"ok": False}
            if again["ok"]:
                got, ok = again, again["after"] == before
            more = f" {left} of the lines that are missing are a person's to type: they hold a secret, or who may sign in." if left else ""
        said = "It is as it was, line by line." if ok else (
            f"The undo was entered, and the configuration of “{c.name}” is not what it was before. Now different: {got['said']} Look at it there.{more}")
    if ok and save_it:
        said += " " + (await keep_for_good(c, now["saved"], owner=owner, agent=agent, session_id=session_id))["said"]
    return {"ok": ok, "said": said}


async def keep_for_good(c: Line, clean: bool, *, owner: str, agent: Optional[str] = None, session_id: Optional[str] = None) -> Dict[str, Any]:
    """Save it on the device, once everything was checked: `{ok, said}`. What somebody
    else left unsaved there is never saved with it."""
    if not c.dialect.save:
        return {"ok": True, "said": f"It is saved on “{c.name}”."}
    if not clean:
        return {"ok": False, "said": f"It is not saved on “{c.name}”: somebody had changes there that were not saved, and they would be saved with "
                                     "it. The person looks at those and saves it there. Until then a restart takes it back."}
    try:
        async with session(c, owner=owner, who="Apollo", agent=agent, session_id=session_id) as s:
            await s.raise_rights()
            no = await s.own((c.dialect.save,))
            saved = None if no else await s.is_saved(await s.state())
    except ConsoleRefused as e:
        no, saved = e.sentence, None
    if no or saved is False:
        return {"ok": False, "said": f"It works and is not saved on “{c.name}”" + (f": {no}" if no else ", as far as its saved configuration says.")
                                     + " The person saves it there, or a restart takes it back."}
    return {"ok": True, "said": f"It is saved on “{c.name}”."}


__all__ = ["Held", "LOOKS", "Line", "LineSession", "apply", "ask", "digest", "forget", "keep_for_good", "keys", "let_go", "let_stay", "listing", "load", "may", "save", "saw",
           "session", "short", "take_back", "try_it", "usable", "way_problem"]
