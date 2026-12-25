# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one writer of every hash-chained audit row (`B2745`).

Four kinds of row in the `events` table are audit trails: `auth` (sign-ins,
accounts, roles), `admin_audit` (what admins changed), `access_audit` (groups
and shares) and `label_audit` (labeled chats). Each kind is a chain: a row
carries the hash of the row before it (`prev_hash`) and its own (`row_hash`,
SHA-256 over its own fields and `prev_hash`), so a row edited or taken out in
the middle shows where. `src/events.py` says what each kind records; this
module is the only place that finds the last row, hashes the new one and
writes it, and the only one that walks a chain. The label and access audits
had a copy each, and `auth` had none.

ONE WRITER AT A TIME, ACROSS COPIES. Two writers that read the same last row
write two rows with the same `prev_hash`, and the chain then reads as broken
though nobody touched it. Inside one copy a lock per kind stops that. Between
copies on one Postgres database a transaction-scoped advisory lock per kind
does, released by the commit. On SQLite the write lock is taken before the
last row is read, so a command-line script writing beside the app cannot fork
a chain either.

ROWS FROM BEFORE. `auth` rows written before `B2745` have no hash. They are
left as they are: the chain starts at the first row that has one, and
verifying says how many older rows it cannot vouch for.

THREE THINGS THAT CHANGE A ROW HONESTLY, each of which would otherwise look
like tampering:

  * **A rename** moves the `owner` column to the new name, and the old name is
    inside the hash. The row keeps it as `owner_was`, outside the hashed
    fields, and verifying hashes with that.
  * **An erasure.** Deleting an account erases what is filed under its name,
    sign-ins included. The row stays with its place in the chain, its action,
    outcome and time, and loses the name and the detail (`erased`). A chained
    `rows_erased` row naming it is written in the same transaction. A blanked
    row that no later row names is a break.
  * **Retention** removes the oldest rows only, up to the first one still
    kept. A label row whose own window ended behind one kept longer is blanked
    and named the same way (`rows_expired`).

WHAT A CHAIN CANNOT DO. Someone who can write the whole database can
recompute it. What pins it is a copy somewhere else: `src/audit_forward.py`
sends every row with its hashes to a system the admin chose.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

GENESIS = "0" * 64

AUTH = "auth"
ADMIN = "admin_audit"
ACCESS = "access_audit"
LABEL = "label_audit"
KINDS = (AUTH, ADMIN, ACCESS, LABEL)

# Which keys of a row's detail are hashed, besides its time, owner and chat.
# `auth` keeps the row shape it always had (the action and the outcome are
# columns, the rest is the detail itself), so its payload is put together
# from both; the other three keep the payload whole in the detail.
_FIELDS = {
    ADMIN: ("action", "actor", "subject", "outcome", "via", "detail", "retain_days", "prev_hash"),
    ACCESS: ("action", "actor", "actor_id", "subject", "subject_id",
             "group_id", "group", "detail", "retain_days", "prev_hash"),
    LABEL: ("action", "labels", "actor", "retain_days", "detail", "prev_hash"),
}
#: Keys this module puts in a row's detail beside what was recorded.
OWN_KEYS = ("prev_hash", "row_hash", "owner_was", "erased")

#: The actions this module writes itself.
ERASED_ACTION = "rows_erased"
EXPIRED_ACTION = "rows_expired"
# One naming row lists at most this many, so it stays small enough for a
# syslog message.
_NAMED_PER_ROW = 40

_locks: Dict[str, threading.RLock] = {k: threading.RLock() for k in KINDS}


