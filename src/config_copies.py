# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kept copies of a switch's, router's or firewall's configuration (`B2916`).

A copy is taken before and after each change Apollo makes there, once a night, and when
the person or Apollo asks what is different. A copy that says what the last one said is
that one, seen again. What is for: *what changed on it since Tuesday, and what did it
look like before*, and a configuration to put on the one that replaces it.

**It holds what a configuration holds**: password hashes, SNMP communities, keys. So it is
sealed at rest with the install's own key (`EncryptedText`, AES-256-GCM), a model
is only ever given the lines that differ, with secrets taken out (`command_lines.changed`),
and the whole of one goes to an admin at a screen and nowhere else.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from src import command_lines as L
from src import consoles as C
from src import infra as I
from src.consoles import ConsoleRefused
from src.utc_clock import utcnow_naive

logger = logging.getLogger(__name__)

#: How many are kept of one thing. The oldest goes; one a night that is no different takes none.
KEPT = 60
NIGHT = timedelta(hours=20)
LOOP_SECONDS = 1800
WHY = {"before": "before a change of Apollo’s", "after": "after a change of Apollo’s", "night": "the nightly one", "asked": "asked for"}


def _rows(db, account: str, entry_id: str) -> List[Any]:
    from core.database import InfraConfigCopy as Row
    return db.query(Row).filter(Row.account == account, Row.entry_id == entry_id).order_by(Row.taken_at.desc(), Row.id).all()


def keep(owner: Optional[str], entry_id: str, state: List[str], why: str) -> bool:
    """Whether this one is new: another than the last. Blocking."""
    from core.database import InfraConfigCopy as Row
    if not state:
        return False
    digest, now, account = L.digest(state), utcnow_naive(), I.account(owner)
    with C._db() as db:
        rows = _rows(db, account, entry_id)
        if rows and rows[0].digest == digest:
            rows[0].seen_at = now
            db.commit()
            return False
        db.add(Row(id=uuid.uuid4().hex, account=account, entry_id=entry_id, taken_at=now, seen_at=now, why=why, digest=digest,
                   lines=len(state), sealed="\n".join(state)))
        for old in rows[KEPT - 1:]:
            db.delete(old)
        db.commit()
    return True


async def kept(c: L.Line, state: List[str], why: str, owner: Optional[str]) -> None:
    """`keep` on the way through a change: a copy that can't be kept stops nothing."""
    try:
        await asyncio.to_thread(keep, owner, c.id, state, why)
    except Exception:  # noqa: BLE001 — said in the log; the change is the thing being done
        logger.warning("a copy of a configuration was not kept", exc_info=True)


def listing(owner: Optional[str], entry_id: str) -> List[Dict[str, Any]]:
    """What there is, newest first, and nothing of what is in it. Blocking."""
    with C._db() as db:
        return [{"id": r.id, "at": r.taken_at.isoformat() + "Z", "seen": r.seen_at.isoformat() + "Z", "why": WHY.get(r.why, r.why), "lines": r.lines}
                for r in _rows(db, I.account(owner), entry_id)]


def text(owner: Optional[str], entry_id: str, copy_id: str) -> Tuple[str, datetime]:
    """One, whole, for an admin at a screen (`routes/infra_routes.py`). Blocking."""
    row = _opened(owner, entry_id, copy_id=copy_id)
    if row is None:
        raise ConsoleRefused("That copy is not here any more.", 404)
    return "\n".join(row[0]) + "\n", row[1]


def _opened(owner: Optional[str], entry_id: str, *, copy_id: str = "", before: Optional[datetime] = None) -> Optional[Tuple[List[str], datetime]]:
    """A copy's lines and when it was taken: the one asked for, or how it was at `before`."""
    with C._db() as db:
        rows = _rows(db, I.account(owner), entry_id)
        if copy_id:
            rows = [r for r in rows if r.id == copy_id]
        elif before is not None:        # where none is that old, the oldest there is
            rows = [r for r in rows if r.taken_at <= before] or rows[-1:]
        if not rows:
            return None
        plain, at = rows[0].sealed, rows[0].taken_at
    if not plain:
        raise ConsoleRefused("That copy can't be opened: the key it was sealed with is not here.", 409)
    return plain.split("\n"), at


def as_it_was(owner: Optional[str], entry_id: str, digest: str) -> Optional[List[str]]:
    """The copy that is the state with this digest, or None. Blocking."""
    with C._db() as db:
        for row in _rows(db, I.account(owner), entry_id):
            if row.sealed and L.digest(row.sealed.split("\n")) == digest:
                return row.sealed.split("\n")
    return None


