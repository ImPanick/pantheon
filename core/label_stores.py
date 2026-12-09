# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2427`. Compartments: separate storage for an air-gapped label set.

A label the admin air-gaps (`isolation = "airgap"`, any label, plan decision
11) puts every chat that holds it in a compartment of its own: a database
apart from the main one, one per exact label set, so a Confidential chat and
a Confidential + Trade Secret chat never share a store (decision 12).

    where it lives    the first air-gapped label in the set's order that names
                      a location (`store_ref`), else ``labels/`` beside the
                      main database (``DATA_DIR/labels/`` on a default
                      install). A folder gives a SQLite file
                      ``<folder>/<label set>.db``; a ``postgresql://`` URL
                      gives the schema ``labels_<set>`` in that database.
    what it holds     the chat's messages and its label-private memory. The
                      main database keeps the chat's own row (owner, label
                      set, settings, the place its rows are in) so the sidebar
                      can list it, and nothing it said.
    schema            the same tables as the main database, created by
                      ``create_all`` and brought up to date by
                      `_migrate_compartment` every time the store is opened,
                      so a compartment never falls behind the main schema.

Where a chat's rows are is ``sessions.compartment``, written when the chat is
made and whenever a label change moves it (`move`). Every reader of one
chat's messages opens its database with `session_db`, which hands back the
main session for a chat that is not in a compartment and a `RoutedSession`
for one that is: the message tables go to the compartment, everything else
to the main database, so the code that reads a chat does not change.

Readers that look across chats (search, the search index, meaning vectors,
cleanup, statistics) read the main database only, so a compartment's content
is out of their reach by construction, not by a filter someone has to
remember.

