# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2428`. Label-private memory.

A labeled chat writes nothing to shared memory (`B2411`). When every label
it carries has label-private memory on (an admin control, off by default on
every label), it keeps what it learned here instead: lines only chats that
hold the same labels can recall (plan decision 12).

    no write down    a line carries the full label set of the chat that
                     wrote it, never fewer labels.
    no read up       a chat recalls a line only when it holds every label the
                     line carries: a Health + Legal chat recalls Health lines
                     and Health + Legal lines, a Health chat never recalls a
                     Health + Legal line, and an unlabeled chat recalls none.
    sealed           each line is sealed with its owner's key for its label
                     set, a data key wrapped by each of the set's label keys
                     (`src/label_crypto.py`), named ``mem|<owner>|<set>`` in
                     ``chat_data_keys``. A strict label whose key is missing
                     keeps its lines closed.
    where            in the set's compartment when the set is air-gapped
                     (`core/label_stores.py`), else in the main database's
                     ``label_memories``.

A line keeps the id of the chat that wrote it, and outlives that chat, as a
shared memory does. When a label is raised on that chat, the lines it wrote
follow it up to the new set (`follow_raise`): they stop being recallable by
chats that hold only the old labels.
"""
from __future__ import annotations

import logging
import re
import uuid
from itertools import combinations
from typing import Iterable, List, Optional, Tuple

from sqlalchemy import text

logger = logging.getLogger(__name__)

#: How a label-private memory's key is named in ``chat_data_keys``. A chat's
#: own key is named by its session id, which never starts with this.
KEY_PREFIX = "mem|"

#: The most lines a chat recalls in one turn.
RECALL_LIMIT = 8

#: The most lines kept for one owner and label set; the oldest go first.
KEEP_LIMIT = 500

_WORD = re.compile(r"[a-z0-9]{3,}")


def key_id(owner: Optional[str], label_set: str) -> str:
    return f"{KEY_PREFIX}{owner or ''}|{label_set}"


def is_memory_key(session_id: Optional[str]) -> bool:
    return bool(session_id) and str(session_id).startswith(KEY_PREFIX)


def enabled_for(db, label_set: Optional[str]) -> bool:
    """Whether a chat with *label_set* keeps and recalls label-private
    memory: on only when every one of its labels has it on, and only for
    labels the catalog still has."""
    if not label_set:
        return False
    from src.label_policy import parse_set, policy_for_set
    pol = policy_for_set(db, label_set)
    return bool(pol.label_memory) and len(pol.labels) == len(parse_set(label_set))


# ── keys and stores ─────────────────────────────────────────────────────────

def _main(db):
    """The main database's connection, also for a routed session."""
    from core.label_stores import main_connection
    return main_connection(db.connection(), db)


def _key(db, owner: Optional[str], label_set: str, *, create: bool) -> Optional[bytes]:
    """The data key of *owner*'s lines for *label_set*; made when *create* and
    there is none yet. None when there is none and *create* is false. Raises
    `LabelKeyMissing` when it exists and does not open."""
    from src.label_crypto import _unwrap_chat_key, create_chat_key
    from src.label_policy import parse_set, rows_for
    kid = key_id(owner, label_set)
    conn = _main(db)
    exists = conn.execute(text("SELECT 1 FROM chat_data_keys WHERE session_id = :k"),
                          {"k": kid}).first()
    if exists:
        return _unwrap_chat_key(conn, kid, owner, label_set)
    if not create:
        return None
    rows = rows_for(db, parse_set(label_set))
    return create_chat_key(db, kid, owner, rows)


def _aad(owner: Optional[str], label_set: str, mem_id: str) -> str:
    from src.label_crypto import message_aad
    return message_aad(key_id(owner, label_set), mem_id, label_set, "memory")


def _store_of(db, label_set: str, *, create: bool):
    """``(compartment or None, engine or None)``: where *label_set*'s lines
    live. A compartment that was never made has no lines (``(set, None)``
    when *create* is false)."""
    from core import label_stores as ls
    target = ls.target_for(db, label_set)
    if target is None:
        return None, None
    try:
        return target, ls.engine_for(target, db.get_bind(), create=create,
                                     main_db=db if create else None)
    except ls.CompartmentError:
        if create:
            raise
        return target, None


