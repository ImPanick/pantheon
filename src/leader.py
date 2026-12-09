# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2452`. One copy of Pantheon runs the work only one copy may run.

Pantheon can run as more than one copy on one Postgres database (a Swarm
service or a Kubernetes StatefulSet with more than one replica). Most of what
a copy does is answer the person it is serving, and any copy can do that. A
few things assume they are the only one running: the scheduled-task runner,
the email pollers, the nightly sweeps. Two of those would send a scheduled
mail twice. So exactly one copy, the leader, runs them.

The leader is whoever holds the row `"duties"` in `leader_leases`. It renews
the row every `RENEW_EVERY` seconds for `HOLD_FOR` seconds ahead; a copy whose
renewal finds the row taken by someone else has been out of touch longer than
the lease, and stops itself, so the orchestrator starts it again as a
follower, rather than run the work beside the new leader. A copy that stops
cleanly gives the lease up, so the next one takes it at once.

**On SQLite there is no lease.** SQLite is one file on one machine, so it is
one copy by definition: every duty runs as it always has, at startup, in the
order `app.py` gives it. Only a server database (`DATABASE_URL` that is not
SQLite) asks the lease.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from datetime import timedelta
from typing import Awaitable, Callable, Optional

from src.jitter import sleep_jittered

logger = logging.getLogger(__name__)

LEASE = "duties"
HOLD_FOR = timedelta(seconds=30)
RENEW_EVERY = 10.0

#: This copy, as the lease names it. `PANTHEON_REPLICA_ID` overrides it so an
#: operator can read the holder as the pod or task name.
REPLICA_ID = (os.getenv("PANTHEON_REPLICA_ID", "").strip()
              or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}")


def _own_address() -> str:
    """`B2456`. Where the other copies reach this one. `PANTHEON_REPLICA_ADDRESS`
    when set (the chart sets it from the pod's IP); otherwise this host's
    address on its network and `PANTHEON_REPLICA_PORT`, 7000 as in the image."""
    given = os.getenv("PANTHEON_REPLICA_ADDRESS", "").strip().rstrip("/")
    if given:
        return given if "://" in given else f"http://{given}"
    port = os.getenv("PANTHEON_REPLICA_PORT", "").strip() or "7000"
    try:
        host = socket.gethostbyname(socket.gethostname())
    except OSError:
        host = socket.gethostname()
    return f"http://{host}:{port}"


REPLICA_ADDRESS = _own_address()

_state = {"leader": False}
_became_leader: Optional[asyncio.Event] = None
_renewer: Optional[asyncio.Task] = None


def alone() -> bool:
    """True where there is one copy by definition: a SQLite database."""
    from core.database import engine
    return engine.dialect.name == "sqlite"


def is_leader() -> bool:
    return alone() or _state["leader"]


def _try_hold(me: str = REPLICA_ID) -> bool:
    """Take or renew the lease if it is free, run out or already ours.
    True when this copy holds it after the call."""
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError
    from core.database import LeaderLease, SessionLocal, utcnow_naive

    now = utcnow_naive()
    with SessionLocal() as db:
        took = db.execute(
            update(LeaderLease)
            .where(LeaderLease.name == LEASE)
            .where((LeaderLease.holder == me) | (LeaderLease.expires_at < now))
            .values(holder=me, expires_at=now + HOLD_FOR, address=REPLICA_ADDRESS)
            .execution_options(synchronize_session=False)
        ).rowcount
        if took:
            db.commit()
            return True
        if db.get(LeaderLease, LEASE) is not None:
            db.rollback()
            return False
        db.add(LeaderLease(name=LEASE, holder=me, expires_at=now + HOLD_FOR, since=now,
                           address=REPLICA_ADDRESS))
        try:
            db.commit()
        except IntegrityError:          # another copy made the row first
            db.rollback()
            return False
        return True