def forget(db, account: str, entry_id: str) -> None:
    from core.database import InfraConfigCopy as Row
    db.query(Row).filter(Row.account == account, Row.entry_id == entry_id).delete()


async def take(c: L.Line, why: str, *, owner: Optional[str], who: str, agent: Optional[str] = None, session_id: Optional[str] = None) -> List[str]:
    """Sign in, read the whole configuration, keep it if it is another. Nothing is typed
    but what looks."""
    outcome = "ok"
    try:
        async with L.session(c, owner=owner, who=who, agent=agent, session_id=session_id) as s:
            with contextlib.suppress(ConsoleRefused):       # some show it to a login that may only look
                await s.raise_rights()
            state = await s.state()
            if len(state) < 4:      # a complaint, and not a configuration
                raise ConsoleRefused(f"The login for “{c.name}” may not read its whole configuration, so no copy can be kept.")
    except ConsoleRefused as e:
        outcome = e.sentence[:300]
        raise
    finally:
        await asyncio.to_thread(C._audit, "line_copied", owner, c.entry, {"why": why, "outcome": outcome}, agent)
    await kept(c, state, why, owner)
    return state


def since_when(raw: str, now: datetime) -> datetime:
    """`7d`, `12h`, a day like 2026-12-20, or the last copy."""
    said = str(raw).strip().lower()
    if said in ("", "last", "now", "true", "the last"):
        return now
    units = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
    if said[:-1].isdigit() and said[-1] in units and len(said) < 6:
        return now - timedelta(**{units[said[-1]]: int(said[:-1])})
    try:
        return datetime.fromisoformat(said.rstrip("z"))
    except ValueError:
        raise ConsoleRefused("“changed_since” is a time back like 7d or 12h, a day like 2026-12-20, or “last” for the last copy.") from None


async def what_changed(owner: Optional[str], entry: Dict[str, Any], since: str, *, agent: Optional[str], session_id: Optional[str]) -> str:
    """`infra read` with `changed_since`: how it is now, against a copy."""
    c = await asyncio.to_thread(L.load, owner, entry["id"], agent=agent, for_agent=True)
    problem = L.usable(c.entry["name"], L._state(c))
    if problem:
        raise ConsoleRefused(problem)
    then = since_when(since, utcnow_naive())
    old = await asyncio.to_thread(_opened, owner, c.id, before=then)
    state = await take(c, "asked", owner=owner, who="Apollo", agent=agent, session_id=session_id)
    if old is None:
        return f"There was no copy of the configuration of “{c.name}” yet. This is the first, taken now ({len(state)} lines): ask again later."
    was, at = old
    day = at.strftime("%Y-%m-%d %H:%M UTC")
    note = "" if at <= then else " No copy is older than that one."
    if was == state:
        return f"The configuration of “{c.name}” is what it was on {day}, line by line.{note}"
    return f"Different on “{c.name}” since {day} (- was there, + is there now): {L.changed(was, state)}.{note}"


# ── once a night ─────────────────────────────────────────────────────────────

def _due(now: datetime) -> List[Tuple[str, str]]:
    from core.database import InfraCommandLine
    out = []
    with C._db() as db:
        for row in db.query(InfraCommandLine).filter(InfraCommandLine.tested_at.isnot(None)).all():
            last = _rows(db, row.account, row.entry_id)[:1]
            if L.nightly(row) and not (last and last[0].seen_at > now - NIGHT):
                out.append((L.set_up_by(row), row.entry_id))
    return out


async def night(now: Optional[datetime] = None) -> int:
    """The nightly copies that are due. One that fails is tried at the next turn, and its
    last copy says how old it is."""
    n = 0
    for owner, entry_id in await asyncio.to_thread(_due, now or utcnow_naive()):
        try:
            await take(await asyncio.to_thread(L.load, owner, entry_id), "night", owner=owner, who="Pantheon's nightly copy")
            n += 1
        except ConsoleRefused as e:
            logger.info("a nightly copy was not taken: %s", e.sentence)
    return n


async def night_loop() -> None:
    from src.jitter import sleep_jittered
    while True:
        await sleep_jittered(LOOP_SECONDS)
        try:
            await night()
        except Exception:  # noqa: BLE001 — tried again at the next turn
            logger.warning("the nightly copies could not be taken", exc_info=True)