def _rows(conn, owner: Optional[str], label_set: str, *, session_id: Optional[str] = None):
    q = ("SELECT id, session_id, key_id, content, created_at FROM label_memories "
         "WHERE label_set = :l AND " + ("owner IS NULL" if owner is None else "owner = :o"))
    args = {"l": label_set, "o": owner}
    if session_id is not None:
        q += " AND session_id = :sid"
        args["sid"] = session_id
    return conn.execute(text(q + " ORDER BY created_at"), args).all()


def _open_all(db, owner: Optional[str], label_set: str, *,
              session_id: Optional[str] = None) -> List[Tuple[str, Optional[str], str, object]]:
    """*owner*'s lines for exactly *label_set*, opened: ``(id, session_id,
    text, created_at)``. Lines whose key does not open are left out."""
    from src.label_crypto import LabelKeyMissing, open_sealed
    try:
        key = _key(db, owner, label_set, create=False)
    except LabelKeyMissing as e:
        logger.info("label-private memory for %s stays closed: %s", label_set, e)
        return []
    if key is None:
        return []
    target, eng = _store_of(db, label_set, create=False)
    if target is not None and eng is None:
        return []
    out = []
    if eng is None:
        rows = _rows(_main(db), owner, label_set, session_id=session_id)
    else:
        with eng.connect() as c:
            rows = _rows(c, owner, label_set, session_id=session_id)
    for mid, sid, _kid, content, created in rows:
        try:
            line = open_sealed(content, key, _aad(owner, label_set, mid))
        except Exception:  # noqa: BLE001 — a line that does not open is not recalled
            continue
        if line:
            out.append((mid, sid, line, created))
    return out


def _insert(db, eng, rows: Iterable[dict]) -> None:
    rows = list(rows)
    if not rows:
        return
    sql = text("INSERT INTO label_memories (id, owner, label_set, session_id, key_id, content, "
               "created_at) VALUES (:id, :owner, :label_set, :session_id, :key_id, :content, "
               ":created_at)")
    if eng is None:
        _main(db).execute(sql, rows)
    else:
        with eng.begin() as c:
            c.execute(sql, rows)


def _delete(db, eng, ids: List[str]) -> None:
    if not ids:
        return
    sql = text("DELETE FROM label_memories WHERE id = :id")
    if eng is None:
        _main(db).execute(sql, [{"id": i} for i in ids])
    else:
        with eng.begin() as c:
            c.execute(sql, [{"id": i} for i in ids])


def _norm(line: str) -> str:
    return " ".join(line.lower().split())


def _seal_rows(db, owner, label_set, session_id, lines, key) -> List[dict]:
    from core.database import utcnow_naive
    from src.label_crypto import seal
    out = []
    for line, created in lines:
        mid = uuid.uuid4().hex
        out.append({"id": mid, "owner": owner, "label_set": label_set, "session_id": session_id,
                    "key_id": key_id(owner, label_set),
                    "content": seal(line, key, _aad(owner, label_set, mid)),
                    "created_at": created or utcnow_naive()})
    return out


# ── write, recall, follow ───────────────────────────────────────────────────

def remember(db, owner: Optional[str], session_id: str, label_set: Optional[str],
             lines: Iterable[str]) -> int:
    """Keep *lines* a chat with *label_set* learned, under that full set (no
    write down). Nothing when the set does not have label-private memory on.
    A line already kept, in any case or spacing, is not kept twice. Returns
    how many were kept. Commits."""
    if not label_set or not enabled_for(db, label_set):
        return 0
    lines = [ln.strip() for ln in lines if ln and ln.strip()]
    if not lines:
        return 0
    key = _key(db, owner, label_set, create=True)
    have = _open_all(db, owner, label_set)
    seen = {_norm(t) for _i, _s, t, _c in have}
    fresh = []
    for ln in lines:
        n = _norm(ln)
        if n not in seen:
            seen.add(n)
            fresh.append((ln, None))
    if not fresh:
        db.commit()
        return 0
    _target, eng = _store_of(db, label_set, create=True)
    _insert(db, eng, _seal_rows(db, owner, label_set, session_id, fresh, key))
    over = len(have) + len(fresh) - KEEP_LIMIT
    if over > 0:
        _delete(db, eng, [i for i, _s, _t, _c in have[:over]])
    db.commit()
    return len(fresh)