def row_hash(ts_iso: str, owner: Optional[str], session_id: Optional[str],
             payload: Dict[str, Any]) -> str:
    """SHA-256 over a row's time, owner, chat and payload (`prev_hash` is in
    the payload). The format every chain has had since `B2414`; anyone holding
    a copy of the rows can compute it (`scripts/verify_audit_copy.py`)."""
    body = json.dumps({"ts": ts_iso, "owner": owner, "session_id": session_id,
                       "payload": payload}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _detail(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        d = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def recorded(d: Dict[str, Any]) -> Dict[str, Any]:
    """An `auth` row's detail without what this module added to it."""
    return {k: v for k, v in d.items() if k not in OWN_KEYS}


def payload_of(kind: str, name: Optional[str], outcome: Optional[str],
               d: Dict[str, Any]) -> Dict[str, Any]:
    """The payload a stored row was hashed with."""
    if kind == AUTH:
        return {"action": name, "outcome": outcome, "detail": recorded(d),
                "prev_hash": d.get("prev_hash")}
    return {k: d.get(k) for k in _FIELDS[kind]}


def hashed_owner(owner: Optional[str], d: Dict[str, Any]) -> Optional[str]:
    """The name in the row's hash: the column, or the one it had before a rename."""
    return d["owner_was"] if "owner_was" in d else owner


# ── writing ──────────────────────────────────────────────────────────────────

def _lock_key(kind: str) -> int:
    digest = hashlib.sha256(f"pantheon audit chain {kind}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def writing(db, kind: str):
    """Hold `kind`'s chain until the block commits. The thread lock first and
    the database's second, always in that order, so two writers wait for each
    other rather than deadlock."""
    from sqlalchemy import text
    with _locks[kind]:
        dialect = db.get_bind().dialect.name
        if dialect == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _lock_key(kind)})
        elif dialect == "sqlite":
            # Matches no row; taking the write lock is the point.
            db.execute(text("UPDATE events SET id = id WHERE id = -1"))
        yield


def _head(db, kind: str) -> Tuple[Optional[int], str]:
    """(id, hash) of the newest row with a hash, or (None, `GENESIS`)."""
    from core.database import Event
    q = db.query(Event.id, Event.detail).filter(Event.kind == kind)
    last = q.order_by(Event.id.desc()).first()
    if last is None:
        return None, GENESIS
    found = (_detail(last[1]) or {}).get("row_hash")
    if found:
        return last[0], found
    # The newest row has none: every row is from before `B2745`, or a copy of
    # the version before it wrote one during a rolling upgrade.
    last = q.filter(Event.detail.contains('"row_hash": "')).order_by(Event.id.desc()).first()
    found = (_detail(last[1]) or {}).get("row_hash") if last else None
    return (last[0], found) if found else (None, GENESIS)


def _add(db, kind: str, payload: Dict[str, Any], prev: str, *, name: Optional[str],
         ts, owner: Optional[str], session_id: Optional[str], outcome: str,
         run_id: Optional[str]) -> Tuple[Any, str]:
    from core.database import Event
    # Through JSON once, so what is hashed is what a reader gets back.
    clean = json.loads(json.dumps({**payload, "prev_hash": prev}, default=str))
    if kind == AUTH:
        clean = {"action": name, "outcome": outcome, "detail": clean.get("detail") or {},
                 "prev_hash": prev}
        stored = {**clean["detail"], "prev_hash": prev}
    else:
        clean = {k: clean.get(k) for k in _FIELDS[kind]}
        stored = dict(clean)
    digest = row_hash(ts.isoformat(), owner, session_id, clean)
    stored["row_hash"] = digest
    row = Event(kind=kind, ts=ts, name=name, session_id=session_id, run_id=run_id, owner=owner,
                outcome=outcome, detail=json.dumps(stored, sort_keys=True))
    db.add(row)
    db.flush()
    return row, digest


def append(kind: str, payload: Dict[str, Any], *, name: Optional[str],
           owner: Optional[str] = None, session_id: Optional[str] = None,
           outcome: str = "ok", run_id: Optional[str] = None) -> str:
    """Write one row at the end of `kind`'s chain and return its hash. Raises
    what the database raises; each caller in `src/events.py` says it."""
    from core.database import SessionLocal, utcnow_naive
    db = SessionLocal()
    try:
        with writing(db, kind):
            _, prev = _head(db, kind)
            # The label and access audits have always kept whole seconds.
            ts = utcnow_naive()
            if kind in (ACCESS, LABEL):
                ts = ts.replace(microsecond=0)
            _, digest = _add(db, kind, payload, prev, name=name, ts=ts, owner=owner,
                             session_id=session_id, outcome=outcome, run_id=run_id)
            db.commit()
        return digest
    finally:
        db.close()


# ── changes that keep the chain ──────────────────────────────────────────────

def _blank(db, kind: str, rows: List[Any], *, action: str, why: str) -> int:
    """Take the person and the detail out of `rows` (hashed, oldest first),
    keep their hashes, and append the rows that name them. Inside `writing`."""
    from core.database import utcnow_naive
    named: List[str] = []
    for ev in rows:
        d = _detail(ev.detail) or {}
        named.append(f"{ev.id}:{str(d.get('row_hash'))[:16]}")
        ev.owner = None
        ev.session_id = None
        ev.run_id = None
        ev.detail = json.dumps({"erased": why, "prev_hash": d.get("prev_hash"),
                                "row_hash": d.get("row_hash")}, sort_keys=True)
    db.flush()
    _, prev = _head(db, kind)
    ts = utcnow_naive().replace(microsecond=0)
    for start in range(0, len(named), _NAMED_PER_ROW):
        chunk = named[start:start + _NAMED_PER_ROW]
        detail = {"rows": chunk, "why": why}
        payload = {"action": action, "actor": "system", "outcome": "ok", "detail": detail,
                   "labels": [], "retain_days": 2190}
        _, prev = _add(db, kind, payload, prev, name=action, ts=ts, owner=None, session_id=None,
                       outcome="ok", run_id=None)
    return len(named)


def erase_person(kinds: Iterable[str], names: Iterable[str]) -> int:
    """Take a person out of the rows filed under `names`. A row with no hash
    (from before `B2745`) is deleted, as every row was; one in the chain is
    blanked and named. Returns how many rows."""
    from sqlalchemy import func
    from core.database import Event, SessionLocal
    names = [n for n in names if n]
    done = 0
    if not names:
        return 0
    for kind in kinds:
        db = SessionLocal()
        try:
            with writing(db, kind):
                rows = (db.query(Event).filter(Event.kind == kind, func.lower(Event.owner).in_(names))
                        .order_by(Event.id.asc()).all())
                chained = []
                for ev in rows:
                    if (_detail(ev.detail) or {}).get("row_hash"):
                        chained.append(ev)
                    else:
                        db.delete(ev)
                if chained:
                    _blank(db, kind, chained, action=ERASED_ACTION, why="the account was erased")
                db.commit()
                done += len(rows)
        finally:
            db.close()
    return done


def keep_name_through_rename(db, old: str) -> None:
    """Before the owner columns move from `old`: each chained row filed under
    it keeps the name its hash was made with. In the caller's transaction."""
    from sqlalchemy import func
    from core.database import Event
    for ev in (db.query(Event).filter(Event.kind.in_((AUTH, LABEL)), func.lower(Event.owner) == old)
               .yield_per(1000)):
        d = _detail(ev.detail)
        if not d or not d.get("row_hash") or "owner_was" in d:
            continue
        ev.detail = json.dumps({**d, "owner_was": ev.owner}, sort_keys=True, default=str)


def prunable(db, kind: str, cutoff) -> Any:
    """A clause for `kind`'s rows that may go: older than `cutoff`, before the
    first row that is kept (so only the oldest end of a chain is ever cut),
    and already at every audit destination that is on (`B2747`)."""
    from sqlalchemy import and_, func
    from core.database import Event
    clause = and_(Event.kind == kind, Event.ts < cutoff)
    first_kept = db.query(func.min(Event.id)).filter(Event.kind == kind, Event.ts >= cutoff).scalar()
    if first_kept is not None:
        clause = and_(clause, Event.id < first_kept)
    from src.audit_forward import sent_floor
    floor = sent_floor(kind)
    if floor is not None:
        clause = and_(clause, Event.id <= floor)
    return clause


def expire_label_rows(db, doomed: List[int]) -> int:
    """Label rows whose own window ended: the ones at the oldest end of the
    chain go; one behind a row kept longer is blanked and named. Inside
    `writing`. `doomed` is oldest first."""
    from sqlalchemy import func
    from core.database import Event
    if not doomed:
        return 0
    first_kept = (db.query(func.min(Event.id))
                  .filter(Event.kind == LABEL, Event.id.notin_(doomed)).scalar())
    gone = [i for i in doomed if first_kept is None or i < first_kept]
    behind = [i for i in doomed if first_kept is not None and i > first_kept]
    if gone:
        db.query(Event).filter(Event.id.in_(gone)).delete(synchronize_session=False)
    rows = []
    for ev in db.query(Event).filter(Event.id.in_(behind)).order_by(Event.id.asc()).all():
        if "erased" not in (_detail(ev.detail) or {}):
            rows.append(ev)
    if rows:
        _blank(db, LABEL, rows, action=EXPIRED_ACTION, why="its label's retention ended")
    return len(gone) + len(rows)


# ── reading and verifying ────────────────────────────────────────────────────

def verify(kind: str) -> Dict[str, Any]:
    """Walk `kind`'s chain, oldest first.

    `{ok, checked, broken_at, why, unchained, unhashed_after, erased}`:
    `unchained` is how many rows from before the chain it cannot vouch for;
    `unhashed_after` how many rows without a hash stand after its first one
    (an older copy of Pantheon writes these during a rolling upgrade; nothing
    else of Pantheon's does); `erased` how many were blanked with a row that
    says so. The oldest row left after a prune starts the chain."""
    from core.database import Event, SessionLocal
    out: Dict[str, Any] = {"ok": False, "checked": 0, "broken_at": None, "why": None,
                           "unchained": 0, "unhashed_after": 0, "erased": 0}
    blanked: Dict[int, str] = {}

    def broken(at: int, why: str) -> Dict[str, Any]:
        out.update(broken_at=at, why=why)
        return out

    db = SessionLocal()
    try:
        prev = None
        q = (db.query(Event.id, Event.ts, Event.name, Event.owner, Event.session_id,
                      Event.outcome, Event.detail)
             .filter(Event.kind == kind).order_by(Event.id.asc()).yield_per(1000))
        for rid, ts, name, owner, session_id, outcome, raw in q:
            d = _detail(raw)
            if d is None:
                return broken(rid, "the row's detail is not readable")
            own = d.get("row_hash")
            if not own and kind == AUTH:
                out["unhashed_after" if prev is not None else "unchained"] += 1
                continue
            if "erased" in d:
                blanked[rid] = str(own)
            elif row_hash(ts.isoformat() if ts else "", hashed_owner(owner, d), session_id,
                          payload_of(kind, name, outcome, d)) != own:
                return broken(rid, "the row was changed after it was written")
            if prev is not None and d.get("prev_hash") != prev:
                return broken(rid, "a row before this one was changed or removed")
            if name in (ERASED_ACTION, EXPIRED_ACTION) and "erased" not in d:
                for item in ((recorded(d) if kind == AUTH else d.get("detail") or {}).get("rows") or []):
                    at, _, short = str(item).partition(":")
                    if at.isdigit() and blanked.get(int(at), "")[:16] == short and short:
                        blanked.pop(int(at))
                        out["erased"] += 1
            prev = own
            out["checked"] += 1
        if blanked:
            return broken(min(blanked), "the row was blanked and no later row says it was erased")
        out["ok"] = True
        return out
    finally:
        db.close()


def brief(kind: str) -> Dict[str, Any]:
    """`verify`, as the label and access reviews have always answered it."""
    found = verify(kind)
    return {k: found[k] for k in ("ok", "checked", "broken_at", "why")}


def verify_all() -> Dict[str, Dict[str, Any]]:
    """Every chain, by kind."""
    return {kind: verify(kind) for kind in KINDS}