The keys stay in the main database: a compartment holds ciphertext, and its
backup (`backup`) carries the wrapped keys beside it, so a restore needs the
key-encryption keys, by design (`restore_check`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session as OrmSession

logger = logging.getLogger(__name__)

#: The tables a compartment holds. ``sessions`` is there as the chat's mirror
#: row (its id, owner and label set), so the message rows keep their foreign
#: key and a backup says whose chats it holds; the main database stays the
#: chat's own row. ``label_compartments`` holds the compartment's own record,
#: with the label audit chain's head written into it nightly.
COMPARTMENT_TABLES = ("sessions", "chat_messages", "label_memories", "label_compartments")

#: The tables `RoutedSession` sends to the compartment. ``sessions`` stays on
#: the main database: it is the chat's own row there.
ROUTED_TABLES = frozenset({"chat_messages"})

#: Bumped when a compartment needs more than `_migrate_compartment` adds.
SCHEMA_VERSION = 1

#: The folder under the main database's own folder (or ``DATA_DIR``) where
#: compartments live when no label names a place.
DEFAULT_DIRNAME = "labels"

_SAFE = re.compile(r"^[a-z0-9_]+(\+[a-z0-9_]+)*$")
_engines: Dict[str, Engine] = {}
_engines_lock = threading.Lock()


class CompartmentError(RuntimeError):
    """A compartment that cannot be opened or written. The message says
    which and why, in words an admin can act on."""


# ── where a compartment lives ───────────────────────────────────────────────

def _check_set(label_set: str) -> str:
    if not label_set or not _SAFE.match(label_set):
        raise CompartmentError(f"'{label_set}' is not a label set")
    return label_set


def _main_url(main_bind) -> str:
    return main_bind.url.render_as_string(hide_password=False)


def default_root(main_bind) -> str:
    """``labels/`` beside the main SQLite file, else under ``DATA_DIR``."""
    try:
        url = main_bind.url
        if url.get_backend_name() == "sqlite" and url.database and url.database != ":memory:" \
                and not str(url.database).lower().startswith("file:"):
            return os.path.join(os.path.dirname(os.path.abspath(str(url.database))), DEFAULT_DIRNAME)
    except Exception:  # noqa: BLE001 — an unusual URL falls back to the data folder
        pass
    from src.constants import DATA_DIR
    return os.path.join(DATA_DIR, DEFAULT_DIRNAME)


def resolve_location(label_set: str, label_rows: Iterable[Any], main_bind) -> str:
    """The database URL a new compartment for *label_set* is made at."""
    _check_set(label_set)
    ref = None
    for r in sorted(label_rows, key=lambda r: str(getattr(r, "key", ""))):
        if getattr(r, "isolation", None) == "airgap" and (getattr(r, "store_ref", None) or "").strip():
            ref = getattr(r, "store_ref").strip()
            break
    if ref and ref.split(":", 1)[0].startswith("postgres"):
        return ref
    folder = os.path.abspath(os.path.expanduser(ref)) if ref else default_root(main_bind)
    return "sqlite:///" + os.path.join(folder, f"{label_set}.db")


def schema_for(label_set: str) -> str:
    return "labels_" + _check_set(label_set).replace("+", "__")


def sqlite_path(location: str) -> Optional[str]:
    """The file of a SQLite compartment, or None for one in Postgres."""
    url = make_url(location)
    if url.get_backend_name() != "sqlite":
        return None
    return str(url.database)


def is_inside_default(path: str, main_bind) -> bool:
    root = os.path.normcase(os.path.realpath(default_root(main_bind)))
    target = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([root, target]) == root
    except ValueError:
        return False


# ── the engine of one compartment ───────────────────────────────────────────

def _new_engine(location: str, label_set: str) -> Engine:
    from core.database import with_shipped_driver   # `B2460`: the driver Pantheon ships
    location = with_shipped_driver(location)
    url = make_url(location)
    if url.get_backend_name() == "sqlite":
        path = str(url.database)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(Path(path).parent, 0o700)
        except OSError:
            # Windows and some mounts ignore POSIX modes; the folder still works.
            pass
        eng = create_engine(location, connect_args={"check_same_thread": False})
        with eng.begin() as conn:
            conn.execute(text("SELECT 1"))
        try:
            os.chmod(path, 0o600)
        except OSError:
            # Same as the folder above: tightening is best effort, not a gate.
            pass
        return eng
    schema = schema_for(label_set)
    eng = create_engine(location, connect_args={"options": f"-csearch_path={schema}"})
    with eng.begin() as conn:
        quoted_schema = conn.dialect.identifier_preparer.quote(schema)
        conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {quoted_schema}"))
    return eng


def _tables():
    from core.database import Base
    return [Base.metadata.tables[t] for t in COMPARTMENT_TABLES]


def _migrate_compartment(bind: Engine) -> List[str]:
    """Create the compartment's tables and add every column the main schema
    has that a table lacks, so an old compartment opened by a newer Pantheon
    is brought up to it. Returns ``table.column`` for each column added."""
    from core.database import Base
    Base.metadata.create_all(bind=bind, tables=_tables())
    added: List[str] = []
    insp = inspect(bind)
    with bind.begin() as conn:
        for table in _tables():
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = col.type.compile(dialect=bind.dialect)
                default = ""
                sd = col.server_default
                if sd is not None and getattr(sd, "arg", None) is not None:
                    arg = sd.arg
                    value = arg if isinstance(arg, str) else str(
                        arg.compile(dialect=bind.dialect, compile_kwargs={"literal_binds": True}))
                    default = f" DEFAULT {value}"
                elif col.default is not None and getattr(col.default, "is_scalar", False):
                    v = col.default.arg
                    if isinstance(v, bool):
                        default = " DEFAULT " + ("TRUE" if v else "FALSE")
                    elif isinstance(v, (int, float)):
                        default = f" DEFAULT {v}"
                conn.execute(text(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {ddl}{default}"))
                added.append(f"{table.name}.{col.name}")
    return added


def engine_for(label_set: str, main_bind, *, location: Optional[str] = None,
               create: bool = True, main_db=None) -> Engine:
    """The engine of *label_set*'s compartment, made and brought up to the
    main schema the first time it is asked for in this process. Its place is
    the one recorded in ``label_compartments`` when it was made; a new one is
    made where `resolve_location` says and recorded: in *main_db*'s
    transaction when the caller is in one (SQLite has one writer, so a second
    session writing the record would wait on the caller's own lock), else
    at once."""
    _check_set(label_set)
    if location is None:
        location = recorded_location(label_set, main_bind)
    if location is None:
        if not create:
            raise CompartmentError(f"there is no compartment for {label_set}")
        from core.database import SensitivityLabel
        from src.label_policy import parse_set
        with OrmSession(bind=main_bind) as db:
            rows = db.query(SensitivityLabel).filter(
                SensitivityLabel.key.in_(parse_set(label_set))).all()
            location = resolve_location(label_set, rows, main_bind)
    key = f"{_main_url(main_bind)}|{location}|{label_set}"
    with _engines_lock:
        eng = _engines.get(key)
        if eng is not None:
            return eng
        try:
            eng = _new_engine(location, label_set)
            added = _migrate_compartment(eng)
        except Exception as e:
            raise CompartmentError(
                f"the {label_set} compartment at {_display(location)} cannot be opened "
                f"({e.__class__.__name__})") from None
        _engines[key] = eng
    _record(label_set, location, main_bind, eng, main_db)
    if added:
        logger.info("compartment %s brought up to the main schema: %s", label_set, ", ".join(added))
    return eng


def _display(location: str) -> str:
    try:
        return make_url(location).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 — shown to an admin, never parsed
        return "its location"


def recorded_location(label_set: str, main_bind) -> Optional[str]:
    with main_bind.connect() as conn:
        try:
            row = conn.execute(text("SELECT location FROM label_compartments WHERE id = :id"),
                               {"id": label_set}).first()
        except Exception:  # noqa: BLE001 — no table yet means no compartment yet
            return None
    return row[0] if row else None


def _record(label_set: str, location: str, main_bind, eng: Engine, main_db=None) -> None:
    from core.database import LabelCompartment, utcnow_naive

    def put(db) -> bool:
        row = db.get(LabelCompartment, label_set)
        if row is None:
            db.add(LabelCompartment(id=label_set, location=location,
                                    schema_version=SCHEMA_VERSION, created_at=utcnow_naive()))
            return True
        if (row.schema_version or 0) < SCHEMA_VERSION:
            row.schema_version = SCHEMA_VERSION
            return True
        return False

    if main_db is not None:
        if put(main_db):
            main_db.flush()
    else:
        with OrmSession(bind=main_bind) as db:
            if put(db):
                db.commit()
    with OrmSession(bind=eng) as db:
        if put(db):
            db.commit()


def forget_engines() -> None:
    """Close every compartment engine (tests, and a restore)."""
    with _engines_lock:
        for eng in _engines.values():
            try:
                eng.dispose()
            except Exception:  # noqa: BLE001 — closing; nothing to keep
                pass
        _engines.clear()


# ── which chats are where ───────────────────────────────────────────────────

def target_for(db, label_set: Optional[str]) -> Optional[str]:
    """The compartment a chat with *label_set* belongs in: the set itself
    when its policy is air-gapped, else None (the main database)."""
    if not label_set:
        return None
    from src.label_policy import policy_for_set
    return label_set if policy_for_set(db, label_set).isolation == "airgap" else None


_UNKNOWN = object()


def _loaded_compartment(db, session_id: str):
    """The chat's ``compartment`` from *db*'s identity map when its row is
    already loaded there, with no statement; ``_UNKNOWN`` otherwise."""
    if not isinstance(db, OrmSession):
        return _UNKNOWN
    from sqlalchemy.orm.util import identity_key
    from core.database import Session as DbSession
    obj = db.identity_map.get(identity_key(DbSession, session_id))
    if obj is None:
        return _UNKNOWN
    state = inspect(obj).dict
    if "compartment" not in state:
        return _UNKNOWN
    value = state["compartment"]
    return value if isinstance(value, str) and value else None


def compartment_of(db, session_id: str) -> Optional[str]:
    """Where *session_id*'s rows are now: a label set, or None for main. Read
    from the chat's row when *db* has already loaded it."""
    known_value = _loaded_compartment(db, session_id)
    if known_value is not _UNKNOWN:
        return known_value
    try:
        row = db.execute(text("SELECT compartment FROM sessions WHERE id = :sid"),
                         {"sid": session_id}).first()
    except Exception:  # noqa: BLE001 — an older main schema has no compartments
        return None
    value = row[0] if row else None
    return value if isinstance(value, str) and value else None


class RoutedSession(OrmSession):
    """An ORM session for one chat in a compartment: the message tables are
    read and written in the compartment, everything else in the main
    database. Commit commits both."""

    def __init__(self, *, main_bind, compartment_bind=None, compartment: Optional[str] = None,
                 session_id: Optional[str] = None, **kw):
        super().__init__(bind=main_bind, **kw)
        self.compartment_bind = compartment_bind
        self.compartment = compartment
        self.main_bind = main_bind
        # Given only the chat's id, where its rows are is worked out the first
        # time a message table is touched: from the chat's row when this
        # session has loaded it (no statement), else with one read.
        self._chat_id = session_id
        self._resolved = compartment_bind is not None or session_id is None

    def _routed_bind(self):
        if not self._resolved:
            key = _loaded_compartment(self, self._chat_id)
            if key is _UNKNOWN:
                conn = self.connection(bind_arguments={"bind": self.main_bind})
                key = compartment_of(conn, self._chat_id)
            self.compartment = key
            self.compartment_bind = engine_for(key, self.main_bind) if key else None
            self._resolved = True
        return self.compartment_bind

    def get_bind(self, mapper=None, clause=None, bind=None, **kw):  # noqa: D401
        if bind is not None:
            return bind
        table = None
        if mapper is not None:
            try:
                table = inspect(mapper).local_table.name
            except Exception:  # noqa: BLE001 — not a mapped class; use the default
                table = None
        if table is None and clause is not None:
            try:
                froms = clause.get_final_froms() if hasattr(clause, "get_final_froms") else []
                names = {getattr(f, "name", None) for f in froms}
                if names and names <= ROUTED_TABLES:
                    table = next(iter(names))
            except Exception:  # noqa: BLE001 — anything else is the main database's
                table = None
        if table in ROUTED_TABLES:
            routed = self._routed_bind()
            if routed is not None:
                return routed
        return super().get_bind(mapper=mapper, clause=clause, **kw)


def session_db(session_id: Optional[str], factory=None, *, row=None):
    """An ORM session for reading or writing *session_id*: the plain main
    session, or a `RoutedSession` when the chat is in a compartment. The
    caller closes it like any other. *row*, the chat's row as the caller
    already read it, settles where its rows are with no statement."""
    if factory is None:
        from core.database import SessionLocal as factory
    db = factory()
    if not session_id or not isinstance(db, OrmSession):
        return db
    main_bind = db.get_bind()
    db.close()
    # Where the chat's rows are is settled when a message table is first
    # touched, so a read that loads the chat's row first costs no extra
    # statement (`P23-07`: a warm read is two).
    routed = RoutedSession(main_bind=main_bind, session_id=session_id, autoflush=False)
    if row is not None and getattr(row, "id", None) == session_id:
        state = inspect(row).dict
        if "compartment" in state:
            key = state["compartment"] if isinstance(state["compartment"], str) else None
            routed.compartment = key or None
            routed.compartment_bind = engine_for(key, main_bind) if key else None
            routed._resolved = True
    return routed


@contextmanager
def chat_rows(db, session_id: Optional[str]):
    """A session that reads *session_id*'s message rows, for code handed a
    main session: *db* itself when the chat is in the main database, else a
    `RoutedSession` over the same main database, closed afterwards."""
    key = compartment_of(db, session_id) if session_id else None
    if not key:
        yield db
        return
    main_bind = db.get_bind()
    routed = RoutedSession(main_bind=main_bind, compartment_bind=engine_for(key, main_bind),
                           compartment=key, autoflush=False)
    try:
        yield routed
    finally:
        routed.close()


def message_counts(main_bind, *, role: Optional[str] = None, owner: Optional[str] = None,
                   since=None) -> Dict[str, int]:
    """How many messages each chat in a compartment has, by chat id: for the
    readers that count every chat's messages (the sidebar, cleanup, a daily
    cap), which would otherwise take a compartment's chats for empty."""
    out: Dict[str, int] = {}
    q = ("SELECT m.session_id, COUNT(m.id) FROM chat_messages m "
         "JOIN sessions s ON s.id = m.session_id WHERE 1 = 1")
    args: Dict[str, Any] = {}
    if role is not None:
        q += " AND m.role = :role"
        args["role"] = role
    if owner is not None:
        q += " AND s.owner = :owner"
        args["owner"] = owner
    if since is not None:
        q += " AND m.timestamp >= :since"
        args["since"] = since
    q += " GROUP BY m.session_id"
    for c in known(main_bind):
        try:
            eng = engine_for(c["id"], main_bind, location=c["location"])
        except CompartmentError as e:
            logger.warning("%s", e)
            continue
        with eng.connect() as conn:
            for sid, n in conn.execute(text(q), args).all():
                out[sid] = out.get(sid, 0) + int(n)
    return out


def messages_connection(db):
    """The connection *db* reads ``chat_messages`` on, in its transaction."""
    from core.database import ChatMessage
    if isinstance(db, RoutedSession):
        return db.connection(bind_arguments={"mapper": inspect(ChatMessage)})
    return db.connection()


def main_connection(conn, orm_session=None):
    """A connection to the main database in the same transaction as
    *orm_session* where there is one: what the sealing code reads keys over
    when a message row is written in a compartment."""
    if isinstance(orm_session, RoutedSession) and conn.engine is not orm_session.main_bind:
        return orm_session.connection(bind_arguments={"bind": orm_session.main_bind})
    return conn


def is_compartment_engine(eng) -> bool:
    return any(e is eng for e in list(_engines.values()))


# ── the mirror row and moves ────────────────────────────────────────────────

def _mirror(conn, row: Dict[str, Any], compartment: str) -> None:
    have = conn.execute(text("SELECT 1 FROM sessions WHERE id = :sid"), {"sid": row["id"]}).first()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if have:
        conn.execute(text("UPDATE sessions SET owner = :o, label_set = :l, sealed = :s, "
                          "compartment = :c WHERE id = :sid"),
                     {"o": row.get("owner"), "l": row.get("label_set"), "s": True,
                      "c": compartment, "sid": row["id"]})
        return
    # Only what keeps the message rows' foreign key and says whose chat it is:
    # the title stays in the main database.
    conn.execute(text(
        "INSERT INTO sessions (id, name, endpoint_url, model, owner, rag, archived, headers, "
        "is_important, message_count, total_input_tokens, total_output_tokens, label_set, "
        "sealed, compartment, created_at, updated_at, last_accessed) VALUES "
        "(:sid, '', '', '', :o, :f, :f, '{}', :f, 0, 0, 0, :l, :t, :c, :now, :now, :now)"),
        {"sid": row["id"], "o": row.get("owner"), "l": row.get("label_set"), "f": False,
         "t": True, "c": compartment, "now": now})


def place_new_chat(db, session_row) -> Optional[str]:
    """Where a chat just made with labels is kept: writes its mirror row in
    its compartment (made if need be) and ``sessions.compartment``. Returns
    the compartment, or None. Runs in the caller's transaction for the main
    side; the mirror row is committed at once, and a mirror with no main row
    is swept (`sweep_strays`)."""
    key = target_for(db, getattr(session_row, "label_set", None))
    if not key:
        return None
    eng = engine_for(key, db.get_bind(), main_db=db)
    with eng.begin() as conn:
        _mirror(conn, {"id": session_row.id, "owner": session_row.owner,
                       "label_set": session_row.label_set}, key)
    session_row.compartment = key
    return key


_SELECT_ROWS = ("SELECT id, session_id, role, content, metadata, timestamp, sealed "
                "FROM chat_messages WHERE session_id = :sid")
_INSERT_ROW = ("INSERT INTO chat_messages (id, session_id, role, content, metadata, timestamp, sealed) "
               "VALUES (:id, :sid, :role, :c, :m, :ts, :s)")


def read_rows(conn, session_id: str) -> list:
    """*session_id*'s message rows as they are stored (sealed or not)."""
    return list(conn.execute(text(_SELECT_ROWS), {"sid": session_id}).all())


def write_rows(conn, rows) -> None:
    for r in rows:
        conn.execute(text(_INSERT_ROW), {"id": r[0], "sid": r[1], "role": r[2], "c": r[3],
                                          "m": r[4], "ts": r[5], "s": bool(r[6])})


def delete_rows(conn, session_id: str, *, mirror: bool) -> None:
    """*session_id*'s message rows on *conn*; with *mirror*, its mirror row
    too (a compartment the chat is leaving)."""
    conn.execute(text("DELETE FROM chat_messages WHERE session_id = :sid"), {"sid": session_id})
    if mirror:
        conn.execute(text("DELETE FROM sessions WHERE id = :sid"), {"sid": session_id})


def copy_into(main_bind, target: str, rows, *, session_id: str, owner: Optional[str],
              label_set: Optional[str], main_db=None) -> None:
    """Write *rows* into *target*'s compartment with the chat's mirror row,
    committed at once: the first half of a move. The main database is then
    pointed at the target in the caller's transaction; if that does not
    commit, `undo_copy` takes the copy back."""
    eng = engine_for(target, main_bind, main_db=main_db)
    with eng.begin() as conn:
        _mirror(conn, {"id": session_id, "owner": owner, "label_set": label_set}, target)
        delete_rows(conn, session_id, mirror=False)
        write_rows(conn, rows)


def undo_copy(main_bind, session_id: str, target: Optional[str]) -> None:
    """A move whose main transaction did not commit: take back the copy."""
    if target is None:
        return
    with engine_for(target, main_bind).begin() as conn:
        delete_rows(conn, session_id, mirror=True)


def relocate(db, session_id: str, *, actor: str = "system") -> Optional[str]:
    """Move one chat to where its label set's policy now says it lives (an
    admin air-gapped a label, or took the air gap off): its rows are copied
    as they are, still sealed under the same key, the main row is pointed at
    the new place, and the old copies are deleted. Returns where it is now.
    The caller passes a main session and commits nothing for it: this does."""
    from src.events import record_label_audit
    from src.label_policy import parse_set
    row = db.execute(text("SELECT owner, label_set, compartment FROM sessions WHERE id = :sid"),
                     {"sid": session_id}).first()
    if row is None:
        return None
    owner, label_set, source = row[0], row[1], row[2] or None
    target = target_for(db, label_set)
    if target == source:
        return source
    main_bind = db.get_bind()
    if source is None:
        rows = read_rows(db.connection(), session_id)
    else:
        with engine_for(source, main_bind).connect() as c:
            rows = read_rows(c, session_id)
    try:
        if target is None:
            write_rows(db.connection(), rows)
        else:
            copy_into(main_bind, target, rows, session_id=session_id, owner=owner,
                      label_set=label_set, main_db=db)
        if source is None:
            delete_rows(db.connection(), session_id, mirror=False)
        db.execute(text("UPDATE sessions SET compartment = :c WHERE id = :sid"),
                   {"c": target, "sid": session_id})
        db.commit()
    except Exception:
        db.rollback()
        undo_copy(main_bind, session_id, target)
        raise
    if source is not None:
        with engine_for(source, main_bind).begin() as c:
            delete_rows(c, session_id, mirror=True)
    record_label_audit("compartment_move", owner=owner, session_id=session_id,
                       labels=parse_set(label_set), actor=actor,
                       detail={"from": source or "main", "to": target or "main",
                               "messages": len(rows)})
    return target


def forget_chat(main_bind, session_id: str, compartment: Optional[str]) -> None:
    """A chat deleted from the main database: its compartment rows go too.
    What it kept in label-private memory stays, as shared memory outlives the
    chat it came from (`B2428`)."""
    if not compartment:
        return
    try:
        with engine_for(compartment, main_bind).begin() as conn:
            conn.execute(text("DELETE FROM chat_messages WHERE session_id = :sid"), {"sid": session_id})
            conn.execute(text("DELETE FROM sessions WHERE id = :sid"), {"sid": session_id})
    except CompartmentError as e:
        # The key is shredded with the chat, so what is left cannot be read;
        # `sweep_strays` takes it away when the compartment opens again.
        logger.warning("compartment rows of a deleted chat left for the sweep: %s", e)


def known(main_bind) -> List[Dict[str, Any]]:
    """Every compartment the main database has recorded."""
    from core.database import LabelCompartment
    with OrmSession(bind=main_bind) as db:
        try:
            rows = db.query(LabelCompartment).order_by(LabelCompartment.id).all()
        except Exception:  # noqa: BLE001 — no table yet
            return []
        return [{"id": r.id, "location": r.location, "schema_version": r.schema_version,
                 "created_at": r.created_at, "last_backup_at": r.last_backup_at,
                 "last_backup_path": r.last_backup_path,
                 "last_restore_check_at": r.last_restore_check_at,
                 "last_restore_ok": r.last_restore_ok,
                 "last_restore_detail": r.last_restore_detail,
                 "chain_head_at": r.chain_head_at} for r in rows]


def sweep_strays(main_bind) -> int:
    """Delete compartment rows whose chat is not there by the main database's
    word (a move or delete interrupted between its two commits). They are
    sealed under a key that is gone or elsewhere, so nothing is lost."""
    removed = 0
    with main_bind.connect() as mconn:
        where = {sid: comp for sid, comp in mconn.execute(text(
            "SELECT id, compartment FROM sessions WHERE compartment IS NOT NULL")).all()}
    for c in known(main_bind):
        try:
            eng = engine_for(c["id"], main_bind, location=c["location"])
        except CompartmentError as e:
            logger.warning("%s", e)
            continue
        with eng.begin() as conn:
            for (sid,) in conn.execute(text("SELECT id FROM sessions")).all():
                if where.get(sid) != c["id"]:
                    conn.execute(text("DELETE FROM chat_messages WHERE session_id = :s"), {"s": sid})
                    conn.execute(text("DELETE FROM sessions WHERE id = :s"), {"s": sid})
                    removed += 1
    return removed


def iter_compartment_messages(main_bind, *, session_id: Optional[str] = None,
                              exclude_session: Optional[str] = None) -> Iterator[Tuple]:
    """Every sealed message in every compartment, as
    ``(id, session_id, owner, content, metadata)``: for the few readers that
    must still see a compartment's references (an upload it shows)."""
    for c in known(main_bind):
        try:
            eng = engine_for(c["id"], main_bind, location=c["location"])
        except CompartmentError as e:
            logger.warning("%s", e)
            continue
        q = ("SELECT m.id, m.session_id, s.owner, m.content, m.metadata FROM chat_messages m "
             "JOIN sessions s ON s.id = m.session_id WHERE m.sealed = :t")
        args: Dict[str, Any] = {"t": True}
        if session_id is not None:
            q += " AND m.session_id = :sid"
            args["sid"] = session_id
        if exclude_session is not None:
            q += " AND m.session_id != :ex"
            args["ex"] = exclude_session
        with eng.connect() as conn:
            for row in conn.execute(text(q), args):
                yield tuple(row)


# ── availability: backup, restore check, the audit chain's head ─────────────

def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup_root(main_bind) -> str:
    """Where compartment backups go: the ``label_backup_dir`` setting, else
    ``label-backups/`` beside the compartments' default folder. Apart from the
    main backup (`scripts/pantheon-backup` leaves ``labels/`` out)."""
    try:
        from src.settings import get_setting
        configured = (get_setting("label_backup_dir") or "").strip()
    except Exception:  # noqa: BLE001 — settings unreadable means the default
        configured = ""
    if configured:
        return os.path.abspath(os.path.expanduser(configured))
    return os.path.join(os.path.dirname(default_root(main_bind)), "label-backups")


def backup(label_set: str, main_bind, *, dest_root: Optional[str] = None,
           actor: str = "system") -> Dict[str, Any]:
    """Back up one compartment: a consistent copy of its database, the wrapped
    keys of its chats (each chat's data key and its owners' label keys, all
    still wrapped by the label's key-encryption key), and a checksum file.
    Restoring it needs the key-encryption keys, by design. SQLite
    compartments only; a Postgres compartment is backed up with that
    database."""
    _check_set(label_set)
    location = recorded_location(label_set, main_bind)
    if location is None:
        raise CompartmentError(f"there is no compartment for {label_set}")
    src = sqlite_path(location)
    if src is None:
        raise CompartmentError("a compartment in Postgres is backed up with that database "
                               "(pg_dump of its schema), not from here")
    eng = engine_for(label_set, main_bind, location=location)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    base = os.path.realpath(dest_root or backup_root(main_bind))
    root = os.path.realpath(os.path.join(base, label_set))
    folder = os.path.realpath(os.path.join(root, stamp))
    if not (root.startswith(base + os.sep) and folder.startswith(root + os.sep)):
        raise CompartmentError(f"'{label_set}' would back up outside the backup folder")
    os.makedirs(folder, exist_ok=True)
    try:
        os.chmod(root, 0o700)
        os.chmod(folder, 0o700)
    except OSError:
        # Best effort on filesystems without POSIX modes; the backup still runs.
        pass
    db_copy = os.path.join(folder, "compartment.db")
    eng.dispose()
    s = sqlite3.connect(src)
    d = sqlite3.connect(db_copy)
    try:
        with d:
            s.backup(d)
        # One self-contained file: a copy left in WAL mode grows sidecars the
        # moment it is opened, and the checksum would cover half of it.
        d.execute("PRAGMA journal_mode=DELETE")
    finally:
        s.close()
        d.close()
    c = sqlite3.connect(db_copy)
    try:
        sids = [r[0] for r in c.execute("SELECT id FROM sessions").fetchall()]
        owners = sorted({r[0] or "" for r in c.execute("SELECT owner FROM sessions").fetchall()})
        mem_keys = sorted({r[0] for r in c.execute(
            "SELECT key_id FROM label_memories WHERE key_id IS NOT NULL").fetchall()})
    finally:
        c.close()
    from src.label_policy import parse_set
    labels = parse_set(label_set)
    with main_bind.connect() as conn:
        key_ids = list(sids) + mem_keys
        data_keys = []
        for sid in key_ids:
            r = conn.execute(text("SELECT session_id, owner, label_set, wrapped_key FROM "
                                  "chat_data_keys WHERE session_id = :s"), {"s": sid}).first()
            if r:
                data_keys.append({"session_id": r[0], "owner": r[1], "label_set": r[2],
                                  "wrapped_key": r[3]})
        label_keys = []
        for owner in owners:
            for label in labels:
                r = conn.execute(text("SELECT owner, label, wrapped_key, kek_id FROM label_keys "
                                      "WHERE owner = :o AND label = :l"),
                                 {"o": owner, "l": label}).first()
                if r:
                    label_keys.append({"owner": r[0], "label": r[1], "wrapped_key": r[2],
                                       "kek_id": r[3]})
    from src.events import label_audit_head
    head = label_audit_head()
    keys_path = os.path.join(folder, "keys.json")
    with open(keys_path, "w", encoding="utf-8") as f:
        json.dump({"label_set": label_set, "data_keys": data_keys, "label_keys": label_keys,
                   "audit_head": head, "schema_version": SCHEMA_VERSION}, f, indent=1)
    sums = {name: _sha256(os.path.join(folder, name)) for name in ("compartment.db", "keys.json")}
    with open(os.path.join(folder, "SHA256SUMS"), "w", encoding="utf-8") as f:
        for name, digest in sums.items():
            f.write(f"{digest}  {name}\n")
    for name in ("compartment.db", "keys.json", "SHA256SUMS"):
        try:
            os.chmod(os.path.join(folder, name), 0o600)
        except OSError:
            # Best effort, as for the folder; the file is written either way.
            pass
    from core.database import LabelCompartment, utcnow_naive
    with OrmSession(bind=main_bind) as db:
        row = db.get(LabelCompartment, label_set)
        if row is not None:
            row.last_backup_at = utcnow_naive()
            row.last_backup_path = folder
            db.commit()
    from src.events import record_label_audit
    record_label_audit("backup", labels=labels, actor=actor,
                       detail={"scope": "compartment", "chats": len(sids)})
    return {"label_set": label_set, "path": folder, "chats": len(sids),
            "data_keys": len(data_keys), "label_keys": len(label_keys)}


def latest_backup(label_set: str, main_bind) -> Optional[str]:
    for c in known(main_bind):
        if c["id"] == label_set and c["last_backup_path"] and os.path.isdir(c["last_backup_path"]):
            return c["last_backup_path"]
    return None


def restore_check(label_set: str, main_bind, *, backup_path: Optional[str] = None,
                  sample: int = 20, actor: str = "system") -> Dict[str, Any]:
    """Restore a compartment backup into a scratch folder, check its
    checksums, open a sample of its messages with the keys it carries
    (unwrapped by today's key-encryption keys), and verify the label audit
    chain, including that the chain head the backup recorded is still in it.
    Records the result on the compartment and in the audit. Never touches
    the live compartment."""
    from src.label_crypto import LabelKeyMissing, open_backup_message
    _check_set(label_set)
    path = backup_path or latest_backup(label_set, main_bind)
    result: Dict[str, Any] = {"label_set": label_set, "ok": False, "opened": 0, "sampled": 0,
                              "chain_ok": False, "why": None}
    if not path or not os.path.isdir(path):
        result["why"] = "there is no backup of this compartment yet"
        return _record_check(label_set, main_bind, result, actor)
    scratch = tempfile.mkdtemp(prefix="pantheon-restore-check-")
    try:
        try:
            with open(os.path.join(path, "SHA256SUMS"), encoding="utf-8") as f:
                expected = dict(reversed(line.strip().split("  ", 1)) for line in f if line.strip())
        except OSError:
            result["why"] = "the backup has no checksum file"
            return _record_check(label_set, main_bind, result, actor)
        for name, digest in expected.items():
            copy = os.path.join(scratch, name)
            shutil.copyfile(os.path.join(path, name), copy)
            if _sha256(copy) != digest:
                result["why"] = f"{name} does not match its checksum"
                return _record_check(label_set, main_bind, result, actor)
        with open(os.path.join(scratch, "keys.json"), encoding="utf-8") as f:
            keys = json.load(f)
        c = sqlite3.connect(os.path.join(scratch, "compartment.db"))
        try:
            rows = c.execute(
                "SELECT m.id, m.session_id, s.owner, s.label_set, m.content FROM chat_messages m "
                "JOIN sessions s ON s.id = m.session_id WHERE m.sealed = 1 "
                "ORDER BY m.timestamp DESC LIMIT ?", (int(sample),)).fetchall()
        finally:
            c.close()
        opened = 0
        for mid, sid, owner, lset, content in rows:
            try:
                open_backup_message(keys, sid, owner, lset, mid, content, main_bind)
                opened += 1
            except LabelKeyMissing as e:
                logger.warning("restore check of %s: message %s does not open: %s", label_set, mid, e)
                result["why"] = "a message does not open with the backup's keys (the server log names it)"
                break
        result["sampled"], result["opened"] = len(rows), opened
        from src.events import label_audit_contains, verify_label_audit
        chain = verify_label_audit()
        head = keys.get("audit_head") or {}
        head_ok = (not head.get("row_hash")) or label_audit_contains(head["row_hash"])
        result["chain_ok"] = bool(chain.get("ok")) and head_ok
        if not chain.get("ok"):
            result["why"] = result["why"] or f"the label audit chain breaks: {chain.get('why')}"
        elif not head_ok:
            result["why"] = result["why"] or ("the audit row the backup recorded is no longer in "
                                              "the chain, so the audit was rewritten after it")
        result["ok"] = result["chain_ok"] and opened == len(rows)
        return _record_check(label_set, main_bind, result, actor)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _record_check(label_set, main_bind, result, actor):
    from core.database import LabelCompartment, utcnow_naive
    from src.events import record_label_audit
    from src.label_policy import parse_set
    with OrmSession(bind=main_bind) as db:
        row = db.get(LabelCompartment, label_set)
        if row is not None:
            row.last_restore_check_at = utcnow_naive()
            row.last_restore_ok = bool(result["ok"])
            row.last_restore_detail = (result.get("why") or "")[:300] or None
            db.commit()
    record_label_audit("restore_check", labels=parse_set(label_set), actor=actor,
                       detail={"scope": "compartment", "ok": bool(result["ok"]), "sampled": result["sampled"],
                               "opened": result["opened"], "chain_ok": bool(result["chain_ok"])})
    return result


def write_chain_heads(main_bind) -> int:
    """Write the label audit chain's head into every compartment, so a
    rewrite of the main database's audit shows up against the copy."""
    from core.database import LabelCompartment, utcnow_naive
    from src.events import label_audit_head
    head = label_audit_head()
    if not head.get("row_hash"):
        return 0
    n = 0
    for c in known(main_bind):
        try:
            eng = engine_for(c["id"], main_bind, location=c["location"])
        except CompartmentError as e:
            logger.warning("%s", e)
            continue
        now = utcnow_naive()
        for bind in (eng, main_bind):
            with OrmSession(bind=bind) as db:
                row = db.get(LabelCompartment, c["id"])
                if row is not None:
                    row.chain_head = head["row_hash"]
                    row.chain_head_at = now
                    db.commit()
        n += 1
    return n


def health(main_bind) -> List[Dict[str, Any]]:
    """Each compartment as the admin panel shows it: where it is, whether it
    opens, its chats, last backup and last restore check."""
    out = []
    for c in known(main_bind):
        item = dict(c)
        item["location"] = _display(c["location"])
        for k in ("created_at", "last_backup_at", "last_restore_check_at", "chain_head_at"):
            item[k] = item[k].isoformat() + "Z" if item.get(k) else None
        item.pop("last_backup_path", None)
        try:
            eng = engine_for(c["id"], main_bind, location=c["location"])
            with eng.connect() as conn:
                item["chats"] = conn.execute(text("SELECT COUNT(*) FROM sessions")).scalar() or 0
                item["messages"] = conn.execute(text("SELECT COUNT(*) FROM chat_messages")).scalar() or 0
            item["opens"], item["problem"] = True, None
        except Exception as e:  # noqa: BLE001 — one compartment never hides the rest
            # The exception's own text can carry a database URL with its
            # password, so the admin sees its kind and the log has the rest.
            logger.warning("compartment %s does not open: %s", c["id"], e)
            item["opens"] = False
            item["problem"] = (f"its database does not open ({type(e).__name__}); "
                               "the server log has the reason")
            item["chats"] = item["messages"] = None
        out.append(item)
    return out


def nightly(main_bind, *, actor: str = "system") -> Dict[str, Any]:
    """The nightly run: back up every SQLite compartment and copy the label
    audit chain's head into each one. A compartment that fails is listed and
    the rest still run."""
    done, failed = [], []
    for c in known(main_bind):
        if sqlite_path(c["location"]) is None:
            continue
        try:
            backup(c["id"], main_bind, actor=actor)
            done.append(c["id"])
        except Exception as e:  # noqa: BLE001 — one compartment never stops the rest
            logger.warning("compartment backup failed for %s: %s", c["id"], type(e).__name__)
            failed.append(c["id"])
    heads = write_chain_heads(main_bind)
    return {"backed_up": done, "failed": failed, "chain_heads": heads}