def cleared_sets(label_set: Optional[str]) -> List[str]:
    """Every label set a chat with *label_set* may recall from: each
    non-empty subset of its labels (no read up), the full set first."""
    from src.label_policy import SET_SEP, parse_set
    labels = parse_set(label_set)
    out: List[str] = []
    for n in range(len(labels), 0, -1):
        for combo in combinations(labels, n):
            out.append(SET_SEP.join(combo))
    return out


def recall(db, owner: Optional[str], label_set: Optional[str], query: str = "", *,
           limit: int = RECALL_LIMIT) -> List[str]:
    """What a chat with *label_set* may recall for *query*: *owner*'s lines
    under any set the chat holds every label of, best match first, newest
    first among equals. Nothing for an unlabeled chat, or one whose set does
    not have label-private memory on."""
    if not label_set or not enabled_for(db, label_set):
        return []
    words = set(_WORD.findall((query or "").lower()))
    found = []
    for s in cleared_sets(label_set):
        for _mid, _sid, line, created in _open_all(db, owner, s):
            score = len(words & set(_WORD.findall(line.lower()))) if words else 0
            found.append((score, str(created or ""), line))
    found.sort(key=lambda r: (r[0], r[1]), reverse=True)
    if words and any(r[0] for r in found):
        found = [r for r in found if r[0]]
    out, seen = [], set()
    for _score, _created, line in found:
        n = _norm(line)
        if n in seen:
            continue
        seen.add(n)
        out.append(line)
        if len(out) >= limit:
            break
    return out


def follow_raise(db, owner: Optional[str], session_id: str,
                 before_set: Optional[str], after_set: Optional[str]) -> int:
    """A label was raised on chat *session_id*: the lines it wrote under
    *before_set* now belong to *after_set*, so chats that hold only the old
    labels stop recalling them. Sealed again under the new set's key and
    moved to its store; dropped when the new set keeps no label-private
    memory. Called inside the label change, before its commit. Returns how
    many lines moved."""
    if not before_set or not after_set or before_set == after_set:
        return 0
    lines = _open_all(db, owner, before_set, session_id=session_id)
    if not lines:
        return 0
    _src, src_eng = _store_of(db, before_set, create=False)
    moved = 0
    if enabled_for(db, after_set):
        key = _key(db, owner, after_set, create=True)
        _dst, dst_eng = _store_of(db, after_set, create=True)
        _insert(db, dst_eng, _seal_rows(db, owner, after_set, session_id,
                                        [(t, c) for _i, _s, t, c in lines], key))
        moved = len(lines)
    _delete(db, src_eng, [i for i, _s, _t, _c in lines])
    return moved


def relocate_set(db, label_set: str) -> int:
    """An admin air-gapped *label_set*'s labels, or took the air gap off:
    every owner's lines for that set move to where its policy now says,
    sealed as they are. Commits. Returns how many lines moved."""
    from core import label_stores as ls
    target = ls.target_for(db, label_set)
    main = _main(db)
    moved = 0
    # Where the lines are now: the main database, or the set's compartment.
    if target is None:
        try:
            eng = ls.engine_for(label_set, db.get_bind(), create=False)
        except ls.CompartmentError:
            return 0
        with eng.connect() as c:
            rows = [dict(r._mapping) for r in c.execute(text(
                "SELECT id, owner, label_set, session_id, key_id, content, created_at "
                "FROM label_memories WHERE label_set = :l"), {"l": label_set}).all()]
        _insert(db, None, rows)
        db.commit()
        _delete(db, eng, [r["id"] for r in rows])
        moved = len(rows)
    else:
        rows = [dict(r._mapping) for r in main.execute(text(
            "SELECT id, owner, label_set, session_id, key_id, content, created_at "
            "FROM label_memories WHERE label_set = :l"), {"l": label_set}).all()]
        if rows:
            eng = ls.engine_for(target, db.get_bind(), main_db=db)
            _insert(db, eng, rows)
            try:
                _delete(db, None, [r["id"] for r in rows])
                db.commit()
            except Exception:
                db.rollback()
                _delete(db, eng, [r["id"] for r in rows])
                raise
            moved = len(rows)
    return moved