def _mark_taken(me: str = REPLICA_ID) -> None:
    """Stamp `since` when this copy takes over from another holder."""
    from core.database import LeaderLease, SessionLocal, utcnow_naive
    with SessionLocal() as db:
        row = db.get(LeaderLease, LEASE)
        if row is not None and row.holder == me:
            row.since = utcnow_naive()
            db.commit()


def _give_up(me: str = REPLICA_ID) -> None:
    from sqlalchemy import delete
    from core.database import LeaderLease, SessionLocal
    with SessionLocal() as db:
        db.execute(delete(LeaderLease).where(LeaderLease.name == LEASE)
                   .where(LeaderLease.holder == me))
        db.commit()


def holder() -> Optional[dict]:
    """Who holds the lease now, for `/api/ready` and the admin; None on SQLite."""
    if alone():
        return None
    from core.database import LeaderLease, SessionLocal
    with SessionLocal() as db:
        row = db.get(LeaderLease, LEASE)
        if row is None:
            return {"holder": None, "this_copy": REPLICA_ID, "leader": False}
        return {"holder": row.holder, "since": row.since.isoformat() if row.since else None,
                "expires_at": row.expires_at.isoformat(), "this_copy": REPLICA_ID,
                "leader": row.holder == REPLICA_ID}


def leader_address() -> Optional[str]:
    """`B2456`. Where to reach the copy that holds the lease now; None when
    nobody holds it, it has run out, or this is SQLite."""
    if alone():
        return None
    from core.database import LeaderLease, SessionLocal, utcnow_naive
    with SessionLocal() as db:
        row = db.get(LeaderLease, LEASE)
        if row is None or row.expires_at < utcnow_naive() or not row.address:
            return None
        return row.address


def _stop_this_copy() -> None:   # pragma: no cover - ends the process
    logger.critical(
        "Lost the duties lease to another copy of Pantheon; stopping this one so it "
        "restarts as a follower instead of running scheduled work beside the leader.")
    os._exit(70)


async def _hold_loop() -> None:
    """Ask for the lease until this copy has it, then keep it."""
    assert _became_leader is not None
    while True:
        try:
            held = await asyncio.to_thread(_try_hold)
        except Exception as exc:  # noqa: BLE001 — the database is away; ask again
            logger.warning("Could not reach the database to %s the duties lease: %s",
                           "renew" if _state["leader"] else "ask for", exc)
            held = None
        if held:
            if not _state["leader"]:
                _state["leader"] = True
                await asyncio.to_thread(_mark_taken)
                logger.info("This copy (%s) holds the duties lease and runs the scheduled work.",
                            REPLICA_ID)
                _became_leader.set()
        elif held is False and _state["leader"]:
            _stop_this_copy()
        await sleep_jittered(RENEW_EVERY)   # up to a tenth later, so copies do not ask in step


def start() -> None:
    """Start asking for the lease. A no-op on SQLite and when already started."""
    global _became_leader, _renewer
    if alone() or _renewer is not None:
        return
    _became_leader = asyncio.Event()
    _renewer = asyncio.create_task(_hold_loop(), name="pantheon-leader-lease")


async def run_as_leader(duty: Callable[[], Awaitable[None]]) -> None:
    """Run `duty` here, now, on SQLite; elsewhere once this copy holds the lease."""
    if alone():
        await duty()
        return
    start()
    assert _became_leader is not None
    await _became_leader.wait()
    await duty()


async def stop() -> None:
    """Stop renewing and give the lease up, so the next copy takes it at once."""
    global _renewer
    task, _renewer = _renewer, None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except BaseException:  # noqa: BLE001 — cancelled, as asked
        pass
    if _state["leader"]:
        _state["leader"] = False
        try:
            await asyncio.to_thread(_give_up)
        except Exception as exc:  # noqa: BLE001 — it runs out in HOLD_FOR anyway
            logger.warning("Could not give the duties lease up: %s", exc)