def known_sets(db) -> List[str]:
    """Every label set the main database or a compartment holds lines for."""
    from core import label_stores as ls
    sets = {r[0] for r in _main(db).execute(text(
        "SELECT DISTINCT label_set FROM label_memories")).all()}
    for c in ls.known(db.get_bind()):
        try:
            eng = ls.engine_for(c["id"], db.get_bind(), location=c["location"])
        except ls.CompartmentError:
            continue
        with eng.connect() as conn:
            sets.update(r[0] for r in conn.execute(text(
                "SELECT DISTINCT label_set FROM label_memories")).all())
    return sorted(sets)


# ── the turn's two ends ─────────────────────────────────────────────────────

def recall_block(db, owner: Optional[str], label_set: Optional[str], query: str) -> str:
    """The system note a labeled chat's turn carries with what it recalled,
    or ``""``."""
    lines = recall(db, owner, label_set, query)
    if not lines:
        return ""
    return ("Memory context, from this person's chats that carry these same labels. "
            "Do not reference unless the user asks about these topics.\n"
            + "\n".join(f"- {ln}" for ln in lines))


def fact_lines(facts) -> List[str]:
    """The lines worth keeping of what `extract_facts` found: the same text
    and confidence floor shared memory applies."""
    from services.memory.memory_extractor import (
        DEFAULT_CONFIDENCE, MIN_CONFIDENCE, MIN_TEXT_CHARS, normalise_confidence)
    out = []
    for fact in facts or ():
        if isinstance(fact, str):
            line, conf = fact.strip(), DEFAULT_CONFIDENCE
        elif isinstance(fact, dict):
            line = str(fact.get("text", "")).strip()
            conf = normalise_confidence(fact.get("confidence"), DEFAULT_CONFIDENCE)
        else:
            continue
        if len(line) < MIN_TEXT_CHARS or (conf is not None and conf < MIN_CONFIDENCE):
            continue
        out.append(line)
    return out


async def extract_and_remember(sess, session_id: str, owner: Optional[str]) -> int:
    """The memory job of a labeled chat's turn: find what is worth keeping
    with the chat's own model under the chat's route guard (so an air-gapped
    or local-only set never reaches a cloud model), and keep it here.
    Errors are logged, never raised."""
    import asyncio
    from core.database import SessionLocal
    from services.memory.memory_extractor import extract_facts
    from src import route_locality
    from src.chat_labels import route_guard

    def _ready():
        db = SessionLocal()
        try:
            row = db.execute(text("SELECT label_set FROM sessions WHERE id = :sid"),
                             {"sid": session_id}).first()
            label_set = row[0] if row else None
            if not label_set or not enabled_for(db, label_set):
                return None, None
            return label_set, route_guard(db, session_id, owner)
        finally:
            db.close()

    try:
        label_set, guard = await asyncio.to_thread(_ready)
        if not label_set:
            return 0
        from src.task_endpoint import side_job_endpoint_for_turn   # `B2517`
        with route_locality.guard_scope(guard):
            # The side-job endpoint is chosen under the guard, so a model the
            # labels refuse is never picked (`B2418`).
            url, model, headers = await asyncio.to_thread(
                side_job_endpoint_for_turn, getattr(sess, "endpoint_url", None),
                getattr(sess, "model", None), getattr(sess, "headers", None), owner=owner)
            if not url or not model:
                return 0
            found = await extract_facts(sess, url, model, headers)
        lines = fact_lines(found[0] if found else [])
        if not lines:
            return 0

        def _keep():
            db = SessionLocal()
            try:
                return remember(db, owner, session_id, label_set, lines)
            finally:
                db.close()
        kept = await asyncio.to_thread(_keep)
        logger.info("label-private memory: kept %d line(s)", kept)
        return kept
    except Exception as e:  # noqa: BLE001 — a background job; the turn is done
        logger.warning("label-private memory job failed: %s", e.__class__.__name__)
        return 0
