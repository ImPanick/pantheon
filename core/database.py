# SPDX-License-Identifier: AGPL-3.0-or-later
import asyncio
import functools
import json
import os
import re
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse
from sqlalchemy import DDL, event, create_engine, Column, String, Text, Boolean, DateTime, Integer, Float, ForeignKey, JSON, Index, UniqueConstraint, false, func, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.types import TypeDecorator
from sqlalchemy.orm import declarative_base, declared_attr
from sqlalchemy.orm import relationship, sessionmaker, backref, deferred
from sqlalchemy.orm import Session as _OrmSession
from sqlalchemy.pool import Pool, StaticPool

from src.runtime_paths import get_app_root
from core.platform_compat import safe_chmod, IS_WINDOWS

logger = logging.getLogger(__name__)

# Create base class for declarative models
Base = declarative_base()


# `B2173`. The one definition is `src/utc_clock.py`, so a module that must not
# import this one (SQLAlchemy and the engine) has the same clock; re-exported
# here for its many importers.
from src.utc_clock import utcnow_naive  # noqa: E402,F401


class TimestampMixin:
    """Mixin that adds timestamp fields to models"""
    @declared_attr
    def created_at(cls):
        return Column(DateTime, default=utcnow_naive, nullable=False)
    
    @declared_attr
    def updated_at(cls):
        return Column(DateTime, default=utcnow_naive, onupdate=utcnow_naive, nullable=False)

# Ensure the writable data directory exists before SQLite connects.
from src.constants import DATA_DIR, AUTH_FILE, MEMORY_FILE, USER_PREFS_FILE, SETTINGS_FILE
Path(DATA_DIR).mkdir(parents=True, exist_ok=True)


def _default_database_url() -> str:
    return f"sqlite:///{Path(DATA_DIR) / 'app.db'}"


def _normalize_sqlite_url(url: str) -> str:
    """Resolve relative ordinary SQLite paths without rewriting URI filenames."""
    try:
        parsed = make_url(url)
    except Exception:
        return url

    if parsed.get_backend_name() != "sqlite":
        return url

    db_path = parsed.database
    if (
        not db_path
        or db_path == ":memory:"
        or str(db_path).lower().startswith("file:")
        or os.path.isabs(str(db_path))
    ):
        return url

    absolute_path = (Path(get_app_root()) / str(db_path)).resolve().as_posix()
    return parsed.set(database=absolute_path).render_as_string(
        hide_password=False
    )


# `B2460`: the Postgres driver Pantheon ships. SQLAlchemy 2.1 made a bare
# `postgresql://` URL load psycopg 3, which Pantheon does not install, so the
# URL every guide shows failed at startup with `No module named 'psycopg'`.
SHIPPED_POSTGRES_DRIVER = "psycopg2"


def with_shipped_driver(url: str) -> str:
    """A Postgres URL that names no driver gets the one Pantheon ships, and
    `postgres://` (what Heroku-style hosts and many Compose files write) is
    read as `postgresql://`. A URL naming its own driver, or not Postgres,
    is returned as it came."""
    raw = url.strip()
    if raw.lower().startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]
    try:
        parsed = make_url(raw)
    except Exception:
        return url
    if parsed.drivername != "postgresql":
        return url if raw == url.strip() else raw
    return parsed.set(drivername=f"postgresql+{SHIPPED_POSTGRES_DRIVER}").render_as_string(
        hide_password=False
    )


# Get database URL from environment, default to SQLite in DATA_DIR
DATABASE_URL = with_shipped_driver(
    _normalize_sqlite_url(os.getenv("DATABASE_URL", _default_database_url()))
)


# Sidecar files SQLite can create next to the main DB. -journal is the default
# rollback journal; -wal/-shm appear once WAL is enabled. Each can hold copies of
# secret-bearing pages, so they get the same 0o600 lockdown as the DB itself.
_SQLITE_SIDECARS = ("-journal", "-wal", "-shm")


def _sqlite_db_path(url) -> Optional[str]:
    """Return the filesystem path for a file-backed SQLite URL.

    SQLite query parameters such as ``mode=memory`` only affect filename
    semantics when SQLAlchemy enables URI handling with ``uri=true``. Ordinary
    file URLs must therefore remain file-backed even when they contain a query
    parameter named ``mode``.

    For SQLite ``file:`` URIs, an empty authority or ``localhost`` identifies a
    local path. Other authorities are retained as UNC-style paths.
    """
    if url.get_backend_name() != "sqlite":
        return None

    db_path = url.database
    if not db_path or db_path == ":memory:":
        return None

    db_path = str(db_path)
    query = {
        str(key).lower(): str(value).strip().lower()
        for key, value in dict(getattr(url, "query", {}) or {}).items()
    }
    # flag-spelling: not ours. `?uri=true` is SQLAlchemy's own spelling in a
    # connection URL, and these four words are the ones *it* accepts there —
    # the same standing `NOT_OURS` records for `PATH` and `HF_TOKEN` above.
    # Routing it through `env_flags` would make this line agree with Pantheon
    # about a string SQLAlchemy is going to parse either way (`B97`).
    uri_enabled = query.get("uri") in {"1", "true", "yes", "on"}
    is_file_uri = db_path.lower().startswith("file:")

    if not uri_enabled or not is_file_uri:
        return db_path

    if (
        db_path.lower().startswith("file::memory:")
        or query.get("mode") == "memory"
        # `B2195`: SQLite's in-memory VFS, which `_engine_target` names
        or query.get("vfs") == "memdb"
    ):
        return None

    parsed = urlparse(db_path)
    fs_path = parsed.path or ""
    if not fs_path or fs_path == ":memory:":
        return None

    authority = parsed.netloc
    if authority and authority.lower() != "localhost":
        fs_path = f"//{authority}{fs_path}"

    return unquote(fs_path)


def _pool_for(url: str) -> dict:
    """`StaticPool` for a SQLite database that lives only in memory, when it
    cannot be given a connection per thread (`_engine_target`).

    `B1410`/`B1491`/`B1085`. An in-memory SQLite database belongs to the ONE
    connection that opened it, and SQLAlchemy's default pool for one is
    `SingletonThreadPool`: a connection per thread, at most five kept. So a
    `:memory:` URL here meant, measured on SQLAlchemy 2.1.1:

      * every thread but the one `init_db()` ran on opened its own EMPTY
        database — a TestClient's worker, a served request in the threadpool;
      * past five threads the pool closes connections it holds, picked by
        `set.pop()` — the schema-holding one among them, at a point decided by
        object addresses, i.e. by every file that ran earlier. That is the
        suite whose answer depended on its file set (`no such table:
        mcp_servers` after six worker threads; `B1180` fixed one way in);
      * the close runs on the thread that connected sixth, against a
        connection another thread may be executing on: eight workers
        connecting at once segfaulted CPython in eight runs of ten.

    One connection for the process is SQLAlchemy's own answer for this case,
    so `:memory:` is one database for every thread, and nothing closes it. A
    file-backed URL, and anything that is not SQLite, keeps its default pool.

    `B2195`: one connection is still one connection, and on Python 3.13 and
    3.14 eight threads reading the schema through it at once interleave on its
    cursor and raise `IndexError` inside SQLAlchemy's row (3.11 happened to
    pass). Where SQLite can share a named in-memory database between
    connections, `_engine_target` does that instead and this pool is not used.
    """
    return {"poolclass": StaticPool} if _in_memory_sqlite(url) else {}


# `B2195`. SQLite's `memdb` VFS shares an in-memory database between every
# connection in the process that opens it by the same name starting with `/`
# (SQLite 3.36), with ordinary locking, so the busy wait below applies, unlike
# `cache=shared`, which SQLite discourages and which answers a lock with
# SQLITE_LOCKED at once. The database lives while one connection is open, so
# `_MEMORY_ANCHOR` holds one for the life of the process.
_MEMDB_SINCE = (3, 36, 0)
_MEMORY_ANCHOR = None


def _private_memory_sqlite(url: str) -> bool:
    """`:memory:`, `sqlite://` or `file::memory:` — an in-memory database
    nobody named, so nothing else can expect to reach it by its URL."""
    try:
        parsed = make_url(url)
    except Exception:
        return False
    if parsed.get_backend_name() != "sqlite" or _sqlite_db_path(parsed) is not None:
        return False
    db_path = str(parsed.database or "")
    return db_path in ("", ":memory:") or db_path.lower().startswith("file::memory:")


def _engine_target(url: str, sqlite_version=None) -> tuple[str, dict]:
    """`(url, pool arguments)` for `create_engine`.

    A private in-memory SQLite database becomes a named `memdb` one with
    SQLAlchemy's default pool, so each thread works on a connection of its
    own and all of them see one database. Older SQLite keeps the one shared
    connection (`_pool_for`). Every other URL is returned as it came.
    """
    version = sqlite_version or sqlite3.sqlite_version_info
    if _private_memory_sqlite(url) and tuple(version) >= _MEMDB_SINCE:
        name = f"pantheon-memory-{os.getpid()}-{uuid.uuid4().hex}"
        return f"sqlite:///file:/{name}?vfs=memdb&uri=true", {}
    return url, _pool_for(url)


def _in_memory_sqlite(url: str) -> bool:
    """A SQLite URL with no file behind it: `:memory:`, `sqlite://`, or a
    `mode=memory` URI. Such a database cannot be handed to a second process —
    the child opens its own, empty one (`B1085`)."""
    try:
        parsed = make_url(url)
    except Exception:
        return False
    return parsed.get_backend_name() == "sqlite" and _sqlite_db_path(parsed) is None


# Create engine
_ENGINE_URL, _ENGINE_POOL = _engine_target(DATABASE_URL)
engine = create_engine(
    _ENGINE_URL,
    connect_args={"check_same_thread": False} if "sqlite" in DATABASE_URL else {},
    **_ENGINE_POOL,
)
if _ENGINE_URL != DATABASE_URL:
    # `B2195`: the named in-memory database lives as long as this connection.
    _MEMORY_ANCHOR = engine.raw_connection()

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


# Listening on the Engine class ensures this listener fires for all Engine
# instances created within the process, not just the primary application engine.
# The isinstance(sqlite3.Connection) check ensures that this PRAGMA foreign_keys=ON
# configuration remains a no-op when using non-SQLite database backends.
@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
        _use_write_ahead_log(dbapi_connection)


# ========= `P23-07` (`PERF-M-2`): WAL, and a wait the event loop can afford =========
#
# Measured on `32df791` against the seeded showcase install
# (`/tmp/scratch-fx-ops/lock_probe.py`, after the perf audit's probe): a second
# connection held a write lock for 6 s; `POST /api/email/accounts`, an
# `async def` handler, answered a bare 500 after **5,074 ms**, and
# `GET /api/auth/status`, which touches no database at all, took **4,773 ms**.
# Two causes, one fix each:
#
#   * The rollback journal (`journal_mode=delete`). Under it a writer that is
#     committing locks every reader out. In WAL a reader reads the last commit
#     while one writer writes; only writers queue for each other.
#   * pysqlite's default 5 s busy timeout, spent ON THE EVENT LOOP. 141
#     `async def` route handlers open `SessionLocal()` inline (counted on
#     `32df791` by `/tmp/scratch-fx-ops/count_async_db.py`: own body, not a
#     nested def), and SQLite's busy wait is a blocking sleep — so one waiting
#     writer was a wait for every request, every stream and every poll. Moving
#     that work off the loop is part 2 (filed); this bounds what it costs now.
#
# So the wait is chosen per thread, at checkout. Off the loop — sync handlers in
# the threadpool, `asyncio.to_thread`, scripts — a writer waits its turn exactly
# as long as it always did. On the loop it waits half a second and then raises
# "database is locked", which `install_database_busy_answer` turns into a 503
# with a sentence: the half second is everybody's, the 5 s was everybody's too.
DEFAULT_BUSY_WAIT_MS = 5000      # pysqlite's own default — unchanged off the loop
EVENT_LOOP_BUSY_WAIT_MS = 500    # on the loop: the stall every request shares

# `init_db` runs at import, and `uvicorn app:app` — how Docker and the Windows
# launcher start this — imports the app INSIDE its running loop. Startup is the
# one time a loop-thread wait blocks nobody, and a migration refused for a lock
# is skipped until the next boot (the audit saw two skipped that way), so a
# caller may ask for the patient wait explicitly.
from contextvars import ContextVar  # noqa: E402

_BUSY_WAIT_OVERRIDE_MS: ContextVar[Optional[int]] = ContextVar(
    "sqlite_busy_wait_override_ms", default=None)

# Journal modes an operator may choose. `wal` is the default; the others are
# SQLite's rollback journals, for a data directory on a filesystem that cannot
# share WAL's memory-mapped index (a network share — SQLite's own documentation
# says WAL "does not work over a network filesystem"). `memory` and `off` are
# not offered: both lose the database on a crash.
_JOURNAL_MODES = ("wal", "delete", "truncate", "persist")
_JOURNAL_MODE_REPORTED = False

# ── `B1231`: a data directory that cannot hold a write-ahead log ──
#
# WAL keeps its index in a memory-mapped `-shm` file beside the database, and
# a filesystem that cannot share that mapping cannot run WAL. Docker Desktop
# on Windows and macOS bind-mounts `./data` from a host file share, and SQLite's
# own documentation says WAL "does not work over a network filesystem". The
# trouble is WHEN it says so: `PRAGMA journal_mode=wal` only rewrites two bytes
# of the header and answers `wal`; the shared memory is first opened by the
# next statement. Measured here with a directory standing where `app.db-shm`
# belongs (a `-shm` SQLite can open read-only and never write): the pragma
# answered `wal`, a read worked, and every write after it failed "attempt to
# write a readonly database" — and on that connection there was no way back,
# because leaving WAL needs the index it could not write.
#
# So the question is asked once per database file per process, on throwaway
# connections, before the pooled connection touches the file: switch, then
# open the index and take its write lock (`BEGIN IMMEDIATE`, nothing written).
# Anything but `wal` from the switch, or any error from the probe that is not
# a lock, means the directory cannot hold one: the file goes back to the mode
# it had (a file already in WAL goes to `delete`, through a connection in
# exclusive locking mode — SQLite then keeps the index in that connection's
# own memory, so it can leave WAL without the shared file), the warning names
# `PANTHEON_SQLITE_JOURNAL_MODE`, and the process keeps running on the
# rollback journal it ran on before `P23-07`.
_JOURNAL_SETTLED: dict = {}
_WAL_REFUSAL_REPORTED = False


def chosen_journal_mode() -> str:
    """The journal mode this process asks SQLite for (`PANTHEON_SQLITE_JOURNAL_MODE`)."""
    raw = (os.getenv("PANTHEON_SQLITE_JOURNAL_MODE") or "wal").strip().lower()
    return raw if raw in _JOURNAL_MODES else "wal"


def _main_database_file(dbapi_connection) -> Optional[str]:
    """The file behind a connection's `main` database, or None when it has none.

    `PRAGMA database_list` reads no page of the database (measured: on a file
    in WAL it creates neither `-wal` nor `-shm`), so asking it leaves the
    connection exactly as untouched as it was.
    """
    try:
        rows = dbapi_connection.execute("PRAGMA database_list").fetchall()
    except Exception:
        return None
    for row in rows:
        if len(row) >= 3 and row[1] == "main":
            return str(row[2] or "") or None
    return None


def _open_for_journal_check(path: str):
    """A throwaway connection to `path` for the WAL question (`B1231`).

    Its own function so a test can hand it SQLite's no-shared-memory VFS or a
    connection that fails the way a host share does, and so nothing it does
    ever happens on a connection the pool keeps.
    """
    return sqlite3.connect(path, timeout=0.25, isolation_level=None,
                           check_same_thread=False)


def _leave_write_ahead_log(path: str, mode: str) -> None:
    """Put `path` back in `mode` without the shared index WAL could not use.

    `locking_mode=EXCLUSIVE` before the first read is the one way SQLite opens
    a WAL database without the `-shm` mapping; measured with a broken `-shm`,
    the same switch on an ordinary connection answered SQLITE_READONLY and the
    header stayed WAL. Closing the connection gives the lock back.
    """
    conn = _open_for_journal_check(path)
    try:
        conn.execute("PRAGMA busy_timeout=1000")
        conn.execute("PRAGMA locking_mode=EXCLUSIVE")
        conn.execute(f"PRAGMA journal_mode={mode}").fetchone()
    finally:
        conn.close()


def _settle_write_ahead_log(path: str) -> Optional[str]:
    """Can the directory holding `path` keep a write-ahead log? (`B1231`)

    Returns `"wal"`, the rollback mode this process uses for the file instead,
    or None when another connection held the lock and the question could not be
    asked — the next connection asks again.
    """
    global _WAL_REFUSAL_REPORTED
    try:
        probe = _open_for_journal_check(path)
    except Exception:
        return None  # the pooled connection opened it; it will say what is wrong
    previous = None
    reason = ""
    try:
        previous = str(probe.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        got = previous
        if previous != "wal":
            got = str(probe.execute("PRAGMA journal_mode=wal").fetchone()[0]).lower()
        if got == "wal":
            # The index is opened and write-locked here, not by the pragma.
            probe.execute("BEGIN IMMEDIATE")
            probe.execute("ROLLBACK")
            return "wal"
        reason = f"SQLite answered journal_mode={got}"
    except sqlite3.Error as exc:
        if is_database_locked(exc):
            return None
        reason = str(exc)
    finally:
        try:
            probe.close()
        except Exception:
            # A throwaway connection that will not close holds nothing anyone
            # reads; the answer above is what this function is for.
            pass
    fallback = previous if previous in _JOURNAL_MODES and previous != "wal" else "delete"
    try:
        _leave_write_ahead_log(path, fallback)
    except Exception as exc:  # said below; the pooled connection works in what the file has
        reason = f"{reason}; leaving WAL: {exc}"
    if not _WAL_REFUSAL_REPORTED:
        logger.warning(
            "SQLite cannot keep a write-ahead log beside %s (%s), so it uses "
            "journal_mode=%s. A data directory on a host share (Docker Desktop on "
            "Windows or macOS) does this. Set PANTHEON_SQLITE_JOURNAL_MODE=%s to "
            "skip this check.", path, reason, fallback, fallback)
        _WAL_REFUSAL_REPORTED = True
    return fallback


def _use_write_ahead_log(dbapi_connection) -> None:
    """Put a file-backed SQLite database in the chosen journal mode.

    The mode is a property of the FILE once it is `wal`, so after the first
    connection this is a read that answers at once. Switching needs a moment
    alone with the file, so it is tried with a short wait and never raised:
    a connection that cannot switch works in the mode the file already has,
    and the next connection tries again. Said once per process, whichever way
    it went.

    `B1231`: whether the directory can hold a WAL at all is settled first, once
    per file, by `_settle_write_ahead_log` on connections of its own.
    """
    global _JOURNAL_MODE_REPORTED
    path = _main_database_file(dbapi_connection)
    if not path:
        return  # `:memory:`, `mode=memory` and temporary databases: nothing on disk to journal
    want = chosen_journal_mode()
    if want == "wal":
        settled = _JOURNAL_SETTLED.get(path)
        if settled is None:
            settled = _settle_write_ahead_log(path)
            if settled is not None:
                _JOURNAL_SETTLED[path] = settled
        # Unsettled (the file was busy): keep whatever mode the file has.
        want = settled
    try:
        current = str(dbapi_connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    except Exception:
        return
    if current == "memory":
        return  # `:memory:` and `mode=memory` URIs: nothing on disk to journal
    got = current
    if want and current != want:
        try:
            dbapi_connection.execute("PRAGMA busy_timeout=250")
            got = str(dbapi_connection.execute(f"PRAGMA journal_mode={want}").fetchone()[0]).lower()
        except Exception as exc:  # locked by another process; next connection retries
            if not _JOURNAL_MODE_REPORTED:
                logger.warning("SQLite journal mode stays %r for now (asked for %r): %s",
                               current, want, exc)
                _JOURNAL_MODE_REPORTED = True
            got = current
    if got == "wal":
        # In WAL, NORMAL cannot corrupt the database; a power cut may lose the
        # last commits, not the file — the trade every WAL deployment makes.
        dbapi_connection.execute("PRAGMA synchronous=NORMAL")
    if not _JOURNAL_MODE_REPORTED:
        logger.info("SQLite journal mode: %s", got)
        _JOURNAL_MODE_REPORTED = True


def busy_wait_ms_here() -> int:
    """How long a SQLite statement run from THIS thread may wait for a lock."""
    override = _BUSY_WAIT_OVERRIDE_MS.get()
    if override is not None:
        return int(override)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return DEFAULT_BUSY_WAIT_MS
    return EVENT_LOOP_BUSY_WAIT_MS


class patient_database_waits:
    """`with patient_database_waits():` — the off-loop wait, even on the loop.

    For startup work that nobody is waiting behind (`init_db`). Not for a
    request: a request that needs the long wait belongs off the loop.
    """

    def __enter__(self):
        self._token = _BUSY_WAIT_OVERRIDE_MS.set(DEFAULT_BUSY_WAIT_MS)
        return self

    def __exit__(self, *exc):
        _BUSY_WAIT_OVERRIDE_MS.reset(self._token)
        return False


@event.listens_for(Pool, "checkout")
def _bound_the_busy_wait(dbapi_connection, connection_record, connection_proxy):
    """Set the connection's busy timeout for the thread checking it out.

    A pooled connection moves between the loop and the threadpool, so the
    value is checked at every checkout and written only when it changes — the
    common case is a dictionary read.
    """
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    ms = busy_wait_ms_here()
    if connection_record.info.get("busy_wait_ms") != ms:
        dbapi_connection.execute(f"PRAGMA busy_timeout={int(ms)}")
        connection_record.info["busy_wait_ms"] = ms


DATABASE_BUSY_DETAIL = "Pantheon is busy saving something else. Try again in a moment."


def is_database_locked(exc: BaseException) -> bool:
    """True for SQLite's two lock refusals, raw or wrapped by SQLAlchemy."""
    text = str(getattr(exc, "orig", None) or exc).lower()
    return "database is locked" in text or "database table is locked" in text


def install_database_busy_answer(app) -> None:
    """Answer a lock refusal with a 503 and one sentence, not a bare 500.

    Any other `OperationalError` is re-raised and reaches the server-error
    handler exactly as before.
    """
    from sqlalchemy.exc import OperationalError as SAOperationalError
    from starlette.responses import JSONResponse

    async def _answer(request, exc):
        if not is_database_locked(exc):
            raise exc
        logger.warning("database busy: %s %s answered 503", request.method, request.url.path)
        return JSONResponse({"detail": DATABASE_BUSY_DETAIL}, status_code=503,
                            headers={"Retry-After": "1"})

    app.add_exception_handler(SAOperationalError, _answer)
    app.add_exception_handler(sqlite3.OperationalError, _answer)


class EncryptedText(TypeDecorator):
    """Text column transparently encrypted at rest via src.secret_storage.

    Writes are Fernet-encrypted (`enc:` prefix); reads decrypt back to
    plaintext, so all consumers use the column normally. Legacy plaintext
    rows pass through unchanged until their next write (a startup migration
    encrypts them). Protects the SQLite file at rest (stolen backup / leaked
    image), not a live process that can read the key.
    """
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        from src.secret_storage import encrypt
        return encrypt(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        from src.secret_storage import decrypt
        return decrypt(value)


class EncryptedJSON(EncryptedText):
    """`B2955`. A JSON object sealed as `EncryptedText` seals a string, so a key
    rotation and the "is everything sealed" checks cover it with the rest. An
    empty one holds no secret and is kept as it is."""
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if not value:
            return None if value is None else "{}"
        return super().process_bind_param(json.dumps(value), dialect)

    def process_result_value(self, value, dialect):
        opened = super().process_result_value(value, dialect)
        try:
            return opened if opened is None else json.loads(opened)
        except ValueError:
            return {}   # a key that is not here opens nothing; the endpoint's own is asked again


class Session(TimestampMixin, Base):
    """
    SQLAlchemy model for Session table.
    Represents a chat session with its configuration and metadata.
    """
    __tablename__ = "sessions"
    
    # Primary key
    id = Column(String, primary_key=True, index=True)
    
    # Session metadata
    name = Column(String, nullable=False)
    endpoint_url = Column(String, nullable=False)
    model = Column(String, nullable=False)
    owner = Column(String, nullable=True, index=True)  # username; null = legacy/shared
    owner_id = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    
    # Configuration flags
    rag = Column(Boolean, default=False)
    archived = Column(Boolean, default=False)

    # Organization
    folder = Column(String, nullable=True, default=None)
    
    # Headers stored as JSON
    # The provider's key goes with the model the chat is on (`B2955`: sealed).
    headers = Column("headers_sealed", EncryptedJSON, default=dict)
    # Where it stood before, always empty now. It stays because an older
    # Pantheon started on this database reads it: such a chat asks for its model
    # again, where a sealed value there would keep every chat from opening.
    headers_in_plain = Column("headers", JSON, default=dict)
    
    # Timestamps are provided by TimestampMixin
    last_accessed = Column(DateTime, default=func.now(), onupdate=func.now())
    # Timestamp of the last actual MESSAGE in this session. Set explicitly
    # only when a message is persisted (NOT onupdate) — so it's a clean
    # "last conversation" signal, immune to renames / model swaps / merely
    # opening the chat (all of which bump updated_at and last_accessed).
    # The "Last active" sort uses this.
    last_message_at = Column(DateTime, nullable=True, default=None)
    
    
    # Indexes - optimized composites
    __table_args__ = (
        Index('ix_sessions_active', 'archived', 'last_accessed'),
        Index('ix_sessions_search', 'name', 'archived'),
    )
    
    # Properties
    is_important = Column(Boolean, default=False)
    message_count = Column(Integer, default=0)
    total_input_tokens = Column(Integer, default=0)
    total_output_tokens = Column(Integer, default=0)
    mode = Column(String, nullable=True)  # 'agent', 'chat', or 'research'
    # `D-2026-10-09-01` §2. This chat's approval mode — 'manual' or 'auto'
    # (`src/approval_mode.ApprovalMode`). NULL is the install default, which is
    # Manual approve, and that is what makes the scope right by construction: a
    # new chat is a new row with no value here, so Auto is never inherited from
    # another chat and never what a chat starts at.
    approval_mode = Column(String, nullable=True)
    crew_member_id = Column(String, nullable=True)  # links to crew_members.id
    # `B2954`. The Apollo space the chat was held in, kept when the space starts
    # a new conversation and when the chat is forked. NULL: none, or the top layer.
    apollo_space_id = Column(String, nullable=True, index=True)
    # `B2411`. The chat's sensitivity labels as one canonical key, sorted and
    # joined with "+" (`health`, `financial+health`); NULL is an unlabeled
    # chat. A cache of `session_labels`, written in the same transaction.
    label_set = Column(String, nullable=True, index=True)
    # True while the chat's messages are stored sealed (`src/label_crypto.py`).
    sealed = Column(Boolean, nullable=False, default=False, server_default=false())
    # `B2427`. Where the chat's messages are: the label set of the compartment
    # holding them (`core/label_stores.py`), or NULL for this database.
    compartment = Column(String, nullable=True)

    # Relationship to chat messages
    messages = relationship("ChatMessage", back_populates="session", cascade="all, delete-orphan")
    
    @property
    def is_active(self):
        """Check if session is active (not archived)"""
        return not self.archived
    
    def to_dict(self):
        """Convert session to dictionary for JSON serialization"""
        return {
            'id': self.id,
            'name': self.name,
            'model': self.model,
            'endpoint_url': self.endpoint_url,
            'rag': self.rag,
            'archived': self.archived,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
            'last_accessed': self.last_accessed.isoformat() if self.last_accessed else None,
            'last_message_at': self.last_message_at.isoformat() if self.last_message_at else None,
            'message_count': self.message_count,
            'is_important': self.is_important,
            'folder': self.folder,
            'total_input_tokens': self.total_input_tokens or 0,
            'total_output_tokens': self.total_output_tokens or 0,
            'crew_member_id': self.crew_member_id,
        }

class ChatMessage(Base):
    """
    SQLAlchemy model for ChatMessage table.
    Represents individual chat messages within a session.
    """
    __tablename__ = "chat_messages"
    
    # Primary key - using String to support UUIDs
    id = Column(String, primary_key=True, index=True)
    
    # Foreign key to Session
    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    
    # Message content
    role = Column(String, nullable=False)
    content = Column(Text, nullable=False)
    meta_data = Column("metadata", Text, nullable=True)  # JSON string for metrics etc.
    # `B2411`. True when ``content`` and ``metadata`` hold AES-GCM ciphertext
    # (a labeled chat's message). Sealing and opening happen in one place, the
    # mapper events in `src/label_crypto.py`, so every reader that loads the row
    # gets plain text and a raw read of the file finds none.
    # The server default lets a row written without the ORM read as plain.
    sealed = Column(Boolean, nullable=False, default=False, server_default=false())
    # `B2562`. The account that sent this message, in a chat with participants
    # (`src/chat_participants.py`). NULL is the chat owner's, as every message
    # was before; kept when the account is erased, which reads as "Former
    # member".
    author_id = Column(String(36), nullable=True, index=True)

    # Timestamp
    timestamp = Column(DateTime, default=utcnow_naive)
    
    # Relationship to Session
    session = relationship("Session", back_populates="messages")
    
    # Indexes - optimized composite
    __table_args__ = (
        Index('ix_messages_session_time', 'session_id', 'timestamp'),  # Composite for efficient message retrieval
    )

class ChatTag(Base):
    """A tag on one chat (`B2405`).

    Tags group a person's chats in the sidebar and, from the next phase on,
    scope what memory recall reads. A tag belongs to one chat and its owner;
    the same word on two chats is two rows with one ``slug``. ``source`` says
    who added it: ``user`` or ``model``. A tag the person set is ``pinned``,
    and the model's tag pass never touches a pinned tag. Deleting the chat
    deletes its tags (the foreign key cascades, and ``delete_session`` removes
    them itself as well).
    """
    __tablename__ = "chat_tags"

    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    owner = Column(String, nullable=True, index=True)
    slug = Column(String, nullable=False)
    display = Column(String, nullable=False)
    source = Column(String, nullable=False, default="user")
    pinned = Column(Boolean, nullable=False, default=True)
    # `B2412`. On a labeled chat the tag's words are sealed here, ``display``
    # is left empty and ``slug`` is a keyed hash, so the database holds no
    # word of it (`src/chat_tags.py`).
    sealed_display = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow_naive)

    __table_args__ = (
        UniqueConstraint("session_id", "slug", name="uq_chat_tags_session_slug"),
        Index("ix_chat_tags_owner_slug", "owner", "slug"),
    )


class ChatTagEvent(Base):
    """One change to a chat's tags: the chat's tag history (`B2405`).

    ``session_id`` is a plain column rather than a foreign key, so a dropped
    tag's history stays. The rows go when the chat is deleted.
    ``actor`` is ``user`` or ``model:<model id>``.
    """
    __tablename__ = "chat_tag_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String, nullable=False, index=True)
    owner = Column(String, nullable=True, index=True)
    action = Column(String, nullable=False)          # add | rename | drop | pin | unpin | refuse (`B2406`)
    old_slug = Column(String, nullable=True)
    new_slug = Column(String, nullable=True)
    actor = Column(String, nullable=False, default="user")
    reason = Column(Text, nullable=True)
    # `B2412`. On a labeled chat: the change's words and the model's reason,
    # sealed together; the slug columns then hold keyed hashes.
    sealed_detail = Column(Text, nullable=True)
    ts = Column(DateTime, default=utcnow_naive, index=True)


class SensitivityLabel(Base):
    """One sensitivity label in the admin's catalog (`B2411`).

    Every label offers the same controls (plan decision 11): who it may be
    sent to (``cloud_policy``), where its key comes from (``key_mode`` and
    ``kek_ref``, a path or ``env:NAME``, never the key itself), whether it
    lives apart (``isolation``, ``store_ref``), label-private memory, export,
    how long its chats are kept and held, and how long its audit is kept. The
    five seeded labels are only where each starts. ``level`` orders labels for
    display; it never decides anything.
    """
    __tablename__ = "sensitivity_labels"

    key = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    level = Column(Integer, nullable=False, default=2)
    color_token = Column(String, nullable=True)
    cloud_policy = Column(String, nullable=False, default="allow")      # allow | baa_only | local_only
    key_mode = Column(String, nullable=False, default="simple")         # simple | strict
    kek_ref = Column(String, nullable=True)
    kek_fingerprint = Column(String, nullable=True)
    isolation = Column(String, nullable=False, default="standard")      # standard | airgap
    store_ref = Column(String, nullable=True)
    label_memory = Column(Boolean, nullable=False, default=False)
    export_allowed = Column(Boolean, nullable=False, default=True)
    retention_days = Column(Integer, nullable=True)
    hold_min_days = Column(Integer, nullable=True)
    audit_retention_days = Column(Integer, nullable=False, default=2190)
    enabled = Column(Boolean, nullable=False, default=True)
    builtin = Column(Boolean, nullable=False, default=False)
    #: `B2424`. When an admin confirmed holding a recovery copy of a strict
    #: label's key, for the fingerprint pinned in ``kek_fingerprint``. A
    #: strict label stays off until it is set.
    recovery_confirmed_at = Column(DateTime, nullable=True)
    #: `B2425`. When the key health check found a strict label's key missing,
    #: or not the one its data was sealed with. While set, chats holding the
    #: label list but refuse sends and reads, and their purges wait.
    key_locked_at = Column(DateTime, nullable=True)


class SessionLabel(Base):
    """One label on one chat: the source of truth for a chat's labels
    (`B2411`). ``set_by`` is ``user``, ``model:<model id>`` or ``admin``."""
    __tablename__ = "session_labels"

    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True)
    label = Column(String, primary_key=True)
    set_by = Column(String, nullable=False, default="user")
    set_at = Column(DateTime, default=utcnow_naive)


class ChatDisclosure(Base):
    """`B2416`. The owner of a labeled chat read the notice naming a cloud
    provider for it: one row per chat and provider. Until it exists, a turn
    in that chat that would reach the provider is stopped before anything
    leaves and the composer shows the notice. ``baa_on_file`` is what the
    notice said at the time."""
    __tablename__ = "chat_disclosures"

    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True)
    provider = Column(String, primary_key=True)
    owner = Column(String, nullable=True, index=True)
    provider_label = Column(String, nullable=True)
    endpoint_id = Column(String, nullable=True)
    baa_on_file = Column(Boolean, nullable=False, default=False, server_default=false())
    acknowledged_at = Column(DateTime, default=utcnow_naive)


class ChatSnapshot(Base):
    """`B2561`. A read-only copy of a chat as it was when its owner shared it
    (team collaboration plan, phase 7). The words are copied, so a message
    sent, edited or deleted later is not in it. Shared by grants of kind
    ``snapshot`` (`src/access.py`); erased with its owner's account, and
    withdrawn with its chat or when the chat takes a label."""
    __tablename__ = "chat_snapshots"

    id = Column(String, primary_key=True)
    session_id = Column(String, nullable=False, index=True)
    owner_id = Column(String(36), nullable=False, index=True)
    title = Column(String, nullable=False, default="")
    entries = Column(Text, nullable=False, default="[]")
    message_count = Column(Integer, nullable=False, default=0)
    taken_at = Column(DateTime, default=utcnow_naive, nullable=False)


class LabelKey(Base):
    """A person's key for one label, stored wrapped by that label's
    key-encryption key (`B2411`). ``kek_id`` names which key wrapped it
    (``simple:g<generation>`` or ``strict:<fingerprint>``), so a rotation
    can find what it still has to rewrap."""
    __tablename__ = "label_keys"

    owner = Column(String, primary_key=True)
    label = Column(String, primary_key=True)
    wrapped_key = Column(Text, nullable=False)
    kek_id = Column(String, nullable=False)
    created_at = Column(DateTime, default=utcnow_naive)
    rotated_at = Column(DateTime, nullable=True)


class ChatParticipantKey(Base):
    """`B2563`. A labeled chat's data key, wrapped for one person its owner
    brought into it: by each of that person's own label keys in turn, as
    `ChatDataKey` is by the owner's (team collaboration plan, phase 7). They
    read and write the chat through this copy alone, so taking them out of
    the chat deletes it, and shredding the chat deletes every copy with its
    own key. ``label_set`` is the set it was wrapped for; a copy made for
    another set does not open."""
    __tablename__ = "chat_participant_keys"

    session_id = Column(String, primary_key=True)
    account_id = Column(String(36), primary_key=True)
    label_set = Column(String, nullable=False)
    wrapped_key = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow_naive)


class ChatParticipantDisclosure(Base):
    """`B2563`. Someone the owner of a labeled chat brought into it read the
    notice naming a cloud provider for it: one row per chat, provider and
    person (`ChatDisclosure` is the owner's). Each person is told for
    themselves before a turn of theirs reaches that provider."""
    __tablename__ = "chat_participant_disclosures"

    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True)
    provider = Column(String, primary_key=True)
    account_id = Column(String(36), primary_key=True)
    provider_label = Column(String, nullable=True)
    endpoint_id = Column(String, nullable=True)
    baa_on_file = Column(Boolean, nullable=False, default=False, server_default=false())
    acknowledged_at = Column(DateTime, default=utcnow_naive)


class ChatDataKey(Base):
    """One labeled chat's data key, wrapped by each of its label keys in turn
    (`B2411`). ``session_id`` is a plain column, so deleting this row is a
    crypto-shred that outlives the chat row: every copy of the chat's
    messages, backups included, stops opening."""
    __tablename__ = "chat_data_keys"

    session_id = Column(String, primary_key=True)
    owner = Column(String, nullable=True, index=True)
    label_set = Column(String, nullable=False)
    wrapped_key = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow_naive)


class LabelQuarantine(Base):
    """`B2421`. A memory a chat produced before it was labeled, set aside
    when the label was raised: out of the shared store, sealed with the
    chat's key, for its owner to review or delete. Nothing puts it back into
    shared memory, even when the label is taken off again."""
    __tablename__ = "label_quarantine"

    id = Column(String, primary_key=True)
    session_id = Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    owner = Column(String, nullable=True, index=True)
    label_set = Column(String, nullable=False)
    sealed_entry = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow_naive)


class LabelCompartment(Base):
    """`B2427`. A compartment: the separate store of one air-gapped label set
    (`core/label_stores.py`). The main database has a row per compartment,
    and each compartment holds its own row, where the label audit chain's
    head is written nightly so a rewrite of the main audit shows up."""
    __tablename__ = "label_compartments"

    id = Column(String, primary_key=True)            # the canonical label set
    location = Column(String, nullable=False)        # the database URL it lives at
    schema_version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=utcnow_naive)
    last_backup_at = Column(DateTime, nullable=True)
    last_backup_path = Column(String, nullable=True)
    last_restore_check_at = Column(DateTime, nullable=True)
    last_restore_ok = Column(Boolean, nullable=True)
    last_restore_detail = Column(String, nullable=True)
    chain_head = Column(String, nullable=True)
    chain_head_at = Column(DateTime, nullable=True)


class LabelMemory(Base):
    """`B2428`. A label-private memory: a line a labeled chat kept for chats
    that hold every one of its labels (the clearance rule, plan decision 12).
    It carries the full label set of the chat that wrote it, is sealed with
    its owner's key for that set (``key_id`` names it in `chat_data_keys`),
    and lives in that set's compartment when the set is air-gapped, else
    here. ``session_id`` is plain, so it outlives the chat."""
    __tablename__ = "label_memories"

    id = Column(String, primary_key=True)
    owner = Column(String, nullable=True, index=True)
    label_set = Column(String, nullable=False, index=True)
    session_id = Column(String, nullable=True, index=True)
    key_id = Column(String, nullable=True)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow_naive)


class Document(TimestampMixin, Base):
    """Living document that the AI can create and edit in-place."""
    __tablename__ = "documents"

    id              = Column(String, primary_key=True, index=True)
    session_id      = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    title           = Column(String, nullable=False, default="Untitled")
    language        = Column(String, nullable=True)          # "python", "markdown", "text", etc.
    current_content = Column(Text, nullable=False, default="")
    version_count   = Column(Integer, default=1)
    is_active       = Column(Boolean, default=True)
    # Soft-archive: hidden from the Library's Documents list/search/Tidy until
    # restored. Distinct from is_active (which tracks "open in a session").
    archived        = Column(Boolean, default=False)
    # `P21-01`. The folder this document is filed in, as a path —
    # "Clients/Acme" — or NULL for Unfiled. The same idea as `sessions.folder`
    # (`Law 14`), extended to nest: a chat folder is one name, a document folder
    # is names joined by "/". `DocumentFolder` below is what lets an empty one
    # exist; this column is still where a document says where it lives, so a
    # library query and a search can read it without a join.
    folder          = Column(String, nullable=True, index=True)
    # Owner of this document. Documents used to derive ownership from their
    # linked chat session, but a session can be deleted (session_id → NULL via
    # SET NULL), orphaning the doc and making it vanish from the owner's
    # Library + search. Owning the row directly is robust against that.
    owner           = Column(String, nullable=True, index=True)
    owner_id        = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    # `B2558`. The page: paper, margins, header and footer, page numbers, as
    # JSON (`src/page_layout.py`). NULL is the locale's paper and nothing else.
    layout          = Column(Text, nullable=True)
    # `B2559`. The template (and its version) a document was made from, and
    # the parts of the page that template locks (`["header", "footer",
    # "layout"]`, JSON), which its page setup then keeps.
    template_id      = Column(String, nullable=True)
    template_version = Column(Integer, nullable=True)
    locked_parts     = Column(Text, nullable=True)
    tidy_verdict    = Column(String, nullable=True)        # "keep", "junk", or None (not yet reviewed)
    # Provenance: if this document was created by opening an email attachment,
    # these point back to the source email so the "Sign and reply" flow can
    # thread a response on the original conversation.
    source_email_uid         = Column(String, nullable=True)
    source_email_folder      = Column(String, nullable=True)
    source_email_account_id  = Column(String, nullable=True)
    source_email_message_id  = Column(String, nullable=True, index=True)
    # `P21-03`. The name of the file this document was made from, as the person
    # named it — `Q3 Board Pack – final (v2).pdf`, extension and all, without
    # the folder it came from. The title drops the extension
    # (`src/file_names.document_title` argues why); this keeps it. NULL for a
    # document nobody uploaded, and for every document from before the column
    # existed (`_migrate_add_document_source_name_column`).
    source_name              = Column(String, nullable=True)
    # `B1325`. How this document's text was made — `authored_here` (typed in
    # this editor), `imported` (a file's text) or `derived` (the agent, a chat
    # saved to documents, a reply quoting an email). It picks the envelope the
    # open document reaches the model in (`src/document_provenance.py`): only
    # `authored_here` is the person's own material. NULL — every document from
    # before the column — is read as `imported`, the safe side.
    provenance               = Column(String, nullable=True)

    session  = relationship("Session", backref=backref("documents", cascade="save-update, merge"))
    versions = relationship("DocumentVersion", back_populates="document",
                           cascade="all, delete-orphan", order_by="DocumentVersion.version_number")


class DocumentVersion(Base):
    """Immutable snapshot of a document at a point in time."""
    __tablename__ = "document_versions"

    id             = Column(String, primary_key=True, index=True)
    document_id    = Column(String, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    version_number = Column(Integer, nullable=False)
    content        = Column(Text, nullable=False)
    summary        = Column(String, nullable=True)     # Edit description
    source         = Column(String, default="ai")      # "ai" or "user"
    created_at     = Column(DateTime, default=utcnow_naive)
    # `B2557`. Whose save this was, by account id, now that an editor the
    # document is shared with saves it too. NULL on a version from before
    # team collaboration phase 6, which was its owner's.
    author_id      = Column(String(36), nullable=True)

    document = relationship("Document", back_populates="versions")


class DocumentFolder(TimestampMixin, Base):
    """`P21-01` — a document folder that exists whether or not anything is in it.

    Chats keep their folder as a bare string on each row (`sessions.folder`),
    so a chat folder exists exactly while a chat is in it — measured on this
    tree: `getFolderNames()` in `static/js/sessions.js` derives the list from
    the loaded sessions and nothing stores an empty one. Documents keep the
    same string (`documents.folder`) and add this table, because the owner
    asked for folders a person makes first and fills later, and an empty folder
    in the string-only model is a folder that vanishes the moment it is made.

    One row per path per owner, ancestors included: "Clients/Acme" has a row
    for "Clients" too, so removing "Acme" leaves "Clients" standing. A path,
    not a parent id, because the documents carry paths — a rename rewrites the
    rows whose path starts with the old one, in both tables, in one transaction
    (`src/document_folders.py`), and every reader agrees on one spelling.
    """
    __tablename__ = "document_folders"

    id    = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    path  = Column(String, nullable=False)

    __table_args__ = (
        Index("ix_document_folders_owner_path", "owner", "path", unique=True),
    )


class DocumentTemplate(TimestampMixin, Base):
    """`B2485` — a document a person made once to start others from.

    The owner, 2026-12-09: *"a user creates an initial template, and then that
    template can be saved and reused in the future infinitely."* The text is
    the document as written, with `{{Field}}` (or `{{Field|default}}`) where
    each new copy takes its own words; `src/document_templates.py` reads the
    fields and fills them. Its own table, not a flag on `documents`, so no
    library list, search, tidy or agent tool that reads documents has to learn
    to skip it. A new table only, so `init_db`'s `create_all` is the whole
    migration. One name per owner: saving under a name that is taken replaces
    that template, once the person says so.
    """
    __tablename__ = "document_templates"

    id          = Column(String, primary_key=True, index=True)
    owner       = Column(String, nullable=True, index=True)
    owner_id    = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    name        = Column(String, nullable=False)
    description = Column(String, nullable=True)
    language    = Column(String, nullable=True)
    content     = Column(Text, nullable=False, default="")
    use_count   = Column(Integer, nullable=False, default=0)
    layout      = Column(Text, nullable=True)   # `B2558`: the page every copy starts with (src/page_layout.py)
    # `B2559`, team collaboration phase 6b. Who a template is for
    # (`src/template_access.py`): "personal" (its owner's, shared through
    # grants), "group" (owned by `group_id`, no `owner`) or "everyone" (owned
    # by the install, no `owner`). A published copy names the personal
    # original it came from and who published it (an account id, read as
    # "Former member" once that account is gone); it is not erased with them.
    scope           = Column(String(16), nullable=False, default="personal")
    group_id        = Column(String(36), nullable=True, index=True)
    source_id       = Column(String, nullable=True)
    published_by_id = Column(String(36), nullable=True)
    version         = Column(Integer, nullable=False, default=1)
    locked          = Column(Text, nullable=True)        # JSON: parts of the page copies keep
    withdrawn_at    = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_document_templates_owner_name", "owner", "name", unique=True),
    )


class DocumentTemplateVersion(Base):
    """`B2559`. Each saved version of a template, so a document made from
    version 3 can be read against it after version 4. The versions go with
    their template, as when its owner's account is erased. New table:
    `create_all` is its migration."""
    __tablename__ = "document_template_versions"

    id          = Column(String(64), primary_key=True)
    template_id = Column(String, ForeignKey("document_templates.id", ondelete="CASCADE"), nullable=False, index=True)
    version     = Column(Integer, nullable=False)
    name        = Column(String, nullable=False)
    content     = Column(Text, nullable=False, default="")
    layout      = Column(Text, nullable=True)
    locked      = Column(Text, nullable=True)
    saved_by_id = Column(String(36), nullable=True)
    saved_at    = Column(DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (Index("ix_document_template_versions_item", "template_id", "version", unique=True),)


class BrandKit(Base):
    """`B2559`. A group's, or the install's (`group_id` NULL), look for
    letterheads: a name, a logo (an upload, shared with the group or with
    everyone through a grant of kind "file"), colours, fonts and an address
    block (`src/brand_kits.py`). New table: `create_all` is its migration."""
    __tablename__ = "brand_kits"

    id            = Column(String(64), primary_key=True)
    group_id      = Column(String(36), nullable=True, unique=True)
    name          = Column(String(120), nullable=False, default="")
    logo          = Column(String(255), nullable=True)
    logo_owner_id = Column(String(36), nullable=True)
    colors        = Column(Text, nullable=True)
    fonts         = Column(Text, nullable=True)
    address       = Column(Text, nullable=True)
    updated_by_id = Column(String(36), nullable=True)
    updated_at    = Column(DateTime, nullable=False, default=utcnow_naive)


class TemplateCounter(Base):
    """`B2560`. The last number given in each numbered series
    (`{{seq:invoice}}`) of a scope: a person's (`person:<account id>`), a
    group's (`group:<id>`) or the install's (`install`). It only goes up, so a
    number is never given twice or taken back (`src/template_numbers.py`).
    New table: `create_all` is its migration."""
    __tablename__ = "template_counters"

    scope_key  = Column(String(64), primary_key=True)
    series     = Column(String(40), primary_key=True)
    last       = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


class TemplateNumber(Base):
    """`B2560`. Each number a series gave: which, as written (`INV-2026-0042`),
    from which template and version, to whom (an account id, read as "Former
    member" once that account is gone) and when. A number is in it once.
    New table: `create_all` is its migration."""
    __tablename__ = "template_numbers"

    id               = Column(String(64), primary_key=True)
    scope_key        = Column(String(64), nullable=False)
    series           = Column(String(40), nullable=False)
    number           = Column(Integer, nullable=False)
    text             = Column(String(120), nullable=False, default="")
    template_id      = Column(String, nullable=True, index=True)
    template_version = Column(Integer, nullable=True)
    taken_by_id      = Column(String(36), nullable=True, index=True)
    taken_at         = Column(DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (Index("ix_template_numbers_series_number", "scope_key", "series", "number", unique=True),)


class DocumentComment(TimestampMixin, Base):
    """`B2488` — a remark pinned to words in a document.

    The owner, 2026-12-09, on the documents editor: people "legitimately
    write" there, and a writer revising a draft leaves themselves notes on
    parts of it. A comment keeps the words it was made on (`quote`), a few
    words before them (`prefix`) and where they were (`position`, in the
    editor's own UTF-16 count), so it finds its words again after the text
    around them changes; `static/js/mdComments.js` does that finding. Kept
    beside the document, never in its text, so an export, a template or the
    assistant never sees it. Goes with its document (`ondelete="CASCADE"`,
    and the wipes that clear versions clear these).
    """
    __tablename__ = "document_comments"

    id          = Column(String, primary_key=True, index=True)
    document_id = Column(String, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    owner       = Column(String, nullable=True, index=True)
    quote       = Column(Text, nullable=False, default="")
    prefix      = Column(String, nullable=False, default="")
    position    = Column(Integer, nullable=False, default=0)
    body        = Column(Text, nullable=False, default="")
    resolved    = Column(Boolean, nullable=False, default=False)
    # `B2557`. `owner` is the document's owner; `author` is who wrote the
    # comment, by name, as a card comment's is (an erased account's words
    # stay, under "Former member", `src/account_data.py`). A reply names the
    # comment it answers in `reply_to` and has no words of its own to point at.
    author      = Column(String, nullable=True)
    reply_to    = Column(String, nullable=True)


class DocumentPlan(Base):
    """`B1018` — a document reorganisation waiting for its person's answer.

    `src/document_folders.py` held these in a process dict, so a restart forgot
    every waiting plan. For the agent's 30-minute plans `P21-02` judged that
    acceptable; `B1006`'s scheduled Documents Tidy proposal waits seven days
    for a person who may not open Pantheon for most of them, and after a
    restart its Review said *"That tidy is no longer waiting"* and nothing
    re-offered it until five more documents arrived. One row per waiting plan;
    a new table only, so `init_db`'s `create_all` is the whole migration.

    ``steps`` and ``changes`` are the plan as it was shown (JSON lists) — the
    seal `apply_plan` compares against; ``review`` is what a notification shows
    for a plan nobody asked for in a chat (JSON, or NULL for the agent's).
    ``created_at`` is when it was made (the person's answer must come after);
    ``expires_at`` is wall-clock UTC, as a plan now outlives the process.
    """
    __tablename__ = "document_plans"

    id         = Column(String, primary_key=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    session_id = Column(String, nullable=False, index=True)
    steps      = Column(Text, nullable=False, default="[]")
    changes    = Column(Text, nullable=False, default="[]")
    review     = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)
    expires_at = Column(DateTime, nullable=False, index=True)


class GalleryAlbum(TimestampMixin, Base):
    """A photo album/folder."""
    __tablename__ = "gallery_albums"

    id          = Column(String, primary_key=True, index=True)
    name        = Column(String, nullable=False)
    description = Column(Text, default="")
    cover_id    = Column(String, nullable=True)  # GalleryImage.id for cover photo
    owner       = Column(String, nullable=True, index=True)

    images = relationship("GalleryImage", back_populates="album")


class GalleryImage(TimestampMixin, Base):
    """Stores metadata for photos and AI-generated images."""
    __tablename__ = "gallery_images"

    id         = Column(String, primary_key=True, index=True)
    filename   = Column(String, nullable=False, unique=True)
    prompt     = Column(Text, nullable=False, default="")
    caption    = Column(Text, nullable=True, default="")
    model      = Column(String, nullable=True)
    size       = Column(String, nullable=True)
    quality    = Column(String, nullable=True)
    tags       = Column(String, nullable=True, default="")
    ai_tags    = Column(Text, nullable=True, default="")       # AI-generated tags (comma-separated)
    session_id = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)
    album_id   = Column(String, ForeignKey("gallery_albums.id", ondelete="SET NULL"), nullable=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    is_active  = Column(Boolean, default=True)
    favorite   = Column(Boolean, default=False)

    # File integrity
    file_hash  = Column(String(64), nullable=True, index=True)  # SHA-256

    # EXIF / photo metadata
    taken_at       = Column(DateTime, nullable=True, index=True)  # EXIF DateTimeOriginal
    camera_make    = Column(String, nullable=True)
    camera_model   = Column(String, nullable=True)
    gps_lat        = Column(String, nullable=True)  # stored as string for precision
    gps_lng        = Column(String, nullable=True)
    width          = Column(Integer, nullable=True)
    height         = Column(Integer, nullable=True)
    file_size      = Column(Integer, nullable=True)  # bytes

    session = relationship("Session", backref=backref("gallery_images"))
    album   = relationship("GalleryAlbum", back_populates="images")

    __table_args__ = (
        Index('ix_gallery_images_tags', 'tags'),
        Index('ix_gallery_images_model', 'model'),
        Index('ix_gallery_images_active', 'is_active', 'created_at'),
    )


class EmailAccount(TimestampMixin, Base):
    """A configured IMAP/SMTP account. Supports multiple accounts per user —
    exactly one row per owner has is_default=True.

    Security note: imap_password / smtp_password are stored Fernet-encrypted
    via src/secret_storage.py. The key lives at data/.app_key (mode 0o600,
    gitignored). Anyone with read access to that file can decrypt every
    row, so the threat model is "stolen SQLite backup" rather than
    "process compromise". On first start any legacy plaintext rows are
    migrated automatically (see _migrate_encrypt_email_passwords).
    """
    __tablename__ = "email_accounts"

    id             = Column(String, primary_key=True, index=True)
    owner          = Column(String, nullable=True, index=True)
    name           = Column(String, nullable=False)  # Display name: "Work", "Personal", etc.
    is_default     = Column(Boolean, default=False, nullable=False)
    enabled        = Column(Boolean, default=True, nullable=False)

    # IMAP (receiving)
    imap_host      = Column(String, default="")
    imap_port      = Column(Integer, default=993)
    imap_user      = Column(String, default="")
    imap_password  = Column(String, default="")
    imap_starttls  = Column(Boolean, default=True)

    # SMTP (sending)
    smtp_host      = Column(String, default="")
    smtp_port      = Column(Integer, default=465)
    smtp_security  = Column(String, default="ssl")  # ssl | starttls | none
    smtp_user      = Column(String, default="")
    smtp_password  = Column(String, default="")

    from_address   = Column(String, default="")
    display_name   = Column(String, nullable=True)   # "Hriday Ranka" — used in From: header

    # OAuth2 (Google / Google Workspace). Tokens stored encrypted via secret_storage.
    oauth_provider      = Column(String, nullable=True)   # "google" or None
    oauth_access_token  = Column(String, nullable=True)   # encrypted
    oauth_refresh_token = Column(String, nullable=True)   # encrypted
    oauth_token_expiry  = Column(String, nullable=True)   # unix timestamp string

    __table_args__ = (
        Index('ix_email_accounts_owner_default', 'owner', 'is_default'),
    )


class EmailAccountOwnerLock(Base):
    """Durable per-owner mutex for email-account default mutations.

    Row-locking databases serialize mutations by locking this row before they
    inspect or stage EmailAccount changes.  SQLite uses ``BEGIN IMMEDIATE``
    instead, because it ignores ``SELECT ... FOR UPDATE``; keeping the table in
    the shared metadata still makes the non-SQLite path available without a
    separate migration.  The empty key represents the normalized legacy /
    unconfigured scope shared by ``owner IS NULL`` and ``owner = ''`` rows.
    """
    __tablename__ = "email_account_owner_locks"

    owner_key = Column(String, primary_key=True)


_EMAIL_ACCOUNT_DEFAULT_INDEX = "ux_email_accounts_one_default_per_owner"
_EMAIL_ACCOUNT_DEFAULT_INDEX_DDL = {
    "sqlite": (
        f"CREATE UNIQUE INDEX IF NOT EXISTS {_EMAIL_ACCOUNT_DEFAULT_INDEX} "
        "ON email_accounts (COALESCE(owner, '')) WHERE is_default = 1"
    ),
    "postgresql": (
        f"CREATE UNIQUE INDEX IF NOT EXISTS {_EMAIL_ACCOUNT_DEFAULT_INDEX} "
        "ON email_accounts ((COALESCE(owner, ''))) WHERE is_default IS TRUE"
    ),
}


# SQLAlchemy cannot express one portable partial, functional index across the
# two supported database families.  Register dialect-specific DDL so fresh
# databases get the invariant as part of create_all(); the startup migration
# below installs the same index on existing databases after normalizing legacy
# duplicate rows.
for _dialect_name, _index_ddl in _EMAIL_ACCOUNT_DEFAULT_INDEX_DDL.items():
    event.listen(
        EmailAccount.__table__,
        "after_create",
        DDL(_index_ddl).execute_if(dialect=_dialect_name),
    )


def lock_email_account_owner_mutations(db, *owners: str) -> None:
    """Lock normalized email-account owner scopes in canonical order.

    ``NULL`` and the empty string are one legacy/single-user owner partition,
    matching the unique default-account index.  SQLite has only a database
    writer reservation, while row-locking databases use durable mutex rows.
    Sorting all requested owner keys keeps multi-owner operations such as user
    rename from deadlocking with another mutation that requests the same keys
    in the opposite order.
    """
    from sqlalchemy.exc import IntegrityError

    owner_keys = sorted({owner or "" for owner in owners} or {""})
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
        return

    for owner_key in owner_keys:
        lock_row = db.get(
            EmailAccountOwnerLock,
            owner_key,
            with_for_update=True,
        )
        if lock_row is not None:
            continue

        inserted = False
        try:
            with db.begin_nested():
                db.add(EmailAccountOwnerLock(owner_key=owner_key))
                db.flush()
                inserted = True
        except IntegrityError:
            # A competing transaction created the mutex row first.  Once its
            # insert commits, lock that durable row before touching accounts.
            pass

        if not inserted:
            (
                db.query(EmailAccountOwnerLock)
                .filter(EmailAccountOwnerLock.owner_key == owner_key)
                .with_for_update()
                .one()
            )


class ModelEndpoint(TimestampMixin, Base):
    """Admin-configured model endpoints. Models are auto-discovered via /v1/models."""
    __tablename__ = "model_endpoints"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)          # Display label, e.g. "Local vLLM", "OpenRouter"
    base_url = Column(String, nullable=False)      # Base URL, e.g. "http://localhost:8002/v1"
    api_key = Column(EncryptedText, nullable=True)  # Optional provider API key, encrypted at rest
    is_enabled = Column(Boolean, default=True)
    hidden_models = Column(Text, nullable=True)    # JSON list of model IDs that failed probing
    cached_models = Column(Text, nullable=True)    # JSON list of last-known model IDs (avoids probe on list)
    pinned_models = Column(Text, nullable=True)    # JSON list of admin-pinned model IDs (manual, may not appear in /v1/models)
    model_type = Column(String, nullable=True, default="llm")  # "llm" or "image"
    # auto = classify by URL; local = self-hosted server; api/proxy = external
    # OpenAI-compatible API even when reachable through a private/tailnet IP.
    endpoint_kind = Column(String, nullable=True, default="auto")
    # auto = background refresh with TTL/backoff; manual/disabled = cached-first
    # only unless an explicit endpoint probe is requested.
    model_refresh_mode = Column(String, nullable=True, default="auto")
    model_refresh_interval = Column(Integer, nullable=True, default=None)
    model_refresh_timeout = Column(Integer, nullable=True, default=None)
    # Whether models on this endpoint accept OpenAI-style function
    # schemas + emit `tool_calls`. Auto-detected at Forge auto-
    # register time from `--enable-auto-tool-choice` in the serve cmd;
    # can be toggled per-endpoint in the UI. NULL = unknown, falls
    # back to the model-name keyword heuristic in agent_loop.py.
    supports_tools = Column(Boolean, nullable=True, default=None)
    # Per-user ownership. NULL = legacy/shared (visible to every user) — this
    # is the historical default. When non-null, the model picker only shows
    # the endpoint to that user (admins always see everything).
    owner = Column(String, nullable=True, index=True)
    # Optional OAuth/session-backed credential row. Used by subscription-backed
    # providers that need refresh tokens instead of a static API key.
    provider_auth_id = Column(String, nullable=True, index=True)
    # `B1928`: the Forge serve (its tmux session id) that registered or last
    # reused this row. A serve's crash watchdog and scheduled stop delete only
    # a row their own serve still owns. NULL = registered before this column,
    # or added by hand: never deleted automatically.
    cookbook_serve_session_id = Column(String, nullable=True)
    # `B2101`: the name the Forge last gave this row. A launch renames the row
    # after its model only while its name is still this one, so a name a person
    # gave (Add Models, the server scan, `manage_endpoints add`, a rename in
    # Settings) survives every later launch. NULL = the Forge never named it.
    forge_name = Column(String, nullable=True)
    # `B2417`: an admin marked that this deployment has a BAA with the
    # endpoint's provider. A label whose model locality is ``baa_only`` lets
    # a cloud endpoint through only when this is set; the cloud notice shows
    # it. Pantheon records the admin's word and never checks it.
    baa_on_file = Column(Boolean, nullable=False, default=False, server_default=false())
    # `B2476`: an admin's generation settings per model, JSON keyed by model id
    # (`src/model_settings.py`). NULL = none; the model's own defaults apply.
    model_settings = Column(Text, nullable=True)


class ProviderAuthSession(TimestampMixin, Base):
    """Encrypted OAuth/session credentials for refresh-aware model providers."""
    __tablename__ = "provider_auth_sessions"

    id = Column(String, primary_key=True, index=True)
    provider = Column(String, nullable=False, index=True)
    owner = Column(String, nullable=True, index=True)
    label = Column(String, nullable=True)
    base_url = Column(String, nullable=False)
    access_token = Column(EncryptedText, nullable=True)
    refresh_token = Column(EncryptedText, nullable=True)
    last_refresh = Column(DateTime, nullable=True)
    auth_mode = Column(String, nullable=True)

class TelemetrySource(TimestampMixin, Base):
    """`B2595`. A Prometheus-compatible API an admin linked, which the agent's
    `telemetry` tool reads (`src/telemetry_sources.py`). Instance-level: no
    `owner`, so `account_data` leaves it alone; who may read it is the
    `can_query_telemetry` privilege. The secret is sealed at rest like an
    endpoint's API key, and `key_rotation` finds the column by its type."""
    __tablename__ = "telemetry_sources"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)
    kind = Column(String, nullable=False, default="prometheus")  # prometheus | grafana
    url = Column(String, nullable=False)
    datasource_uid = Column(String, nullable=True)   # grafana: the Prometheus datasource
    auth = Column(String, nullable=False, default="none")  # none | bearer | basic
    username = Column(String, nullable=True)         # basic only
    secret = Column(EncryptedText, nullable=True)    # bearer token or basic password
    enabled = Column(Boolean, default=True, nullable=False)
    # `B2629`: what a backend that is not a Prometheus API needs (InfluxDB's
    # version, database, org and bucket), as JSON. No secret goes here.
    options = Column(Text, nullable=True)


class ManagedHost(TimestampMixin, Base):
    """`B2660`, host-access phase H1. A machine Apollo may reach to diagnose
    and, later, change (`src/hosts.py`). Owned by a person (`owner`, the
    username, so `account_data` erases it with them) or by a group
    (`group_id`, with `owner` left empty). `backend` says how it is reached;
    what that backend needs and is not secret (an SSH port, a pinned host
    key, the principals) is `options`, as JSON, so a later backend needs no
    new column. The credential is sealed at rest and `key_rotation` finds
    it by its type. New table: `create_all` is its migration."""
    __tablename__ = "managed_hosts"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)
    owner = Column(String, nullable=True, index=True)      # a person's username, or empty
    group_id = Column(String, nullable=True, index=True)   # a group's id, or empty
    backend = Column(String, nullable=False, default="netagent")
    address = Column(String, nullable=False)              # the netagent's base address; a host name later
    secret = Column(EncryptedText, nullable=True)          # the netagent's token; later a backend's key
    options = Column(Text, nullable=True)                  # JSON; never a secret
    instances = Column(Text, nullable=True)                # JSON list: telemetry `instance` names it answers to
    enabled = Column(Boolean, default=True, nullable=False)


class HostAutopilotWindow(Base):
    """`B2681`, host-access phase H8. A time Apollo may run a set of hosts'
    playbooks without asking (`src/host_autopilot.py`). It starts and ends
    on its own clock (at most 14 days), covers only the hosts named, and is
    on only while an `AutoApproveAcceptance` row (`subject = "autopilot"`,
    `subject_id` = this id) says who accepted which warning. `state` is JSON:
    per host, its failures and whether it was halted and why. Never deleted,
    so what ran under it stays answerable. New table: `create_all` is its
    migration."""
    __tablename__ = "host_autopilot_windows"

    id = Column(String, primary_key=True, index=True)
    created_by = Column(String, nullable=False, index=True)   # the person, as signed in
    host_ids = Column(Text, nullable=False)                    # JSON list
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False)
    backup = Column(String, nullable=True)                     # a person paged too
    state = Column(Text, nullable=True)                        # JSON, per host
    ended_at = Column(DateTime, nullable=True)
    ended_by = Column(String, nullable=True)
    end_reason = Column(String, nullable=True)
    digest_at = Column(DateTime, nullable=True)                # the last daily digest sent
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)


class HostAutopilotAction(Base):
    """`B2681`. One playbook Autopilot ran: which window, host and playbook,
    with what, for which run, and how it ended. What the limits count (one in
    flight per host, three an hour) and what the digest reads."""
    __tablename__ = "host_autopilot_actions"

    id = Column(String, primary_key=True, index=True)
    window_id = Column(String, nullable=False, index=True)
    host_id = Column(String, nullable=False, index=True)
    host_name = Column(String, nullable=False)
    playbook = Column(String, nullable=False)
    params = Column(Text, nullable=True)                       # JSON
    run_key = Column(String, nullable=True, index=True)        # the run (chat) it acted for
    owner = Column(String, nullable=True)
    started_at = Column(DateTime, default=utcnow_naive, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    outcome = Column(String, nullable=True)                    # fixed | failed | refused | unverified


class HostJob(Base):
    """`B2666`, host-access phase H3. One question for a host reached by the
    outbound runner (`src/host_runner.py`): queued by whichever copy of
    Pantheon was asked, claimed by the copy the runner is connected to, and
    answered there. `result` is the host's JSON answer. New table:
    `create_all` is its migration."""
    __tablename__ = "host_jobs"

    id = Column(String, primary_key=True, index=True)
    host_id = Column(String, nullable=False, index=True)
    tier = Column(String, nullable=False, default="diag")   # diag; change from H5
    verb = Column(String, nullable=False, default="")
    arg = Column(String, nullable=False, default="")
    status = Column(String, nullable=False, default="queued", index=True)  # queued, sent, done
    result = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
                        nullable=False)
    finished_at = Column(DateTime, nullable=True)


class HostLongJob(Base):
    """`B3060`. An approved command that runs on a host as a job of its own
    (`src/host_jobs.py`): written before it is sent, so a Pantheon that is
    restarted finds it again and it never runs twice. `spoken_at` is how
    lately something here waited for it; `settled` says its end is written
    where it belongs. What it said is kept without the secrets that name
    themselves. New table: `create_all` is its migration."""
    __tablename__ = "host_long_jobs"

    id = Column(String, primary_key=True)                  # the name the host knows it by
    host_id = Column(String, nullable=False, index=True)
    host_name = Column(String, nullable=False, default="")
    command = Column(Text, nullable=False)
    root = Column(Boolean, nullable=False, default=False)
    lent = Column(String, nullable=False, default="")      # what it runs as root on, where a person lent one plan that (`B3040`)
    account = Column(String, nullable=False, default="", index=True)
    session_id = Column(String, nullable=True)
    agent_id = Column(String, nullable=False, default="")
    plan_id = Column(String, nullable=True, index=True)    # infra_plans.id, when it is a plan's step
    step = Column(Integer, nullable=False, default=0)
    back = Column(Boolean, nullable=False, default=False)  # the way back of that step
    undo = Column(Text, nullable=False, default="")        # what the plan does when it is stopped
    state = Column(String, nullable=False, default="sent", index=True)   # sent, running, ended, lost, never
    said = Column(Text, nullable=False, default="")        # the end of what it said
    asks = Column(Text, nullable=False, default="")        # a question it seems to stand at
    result = Column(Text, nullable=False, default="{}")    # JSON, once it is over
    stopped_by = Column(String, nullable=False, default="")
    stopping = Column(Boolean, nullable=False, default=False)
    cant_stop = Column(Boolean, nullable=False, default=False)
    settled = Column(Boolean, nullable=False, default=False, index=True)
    cleared = Column(Boolean, nullable=False, default=False)    # what the host kept of it is gone
    began_at = Column(DateTime, nullable=False)
    spoken_at = Column(DateTime, nullable=False)
    quiet_since = Column(DateTime, nullable=True)
    silent_since = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)


class HostRunnerLink(Base):
    """`B2666`. When a host's runner was last connected, and what it said of
    itself: kept apart from `managed_hosts` so a heartbeat never writes over
    an owner's edit."""
    __tablename__ = "host_runner_links"

    host_id = Column(String, primary_key=True, index=True)
    seen_at = Column(DateTime, nullable=True)
    connected = Column(Boolean, default=False, nullable=False)
    about = Column(Text, nullable=True)   # JSON: system, version, library, held


class TelemetryTarget(TimestampMixin, Base):
    """`B2621`. A device the bundled store polls through a collector (SNMP,
    blackbox, IPMI, Redfish, Proxmox) because it cannot push its own
    telemetry (`src/telemetry_targets.py`). Instance-level like a source. The
    credentials are sealed at rest; `key_rotation` finds them by type."""
    __tablename__ = "telemetry_targets"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)   # its `instance` in the store
    kind = Column(String, nullable=False)    # snmp | ping | http | tcp | ipmi | redfish | proxmox
    address = Column(String, nullable=False)
    options = Column(Text, nullable=True)    # JSON: SNMP version and modules, IPMI privilege, …
    username = Column(String, nullable=True)
    secret = Column(EncryptedText, nullable=True)    # community, v3 auth or BMC password, PVE token
    secret2 = Column(EncryptedText, nullable=True)   # SNMPv3 privacy password
    enabled = Column(Boolean, default=True, nullable=False)


class AuditDestination(TimestampMixin, Base):
    """`B2747`. A system outside Pantheon that the audit trails are sent to: a
    SIEM, a log server, a collector (`src/audit_forward.py`). Instance-level
    like a telemetry source, so it has no `owner`. The credential is sealed at
    rest and `key_rotation` finds it by its type. How far it has got is
    `cursor`, one event id per kind of audit row, moved only once the far end
    took them. New table: `create_all` is its migration."""
    __tablename__ = "audit_destinations"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)
    kind = Column(String, nullable=False)            # syslog | splunk | elastic | otlp | webhook
    address = Column(String, nullable=False)         # host:port for syslog, an address for the rest
    options = Column(Text, nullable=True)            # JSON: transport, format, index, a CA certificate; never a secret
    auth = Column(String, nullable=False, default="none")  # none | bearer | basic | api_key | splunk
    username = Column(String, nullable=True)
    secret = Column(EncryptedText, nullable=True)    # token, API key or password
    enabled = Column(Boolean, default=True, nullable=False)
    cursor = Column(Text, nullable=True)             # JSON: {kind of row: the last events.id taken}
    sent_rows = Column(Integer, default=0, nullable=False)
    last_sent_at = Column(DateTime, nullable=True)
    failing_since = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)


class McpServer(TimestampMixin, Base):
    """Admin-configured MCP (Model Context Protocol) tool servers."""
    __tablename__ = "mcp_servers"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    transport = Column(String, nullable=False, default="stdio")  # "stdio" or "sse"
    command = Column(String, nullable=True)      # For stdio: executable path
    args = Column(Text, nullable=True)           # JSON array of command args
    # `P8-39`. JSON object of env vars — and this is where an MCP server's
    # secrets live: API keys, bearer tokens, `GOOGLE_CLIENT_SECRET`, whatever
    # the package reads out of its environment. It was the only plaintext
    # secret column left in this schema (`api_key`, `access_token`,
    # `refresh_token`, `oauth_tokens`, `data_png`, `svg`, the two mail
    # passwords are all `EncryptedText`), so a stolen `app.db` handed over
    # every MCP credential in the clear while the ones beside it held.
    #
    # `EncryptedText` is a bind/result decorator: the column's SQL type is
    # still TEXT and every consumer keeps reading and writing a plain JSON
    # string, so **nothing on the wire or in any JSON body changes**. Legacy
    # plaintext rows pass straight through `decrypt()` (no `enc:` prefix →
    # returned unchanged) and are rewritten once by
    # `_migrate_encrypt_mcp_env()` at startup.
    env = Column(EncryptedText, nullable=True)   # JSON object of env vars, encrypted at rest
    url = Column(String, nullable=True)          # For SSE: server URL
    is_enabled = Column(Boolean, default=True)
    oauth_config = Column(Text, nullable=True)   # JSON: provider, keys_file, token_file, scopes
    disabled_tools = Column(Text, nullable=True)  # JSON array of tool names to hide from LLM
    # `P8-48`. What the OPERATOR says about one tool, as against what the server
    # said about it. JSON object keyed by tool name:
    # `{"<tool>": {"read_only": true|false}}`.
    #
    # It is a second column rather than a key inside `disabled_tools` because
    # the two answer different questions and are consumed in different places:
    # `disabled_tools` hides a tool from the model entirely, this one changes
    # the *verdict* `mcp_tool_is_readonly` reaches about a tool the model can
    # still see — which is the thing plan mode gates on. Keeping them apart is
    # also what lets `PUT /api/mcp/servers/{id}` carry both across an edit
    # without either one having to be re-encoded.
    #
    # It is per-server rather than global because a tool name is only unique
    # inside a server: `read_file` on a filesystem server and `read_file` on a
    # database server are different tools and may deserve different answers.
    #
    # `P8-35`'s ruling extends here unchanged: an id is an identity, not a
    # version, so `PUT` does not touch this column either — an operator who
    # marked a tool destructive keeps that mark when the command line under it
    # changes, and names the new command no longer offers come back as
    # `stale_tool_overrides` rather than being deleted.
    tool_overrides = Column(Text, nullable=True)
    oauth_tokens = Column(EncryptedText, nullable=True)  # JSON {tokens, client_info} for generic MCP OAuth, encrypted at rest


class Comparison(TimestampMixin, Base):
    """Stores A/B model comparison results."""
    __tablename__ = "comparisons"

    id = Column(String, primary_key=True, index=True)
    session_id = Column(String, nullable=True)     # Parent session context (optional)
    owner = Column(String, nullable=True, index=True)  # username
    prompt = Column(Text, nullable=False)
    model_a = Column(String, nullable=False)
    model_b = Column(String, nullable=False)
    endpoint_a = Column(String, nullable=False)
    endpoint_b = Column(String, nullable=False)
    # (`B1480`, `B641`: `metrics_a` / `metrics_b` were declared here and never
    # written or read; an install that has them keeps them, unused. `B2155`:
    # `response_a` / `response_b` likewise — the Compare window keeps its
    # replies in the browser and `/record` stores the vote — and an install
    # that has them keeps them too, nullable and unread.)
    winner = Column(String, nullable=True)           # "a", "b", "tie", or null
    is_blind = Column(Boolean, default=True)
    # `P13-12`. This column now holds ONE thing again: which side of the blind
    # comparison is which. `POST /api/compare/start` writes it, `POST
    # /api/compare/{id}/vote` reads it, and nothing else touches it.
    #
    # It used to hold three. The lightweight vote endpoint repurposed it for
    # `{"models": [...]}` because `model_a`/`model_b` cannot hold three models,
    # `H12` then added `costs` and `mode` for the Scoreboard, and `_history_row`
    # had to guess which of the two shapes it was holding. The guess worked;
    # what did not was `/vote`, which indexes `mapping["left"]` unconditionally
    # and raised `KeyError` — a 500 — on any row the vote path had written.
    blind_mapping = Column(Text, nullable=True)      # JSON: {"left": "a"/"b", "right": "a"/"b"}
    # `P13-12`. What a vote records beyond the two model columns: the full
    # model list (which is why `model_a`/`model_b` were never enough), the
    # browser's per-model cost estimate, and which compare mode produced it.
    #
    # A new column rather than `metrics_a`/`metrics_b` — declared then, never
    # written or read, gone since `B1480` — on purpose: those two are per-model and there are two of them, and the whole
    # reason this data went somewhere else is that a three-model vote does not
    # fit in a pair of columns. Reusing them would rebuild the same problem
    # under a better name. `B641` covers what to do with them.
    vote_meta = Column(Text, nullable=True)          # JSON: {"models": [...], "costs": [...], "mode": str}
    voted_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index('ix_comparisons_voted_at', 'voted_at'),
    )


class Signature(TimestampMixin, Base):
    """User-saved visual signatures (image stamps).

    Reusable across PDF form filling, email composition, and document editing.
    `data_png` is a base64-encoded PNG (no `data:` prefix). The SVG vector
    column is reserved for future smooth vector storage. Both are stored
    Fernet-encrypted at rest (see EncryptedText / src.secret_storage); a
    handwritten signature is sensitive, so it must never sit plaintext in the
    DB file. Existing rows are migrated automatically on startup.
    """
    __tablename__ = "signatures"

    id = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    name = Column(String, nullable=False, default="Signature")
    data_png = Column(EncryptedText, nullable=False)   # base64 PNG, encrypted at rest
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    # (`B1480`: an `svg` column was here — the route accepted a vector and saved
    # None. The PNG is the signature; an install that has the column keeps it.)


class ApiToken(TimestampMixin, Base):
    """API tokens for external integrations (n8n, Make, etc.)."""
    __tablename__ = "api_tokens"

    id = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    name = Column(String, nullable=False)
    token_hash = Column(String, nullable=False)
    token_prefix = Column(String, nullable=False)  # first 8 chars for display
    scopes = Column(String, nullable=False, default="chat")
    is_active = Column(Boolean, default=True)
    last_used_at = Column(DateTime, nullable=True)
    # `B2741`. When it stops working, naive UTC. NULL never lapses: every
    # token made before this column, and one an admin chose to keep for good.
    expires_at = Column(DateTime, nullable=True)


class Webhook(TimestampMixin, Base):
    """Outgoing webhooks fired on events."""
    __tablename__ = "webhooks"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, nullable=False)
    url = Column(String, nullable=False)
    secret = Column(String, nullable=True)  # HMAC-SHA256 signing secret
    events = Column(String, nullable=False)  # comma-separated event types
    is_active = Column(Boolean, default=True)
    last_triggered_at = Column(DateTime, nullable=True)
    last_status_code = Column(Integer, nullable=True)
    last_error = Column(String, nullable=True)
    # Whose events it hears. NULL is every chat here: a webhook an admin added,
    # and every one from before this column. An account's id is that person's
    # own chats: one added by somebody who runs the instance and is no admin.
    only_for_id = Column(String(36), nullable=True)
    # Added by the agent, whose address was checked as a public one: delivery
    # holds it to that, where a person's own may be on the LAN (`B692`).
    public_only = Column(Boolean, nullable=True)


# `B1467`. `UserTool` / `UserToolData` ("user-created sandboxed mini-apps")
# lived here from v1.0 with no route, tool or page that read or wrote them —
# only a cascade from `Session` that queried them on every session delete. The
# models are gone; an install that has the two tables keeps them, unused.


class ToolAllowRule(TimestampMixin, Base):
    """P7-04. One standing auto-allow rule for the `allow_listed` trust rung.

    Read through the predicate `src.tool_allow_rules.allow_rule_lookup_for`
    builds, which `src/agent_loop.py` hands to
    `ToolRunSecurityContext.allow_rule_lookup`. The gate consults an allow row
    only for an action it would otherwise refuse, so it can turn a refusal into
    an allow and can do nothing else.

    `B2328` (`code-ide` P8): `effect` is `allow`, `ask` or `deny`. The two a
    person writes the other way only narrow — what may run at all is still
    `src/tool_policy.py`'s decision, and a deny row refuses part of what it
    allows, never the reverse. `project` is the folder a rule answers in, or
    empty for everywhere.

    `owner` is NOT NULL, unlike every other owner column in this file — those
    are nullable because legacy rows predate ownership. A rule with no owner is
    a rule that matches for everyone, which is the one row this table must never
    be able to hold.

    Revocation is a DELETE, not an `is_active` flag. A revoked rule that still
    exists is one forgotten `.filter(is_active == True)` away from granting
    again, and this is the table where that omission is expensive.
    """
    __tablename__ = "tool_allow_rules"

    id           = Column(String, primary_key=True, index=True)
    owner        = Column(String, nullable=False, index=True)
    tool_name    = Column(String, nullable=False)
    # "any" | "exact" | "prefix" — `src.tool_allow_rules.MATCH_KINDS`, which is
    # also the only writer. There is no regex kind: users cannot write one that
    # means what they think it means, and a backtracking pattern evaluated on
    # the tool-dispatch path is a denial of service.
    match_kind   = Column(String, nullable=False)
    # Stored already normalised (`strip()`, nothing else) and empty for "any".
    # Length-capped by the store so this index stays inside the row-size limit
    # of non-SQLite backends.
    pattern      = Column(Text, nullable=False, default="")
    # Recency, and deliberately not a use *count*. The gate evaluates every
    # action twice — `src/agent_loop.py` asks before rendering the approval
    # card, then `execute_tool_block` asks again on dispatch — so a counter
    # incremented from the lookup would count evaluations, not actions, and read
    # about double. A number that is silently wrong is worse than no number.
    # With `created_at` this still separates the three states a revoke decision
    # turns on: never used (NULL), used and since gone quiet, used recently.
    last_used_at = Column(DateTime, nullable=True)
    # `B2328`. `src.tool_allow_rules.EFFECTS`; every row before it is an allow.
    effect       = Column(String, nullable=False, default="allow", server_default="allow")
    # `B2328`. The folder this rule answers in; empty is everywhere.
    project      = Column(String, nullable=False, default="", server_default="")

    __table_args__ = (
        # A duplicate rule is not dangerous — the twins match the same actions —
        # but it makes revocation look broken: the user deletes the rule the
        # list showed them and the action is still allowed. `B2328`: an allow
        # and a deny of the same pattern, or one rule for two projects, are two
        # rules, so both are in the identity (`_v2`; the old index is dropped
        # by `_migrate_tool_allow_rule_effects`).
        Index(
            'ix_tool_allow_rules_identity_v2',
            'owner', 'tool_name', 'match_kind', 'pattern', 'effect', 'project',
            unique=True,
        ),
        Index('ix_tool_allow_rules_owner_tool', 'owner', 'tool_name'),
    )


class CrewMember(TimestampMixin, Base):
    """A custom AI persona ('crew member') with its own personality, model, tools, and memory scope."""
    __tablename__ = "crew_members"

    id            = Column(String, primary_key=True, index=True)
    owner         = Column(String, nullable=True, index=True)
    name          = Column(String, nullable=False)
    avatar        = Column(String, nullable=True)
    personality   = Column(Text, nullable=True)             # system prompt
    model         = Column(String, nullable=True)
    endpoint_url  = Column(String, nullable=True)
    greeting      = Column(Text, nullable=True)
    enabled_tools = Column(Text, nullable=True)             # JSON array or "all"
    session_id    = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True)
    # (`B1480`: `user_name`, `is_active` and `sort_order` were declared and read
    # by nothing; an install that has them keeps them, unused.)
    is_default_assistant = Column(Boolean, default=False)   # singleton per-owner "personal assistant"
    timezone      = Column(String, nullable=True)           # IANA tz name (e.g. "America/New_York") for scheduled check-ins

    session = relationship("Session", foreign_keys=[session_id],
                           backref=backref("crew_member", uselist=False))


class ScheduledTask(TimestampMixin, Base):
    """A recurring or one-off task — LLM-powered or direct action, time or event triggered."""
    __tablename__ = "scheduled_tasks"

    id             = Column(String, primary_key=True, index=True)
    owner          = Column(String, nullable=True, index=True)
    name           = Column(String, nullable=False, default="Untitled Task")
    prompt         = Column(Text, nullable=True)              # LLM prompt (for task_type="llm")
    task_type      = Column(String, default="llm")            # "llm" | "research" | "action" | "workflow" (`P22-05`: the trigger of a `Workflow`)
    action         = Column(String, nullable=True)            # builtin action name (for task_type="action")
    schedule       = Column(String, nullable=True)            # "once", "daily", "weekly", "monthly"
    scheduled_time = Column(String, nullable=True)            # "HH:MM" (24h, stored UTC)
    scheduled_day  = Column(Integer, nullable=True)           # day-of-week 0=Mon for weekly, day-of-month for monthly
    scheduled_date = Column(DateTime, nullable=True)          # exact datetime for "once"
    trigger_type   = Column(String, default="schedule")       # "schedule" | "event"
    trigger_event  = Column(String, nullable=True)            # e.g. "session_created", "message_sent"
    trigger_count  = Column(Integer, nullable=True)           # fire every N events
    trigger_counter = Column(Integer, default=0)              # current count toward trigger_count
    next_run       = Column(DateTime, nullable=True, index=True)
    last_run       = Column(DateTime, nullable=True)
    status         = Column(String, default="active")         # "active", "paused", "completed"
    output_target  = Column(String, default="session")        # "session" (extensible later)
    session_id     = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True)
    model          = Column(String, nullable=True)
    endpoint_url   = Column(String, nullable=True)
    run_count      = Column(Integer, default=0)

    cron_expression = Column(String, nullable=True)           # cron string e.g. "*/5 * * * *"
    then_task_id   = Column(String, ForeignKey("scheduled_tasks.id", ondelete="SET NULL"), nullable=True)
    # `P8-28`. The other branch: run this one when the run did NOT succeed.
    # The engine's only conditional was `status == "success"`, so a workflow
    # could say what to do next and never what to do when the step failed —
    # the failure simply ended the chain and the person found out from an
    # Activity row. This is the second edge of the same shape, stored the same
    # way and projected the same way (`src.task_scheduler.task_edges`); there
    # is no new edge table and no second place a successor can live.
    else_task_id   = Column(String, ForeignKey("scheduled_tasks.id", ondelete="SET NULL"), nullable=True)
    webhook_token  = Column(String, nullable=True, unique=True)
    crew_member_id = Column(String, nullable=True)     # optional link to crew_members.id
    # character_id historically referenced an agent_characters table that was
    # never actually created. Keep the column for schema compatibility but
    # drop the ForeignKey so SQLAlchemy table sort doesn't fail on flush.
    character_id   = Column(String, nullable=True)
    max_steps      = Column(Integer, nullable=True)       # max agent loop iterations (null=unlimited)
    notifications_enabled = Column(Boolean, default=True) # per-task on/off for completion notifications
    # `P8-32`. The three things a task could not say about its own execution.
    #
    # `tz_name` — the IANA zone this task's wall-clock time means. NULL keeps
    # the behaviour every existing row has: the crew member's zone if it is
    # linked to one, and naive UTC otherwise. `src.task_scheduler`'s
    # `_resolve_task_timezone` is the single resolver and its order is
    # task → crew member → none, so linking a crew member still works and a
    # task can now disagree with it.
    #
    # `max_retries` — extra attempts at a FAILED occurrence before the task
    # falls back to its own schedule. NULL/0 is every row that exists and is
    # byte-for-byte today's behaviour. The spacing is `P15-08`'s ladder
    # (`failure_backoff_seconds`), not a second one, and `apply_interval_floor`
    # still holds the minimum gap — a retry is another request to the provider
    # that just refused us, and `FORBIDDEN.md` Part 2 is about exactly that.
    #
    # `timeout_seconds` — wall clock for ONE run. NULL means unbounded, which
    # is what every run has always been: `max_steps` caps agent-loop ROUNDS on
    # an llm task and nothing at all bounds an action, so a hung action held a
    # scheduler slot until the process restarted.
    tz_name        = Column(String, nullable=True)
    max_retries    = Column(Integer, nullable=True)
    timeout_seconds = Column(Integer, nullable=True)
    # `B1475`. The declared networks (`src/networks.py`) this task's runs may
    # reach, as a JSON list of names; NULL is no scope — every run as it always
    # was. A run of a scoped task is refused every address outside them.
    networks       = Column(Text, nullable=True)
    # `B675`. The last time this task's run asked to come back later
    # (`TaskDeferred` — a quiet window, an agent-capacity wait): until when,
    # and the action's own words for why. The deferred run's row is deleted on
    # purpose (a quiet-window defer would otherwise fill Activity with rows
    # nobody wants), so without these a task that defers on every tick was,
    # from every surface, a task that simply was not running. Cleared when a
    # run of it next starts. NULL for every row that exists.
    deferred_until = Column(DateTime, nullable=True)
    defer_reason   = Column(Text, nullable=True)
    # `B1075`. The trigger envelope (`event_bus.build_trigger`, JSON) of the
    # event that wrote this row's `next_run = now`, kept with it so the run
    # that `next_run` starts is handed what fired it. An event fired where no
    # scheduler runs — the email MCP server's subprocess merging a draft into
    # a document (`document_updated`), or making one (`document_created`) —
    # left only `next_run`, and the main process ran the task with no payload.
    # Taken (read and cleared) when the task's next run starts. NULL for every
    # row that exists.
    pending_trigger = Column(Text, nullable=True)

    session = relationship("Session", backref=backref("scheduled_tasks", cascade="save-update, merge"))
    then_task = relationship("ScheduledTask", remote_side=[id], foreign_keys=[then_task_id])

    __table_args__ = (
        Index('ix_scheduled_tasks_due', 'status', 'next_run'),
        Index('ix_scheduled_tasks_event', 'trigger_type', 'trigger_event', 'status'),
    )


class EditorDraft(TimestampMixin, Base):
    """Persisted in-progress gallery-editor session — layered project state
    that the user can close and reopen later. Stores the full layer payload
    as JSON (with base64-encoded PNG dataURLs per layer) plus a small
    thumbnail for the landing-screen list.
    """
    __tablename__ = "editor_drafts"

    id              = Column(String, primary_key=True, index=True)
    owner           = Column(String, nullable=True, index=True)
    name            = Column(String, nullable=False, default="Untitled")
    # If the draft was opened FROM a gallery photo, point back at it so we
    # can show "Resuming edit of <photo>" and so reopening that photo picks
    # up the same draft rather than starting fresh.
    source_image_id = Column(String, nullable=True, index=True)
    width           = Column(Integer, nullable=True)
    height          = Column(Integer, nullable=True)
    # Full draft body — layer pixels (base64 PNG dataURLs), offsets,
    # opacities, visibility, active id, next id, etc. Kept as TEXT/JSON so
    # we don't have to re-shape the model every time the editor adds a
    # new piece of state.
    payload         = Column(Text, nullable=False, default="")
    # Tiny preview (data URL, ~128px wide) for the landing list. Stored
    # inline so the list endpoint can return everything in one shot.
    thumbnail       = Column(Text, nullable=True)
    is_active       = Column(Boolean, default=True)

    __table_args__ = (
        Index('ix_editor_drafts_owner_updated', 'owner', 'is_active', 'updated_at'),
    )


# ── TaskRun.status vocabulary ───────────────────────────────────────────────
# The shipped vocabulary is SIX values, not three. `src/task_scheduler.py`
# writes all six, at 14 sites; a consumer that only knows the first three
# mis-handles the rest. These are stored row values (FORBIDDEN.md, "Task/run
# enum values"), so they are documented here rather than renamed.
#
#     queued → running → success | error | skipped | aborted
#
#   queued   Row exists; the run is waiting for the scheduler's run slot.
#            NOT finished — code that treats "not running" as "done" is wrong
#            here, and a manually triggered run is in this state for as long
#            as the slot is busy. Written by `_execute_task`.
#   running  Executing now. Written by `_execute_task_locked`.
#   success  Finished; output in `result`. `_execute_task_locked`. Only this
#            status delivers the result and advances a `then_task_id` chain.
#   error    The task itself failed; message in `error`.
#            `_execute_task_locked`.
#            The only status counting against a task's error rate. Two
#            violations were found and both are closed:
#              (a) `static/js/tasks.js` `_entryStatus` text-scanned `result`
#                  for /error|failed|exception|traceback/ and scored an
#                  `aborted` run as an error if its partial output happened to
#                  contain one of those words. Fixed 2026-08-27 to prefer the
#                  row's own status, matching its correct sibling in the same
#                  file.
#              (b) `src/task_scheduler.py` set `error` on an admin-privilege
#                  refusal where the task never ran and was then paused. By the
#                  definitions in this block that is `skipped`. Fixed 2026-09-14
#                  (`B07`): both refusal sites now go through
#                  `src.task_action_policy.record_admin_refusal`, and
#                  `_migrate_reclassify_admin_refusals` below re-files the rows
#                  written before the fix.
#   skipped  Deliberately did not run — the task was paused or deleted while
#            the run sat queued, the action raised TaskNoop ("nothing to do"),
#            or the owner lacks the privilege the action needs. Not a failure.
#            `_execute_task_locked`, `record_admin_refusal`.
#   aborted  An infrastructure event ended the run: user stop, foreground
#            takeover, server restart, or a failed commit. Not a failure.
#            **Folding `aborted` into `error` corrupts every error-rate
#            statistic** — keeping infra events out of those numbers is the
#            whole reason this value exists. Written by `_mark_run_aborted`,
#            `start` (the restart sweep) and `_execute_task_locked`.
#
#   waiting  `P22-11` / `P22-17`. A workflow run PARKED: a step waits for a
#            time (Wait), for a person's yes (a card), or for Pantheon to be
#            idle again (a foreground takeover). No coroutine holds it — the
#            model slot, the time limit and `_executing` are all released —
#            and its step records are the run's state, so it survives a
#            restart and resumes where it stopped. NOT finished: a new trigger
#            while a run waits is a `skipped` run that says why (`B674`), and
#            Stop ends it. Written by `_execute_task_locked`'s `TaskWaiting`
#            branch; left by `resume_workflow_run` (→ `running`).
#
# `queued` and `running` mean "a coroutine holds it" (ACTIVE); `waiting` means
# "in flight, parked" (PARKED); the four others are terminal.
TASK_RUN_ACTIVE_STATUSES = ("queued", "running")

# `B78`. The vocabulary above was prose plus ONE constant covering two of the
# six, and everything else was a string literal. Recounted 2026-09-15 with
# comments blanked first, because a rule about code has to read code (`B87`):
# 25 status literals in `src/task_scheduler.py`, 37 in `static/js/tasks.js`,
# 25 in `static/js/chat.js`, 121 across the seven files that own the
# vocabulary. The drift had already begun where the guard rail was:
# `src/metrics_export.py` re-typed `("queued", "running")` inline rather than
# importing the constant that sat in the same import statement.
#
# These are DERIVED, not re-typed: the terminal set is the complement of the
# active one, so a seventh status added to `TASK_RUN_STATUSES` lands in exactly
# one of the two and cannot be forgotten by both. `static/js/runStatus.js`
# carries the same three lists for the client, and a test asserts the two
# languages still agree — which is the check that was missing when
# `_pollTaskNotifications` came to know two of the six.
TASK_RUN_STATUSES = ("queued", "running", "success", "error", "skipped", "aborted",
                     "waiting")
# `P22-11`. A parked run: in flight, held by no coroutine. Appended rather than
# slotted in after `running`, so nothing that reads the six by position moves
# (`Law 1`). `static/js/runStatus.js` carries `RUN_PARKED_STATUSES`, and
# `.pantheon/check-run-statuses.py` holds the two equal.
TASK_RUN_PARKED_STATUSES = ("waiting",)
# `B674`'s question — "is a run of this task still going?" — is asked of this
# set: a parked run holds its workflow exactly as a running one does. ACTIVE
# keeps meaning "a coroutine holds it", so the restart sweep (which aborts
# what a dead process held) leaves a waiting run alone.
TASK_RUN_IN_FLIGHT_STATUSES = TASK_RUN_ACTIVE_STATUSES + TASK_RUN_PARKED_STATUSES
TASK_RUN_TERMINAL_STATUSES = tuple(
    s for s in TASK_RUN_STATUSES if s not in TASK_RUN_IN_FLIGHT_STATUSES
)

# `B112`. Which outcomes are worth telling the owner about, and why — one
# statement, one entry per status.
#
# It was previously readable only as an absence. `_execute_task_locked`'s
# `except TaskNoop` and `except asyncio.CancelledError` branches both `return`
# before the notify block, so no `skipped` and no `aborted` notification had
# ever been emitted by any path, and nothing said whether that was a decision.
# It was: `B07` had to leave the admin-privilege refusal silent because the
# client called every non-`success` status *"Task failed"*, and a `skipped`
# notification would have put that lie on screen somewhere else. `B78` made the
# client honest — `skipped` and `aborted` produce a plain toast naming what they
# were, and only `error` raises the failure dot — so the constraint is gone and
# the decision can be written down instead of inferred from three `return`s.
#
# Every status carries an entry, not just the ones that notify, so a seventh
# value added above raises KeyError where `TASK_RUN_NOTIFY_STATUSES` is derived
# rather than defaulting to a silent no. `.pantheon/check-run-statuses.py`
# checks the two sets against each other in the other direction.
TASK_RUN_NOTIFY: "dict[str, tuple[bool, str]]" = {
    "queued": (
        False,
        "nothing has happened yet — the run is waiting for a free slot, and the "
        "Activity row already shows it waiting.",
    ),
    "running": (
        False,
        "nothing has happened yet — the Activity row carries the elapsed time "
        "and the stop control.",
    ),
    "success": (
        True,
        "the output the owner scheduled is ready. For output_target='notification' "
        "the notification IS the delivery, which is why it carries the body.",
    ),
    "error": (
        True,
        "the run failed and will keep failing until somebody looks — on a "
        "schedule that now slows down each time (`P15-08`), which changes how "
        "often it costs a provider a request and not whether the owner needs "
        "to know. This is the one outcome that overrides the per-task quiet "
        "gates.",
    ),
    "skipped": (
        True,
        "the run deliberately did not happen, which the owner did not ask for. "
        "Emitted when the skip leaves the task STOPPED — paused by the "
        "admin-privilege refusal (src/task_action_policy.record_admin_refusal), "
        "already paused or deleted while the run sat queued, or a one-shot that "
        "will not come round again — because silence there is how a scheduled "
        "task stops running with nothing on screen. A skip that leaves the task "
        "on its schedule is a housekeeping action reporting 'nothing to do' and "
        "recurs on every tick, so the call site suppresses it.",
    ),
    "aborted": (
        False,
        "an infrastructure event, not a decision about the task. The restart "
        "sweep in TaskScheduler.start marks every in-flight run aborted on every "
        "boot, and a foreground takeover re-queues this run, with its trigger, "
        "for when Pantheon is idle (B1060) — one toast per task per restart, "
        "about something already rescheduled, is noise. The Activity row carries "
        "it, and _mark_run_aborted's message says which event it was.",
    ),
    "waiting": (
        False,
        "the run has not ended; a step waiting for a yes asks through its own "
        "card, and a Wait is the author's choice",
    ),
}

# Derived, so the set and the reasons cannot disagree.
TASK_RUN_NOTIFY_STATUSES = tuple(
    s for s in TASK_RUN_STATUSES if TASK_RUN_NOTIFY[s][0]
)


class TaskRun(Base):
    """Record of a single execution of a ScheduledTask."""
    __tablename__ = "task_runs"

    id          = Column(String, primary_key=True, index=True)
    task_id     = Column(String, ForeignKey("scheduled_tasks.id", ondelete="CASCADE"), nullable=False)
    started_at  = Column(DateTime, nullable=False, default=utcnow_naive)
    finished_at = Column(DateTime, nullable=True)
    # queued | running | success | error | skipped | aborted — see the block
    # above this class for what each one means and which ones are failures.
    status      = Column(String, default="running")
    result      = Column(Text, nullable=True)
    error       = Column(Text, nullable=True)
    # (`B1480`: `tokens_used` was declared, served by the runs API and written
    # by nothing — every run said null. Gone; an install that has it keeps it.)
    steps       = Column(Text, nullable=True)             # JSON log of agent tool calls
    model       = Column(String, nullable=True)           # model that actually ran (resolved at execution)
    # `B1861`. What started a workflow run — the `P8-23` envelope, as JSON,
    # kept whole up to `trigger_payload_max_chars` — written once when the run
    # starts (`workflow_runs.keep_run_trigger`) and read when a parked run goes
    # on (`stored_run_trigger`), whose slot is new and whose first step's
    # record holds the envelope only up to `workflow_node_record_max_chars`
    # (and marked cut past it, so the resumed run read no trigger at all).
    # NULL for every other run and every run from before the column. Deferred,
    # so the runs list, which never shows it, does not load it.
    trigger_envelope = deferred(Column(Text, nullable=True))

    task = relationship("ScheduledTask", backref=backref("runs", cascade="all, delete-orphan",
                        order_by="TaskRun.started_at.desc()"))

    __table_args__ = (
        Index('ix_task_runs_task', 'task_id', 'started_at'),
    )


# ── `P22-05` · a workflow is one document, started by one task ─────────────
#
# `D-2026-10-01-05` §1. The trigger stays a `ScheduledTask` with
# `task_type="workflow"`, so schedule, events, the webhook URL, retries, the
# timeout, the time zone, both gates and dry run apply to it unchanged; what it
# runs is this document. Three NEW tables and no ALTER of an existing one: the
# link is `workflows.task_id` (not a `scheduled_tasks.workflow_id`), and the
# version a run used lives on its node records — so `init_db`'s `create_all` is
# the whole migration and an existing install gains the tables on its next boot
# (`tests/test_workflow_tables_on_an_old_install.py` builds the old schema by
# hand and holds that).
#
# No `status` column, though the row asked for one: the trigger task's own
# `status` (active / paused) IS the on/off switch, and a second copy of it would
# be two answers to "is this workflow on" (`Law 7`).
class Workflow(TimestampMixin, Base):
    """A named, versioned graph of steps, started by one `ScheduledTask`."""
    __tablename__ = "workflows"

    id           = Column(String, primary_key=True, index=True)
    owner        = Column(String, nullable=True, index=True)
    owner_id     = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    # Kept equal to the trigger task's `name` on every save, so the Tasks
    # window and Activity, which read the task, say the same name.
    name         = Column(String, nullable=False, default="Untitled workflow")
    # The trigger. SET NULL, not CASCADE: a trigger deleted by some path that
    # does not know about workflows leaves the document (and its versions)
    # rather than taking them with it (`Law 1`).
    task_id      = Column(String, ForeignKey("scheduled_tasks.id", ondelete="SET NULL"),
                          nullable=True, unique=True)
    # The current document, `src/workflow_document.py`'s schema (`GRAPH_VERSION`).
    graph        = Column(Text, nullable=False)
    # The current content version; `workflow_versions` holds every kept one,
    # the current one included.
    version      = Column(Integer, nullable=False, default=1)
    # `P22-06` only: where a converted workflow came from —
    # `{head_task_id, task_ids, head_was, converted_at}` as JSON.
    source_chain = Column(Text, nullable=True)


class WorkflowVersion(Base):
    """One kept content version of a workflow — `P8-10`'s policy (a version
    only on a real edit, twenty kept, restore writes a new one) in
    `DocumentVersion`'s shape. Pins are stripped before a graph lands here."""
    __tablename__ = "workflow_versions"

    id          = Column(String, primary_key=True, index=True)
    workflow_id = Column(String, ForeignKey("workflows.id", ondelete="CASCADE"),
                         nullable=False, index=True)
    version     = Column(Integer, nullable=False)
    name        = Column(String, nullable=False)
    graph       = Column(Text, nullable=False)
    # `src.workflow_document.content_fingerprint` — what has to move before a
    # save is an edit (position, pins and the start's place do not).
    fingerprint = Column(String, nullable=False)
    # `user` · `converted` · `restored` (`WORKFLOW_VERSION_SOURCES`). Stored.
    source      = Column(String, nullable=False, default="user")
    created_at  = Column(DateTime, default=utcnow_naive, nullable=False)

    __table_args__ = (
        UniqueConstraint('workflow_id', 'version', name='uq_workflow_versions_version'),
    )


class TaskRunNode(Base):
    """`P22-07`. One step of one workflow run: what it was handed, what it
    made, how it ended. The record `B806` says `TaskRun` cannot hold.

    `status` is `TASK_RUN_STATUSES`' vocabulary and nothing else —
    `running / success / error / skipped / aborted`, and `waiting` for a step
    a parked run stopped at (`P22-11`); never `queued`, and a step that asked
    to be deferred is recorded `skipped` with why.
    `.pantheon/check-run-statuses.py` reads this model as it reads `TaskRun`,
    so a literal outside the six fails the build.

    `run_id` is ON DELETE CASCADE, so every way a run row goes — the admin
    wipe's bulk delete, `ensure_defaults`, a task deleted with its runs —
    takes its step records with it (`PRAGMA foreign_keys=ON`, above).
    """
    __tablename__ = "task_run_nodes"

    id               = Column(String, primary_key=True, index=True)
    run_id           = Column(String, ForeignKey("task_runs.id", ondelete="CASCADE"),
                              nullable=False)
    node_id          = Column(String, nullable=False)
    kind             = Column(String, nullable=True)
    label            = Column(String, nullable=True)        # as at run time
    seq              = Column(Integer, nullable=False, default=0)  # execution order
    status           = Column(String, default="running")
    # Reserved for node retries (`P22-11`/`P22-12`). `P8-32`'s retries stay
    # whole-run, as separate runs.
    attempt          = Column(Integer, nullable=False, default=1)
    # A dry run's per-step plan (`P8-33`). A flag, so a plan can never be read
    # as a step's last run (`B1054`'s defect, closed here by construction).
    dry              = Column(Boolean, nullable=False, default=False)
    # The outcome edge this step left by (`EDGE_CONDITIONS`), or NULL where
    # the branch ended there.
    port             = Column(String, nullable=True)
    # A dry plan only: how the plan reaches this step — the port of the edge
    # from its first parent, breadth first — and how far from the start. A
    # real run's path is its records' `port`s in `seq` order, so these stay
    # NULL there rather than saying it twice (`Law 7`).
    reached_by       = Column(String, nullable=True)
    depth            = Column(Integer, nullable=True)
    workflow_version = Column(Integer, nullable=True)
    started_at       = Column(DateTime, nullable=True, default=utcnow_naive)
    finished_at      = Column(DateTime, nullable=True)
    input            = Column(Text, nullable=True)   # JSON: the envelope it was handed
    output           = Column(Text, nullable=True)   # JSON: {text, data}
    error            = Column(Text, nullable=True)
    steps            = Column(Text, nullable=True)   # JSON: this step's own step log
    model            = Column(String, nullable=True)
    # `P22-12`. Which item of a For-each step this record is (0-based), or
    # NULL for a step's own record. One record per item, so a resumed run
    # does not run a finished item again.
    item             = Column(Integer, nullable=True)
    # `P22-11`. When a `waiting` step is due (a Wait's time), or NULL. The
    # sweeper reads `(status, resume_at)`.
    resume_at        = Column(DateTime, nullable=True)
    # `P22-11` / `P22-17`. What a `waiting` step waits for, as JSON
    # `{kind: "time"|"approval"|"idle", since, until?, approval_id?, …}`
    # (`WAITING_KINDS`, `src/workflow_runs.py`); NULL otherwise.
    waiting          = Column(Text, nullable=True)

    __table_args__ = (
        Index('ix_task_run_nodes_run', 'run_id', 'seq'),
        Index('ix_task_run_nodes_finished', 'finished_at'),
        Index('ix_task_run_nodes_node', 'node_id'),
        Index('ix_task_run_nodes_wait', 'status', 'resume_at'),
    )


class TaskRunNodeOutput(Base):
    """`B1890` (`big-outputs-dropped`). What one step made, WHOLE, for a step
    whose record had to be cut to `workflow_node_record_max_chars`.

    The record (`TaskRunNode.output`) is what the Runs view shows, and it is
    capped so a polling view stays light; past the cap it is a preview. That
    preview was all there was, so after a run paused (a Wait, a card, a
    takeover) the walker read records instead of live data and every
    reference into a large output — an HTTP reply, an MCP result, a For-each's
    items — read nothing, and the run still said it worked. This row keeps the
    whole `{text, data}` beside the record (`output`), and `fields`, the
    picker's view of it taken before anything was cut (`workflow_refs.
    flatten_fields`), so a later step can read and pick from all of it.

    One row per cut record, keyed by the record's id and ON DELETE CASCADE,
    so it goes exactly when the record goes — the record's retention
    (`workflow_node_records_days`), a run deleted, a task deleted. A new table
    and no ALTER of an existing one, so `init_db`'s `create_all` is the whole
    migration.
    """
    __tablename__ = "task_run_node_outputs"

    record_id  = Column(String, ForeignKey("task_run_nodes.id", ondelete="CASCADE"),
                        primary_key=True)
    run_id     = Column(String, nullable=True, index=True)
    output     = Column(Text, nullable=True)     # JSON: the whole {text, data}
    fields     = Column(Text, nullable=True)     # JSON: {text, data} as flatten_fields saw them
    chars      = Column(Integer, nullable=True)  # how long `output` is
    created_at = Column(DateTime, nullable=True, default=utcnow_naive)


# ── `P24-03` · a hire is one row; it compiles to tasks ─────────────────────
#
# `D-2026-10-22-01`. An agent is a file (`src/agents/manifest.py`); a hire is
# who switched it on and with what. Three NEW tables and no ALTER of an existing
# one, so `init_db`'s `create_all` is the whole migration (the move `P22-05`
# made for workflows). What a hire runs as are ordinary `scheduled_tasks`, tied
# back by `agent_hire_tasks` — a task deleted by any path that does not know
# about agents takes its link with it (CASCADE), and the hire simply has one
# trigger fewer.
#
# **No status of a run is stored here.** How a run ended is `task_runs.status`
# and nothing else (`Law 7`); `agent_run_reports` holds only what a finished
# run left behind, keyed by that run.
class AgentHire(TimestampMixin, Base):
    """One person's hire of one agent."""
    __tablename__ = "agent_hires"

    id         = Column(String, primary_key=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    agent_id   = Column(String, nullable=False, index=True)
    # The manifest version the hire was made (or last updated) at — an update
    # to the file never changes a running hire silently.
    version    = Column(String, nullable=False)
    # What the hall calls it; the agent's name unless the person renamed it.
    name       = Column(String, nullable=False)
    # The filled inputs, as JSON `{key: value}`.
    inputs     = Column(Text, nullable=False, default="{}")
    # The person's own tightening of the manifest's effects, as JSON
    # `{effect: "ask"|"never"|"allow"}` — `allow` only where the manifest
    # says `ask` (`D-2026-10-22-01` §3); never looser than the file.
    grants     = Column(Text, nullable=False, default="{}")
    # on · paused · attention (`HIRE_STATUSES`, `src/agents/hires.py`).
    status     = Column(String, nullable=False, default="on")
    # Why, when the status is `attention` — one sentence a person can act on.
    attention  = Column(Text, nullable=True)
    # The IANA zone its times mean.
    tz_name    = Column(String, nullable=True)
    # `D-2026-10-22-01` §8: pinned to one of the person's projects, or NULL.
    project    = Column(String, nullable=True)
    # `P24-05`. The agent's own memory: what its last runs carried forward.
    notebook   = Column(Text, nullable=True)


class AgentHireTask(Base):
    """Which tasks a hire compiled to — one per trigger."""
    __tablename__ = "agent_hire_tasks"

    task_id = Column(String, ForeignKey("scheduled_tasks.id", ondelete="CASCADE"),
                     primary_key=True)
    hire_id = Column(String, ForeignKey("agent_hires.id", ondelete="CASCADE"),
                     nullable=False, index=True)
    # The trigger's position in the manifest, so a recompile replaces like for like.
    trigger = Column(Integer, nullable=False, default=0)


class PersonNetworks(TimestampMixin, Base):
    """`B1475`, `D-2026-10-25-04` §5. The networks one person declared for
    their own runs, as the JSON list `src/networks.py` reads (`name`, `hosts`,
    `cidrs`, `trust`, `enabled`, `notes`, and `login`: the id of an item in
    that person's own vault). One row per account (`account_of`). Read only
    while an admin has per-person networks on (`networks_per_person`)."""
    __tablename__ = "person_networks"

    account  = Column(String, primary_key=True)
    networks = Column(Text, nullable=False, default="[]")


class InfraEntry(TimestampMixin, Base):
    """`B2720`. One thing on a person's own map of their infrastructure
    (`src/infra.py`): a machine, or a service on one by port, and what it runs
    inside. Filed under the account (`account_of`), as `person_networks` is.
    `login` is the id of an item in that person's own vault, never anything in
    it. `links` (JSON, `{to, label}`) is what it is connected to in the drawing
    and `x`, `y` where the person put it there. `seen` is what the last check
    found, as JSON. New table: `create_all` is its migration."""
    __tablename__ = "infra_entries"
    __table_args__ = (UniqueConstraint("account", "name_key", name="uq_infra_entry_name"),)

    id = Column(String, primary_key=True, index=True)
    account = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    name_key = Column(String, nullable=False)              # the name, casefolded: one of each per person
    address = Column(String, nullable=False, default="")   # an address or a host name; "" is its parent's
    port = Column(Integer, nullable=True)
    scheme = Column(String, nullable=False, default="")    # https | http | tcp; "" is found out
    path = Column(String, nullable=False, default="")      # the page a check asks for
    inside_id = Column(String, nullable=True)              # the entry it runs inside
    kind = Column(String, nullable=False, default="")
    links = Column(Text, nullable=False, default="[]")
    login = Column(String, nullable=False, default="")
    notes = Column(Text, nullable=False, default="")
    source = Column(String, nullable=False, default="settings")
    seen = Column(Text, nullable=True)
    x = Column(Float, nullable=True)
    y = Column(Float, nullable=True)


class InfraZones(TimestampMixin, Base):
    """`B2788`. What is known of the network under a person's zones (`src/zones.py`),
    as JSON: `done`, the drawing it was last brought to; `found`, what the last
    check got through; `by_hand`, what a plan left for them, by zone. `account` is ""
    for the install's own zones. New table: `create_all` is its migration."""
    __tablename__ = "infra_zones"

    account = Column(String, primary_key=True)
    done = Column(Text, nullable=False, default="{}")
    found = Column(Text, nullable=False, default="{}")
    by_hand = Column(Text, nullable=False, default="{}")


class InfraChange(TimestampMixin, Base):
    """`B2720`. One change to a person's map, or one that waits for their yes
    (`state` `proposed`): who made it, by which door and in which
    chat, and the entries before and after as JSON. What `infra.undo`
    reads. New table: `create_all` is its migration."""
    __tablename__ = "infra_changes"

    id = Column(String, primary_key=True, index=True)
    account = Column(String, nullable=False, index=True)
    action = Column(String, nullable=False)                # add | update | remove
    name = Column(String, nullable=False)
    before = Column(Text, nullable=False, default="[]")
    after = Column(Text, nullable=False, default="[]")
    by = Column(String, nullable=False, default="you")     # you | apollo
    via = Column(String, nullable=False, default="settings")
    state = Column(String, nullable=False, default="applied")
    session_id = Column(String, nullable=True)


class InfraPlan(TimestampMixin, Base):
    """`B2727`. One plan a person approved for their infrastructure: the plan
    as approved, the card they said yes to, what each step answered, and what
    it put on their map (`src/infra_plan.py`). Never a login's value: a plan
    says `{secret}`, and what came back is scrubbed. New table: `create_all`
    is its migration."""
    __tablename__ = "infra_plans"

    id = Column(String, primary_key=True, index=True)
    account = Column(String, nullable=False, index=True)
    session_id = Column(String, nullable=True)
    title = Column(String, nullable=False)
    plan = Column(Text, nullable=False)
    card = Column(Text, nullable=False, default="{}")
    results = Column(Text, nullable=False, default="[]")
    saved = Column(Text, nullable=False, default="{}")     # plain ids a later undo needs
    made = Column(Text, nullable=False, default="[]")      # infra_changes ids
    state = Column(String, nullable=False, default="running")   # infra_plan.STATES
    said = Column(Text, nullable=False, default="")


class InfraConsole(TimestampMixin, Base):
    """`B2794`. The console of one thing on a person's map (`src/consoles.py`):
    how it is reached, the key kept for the way there, what answered when a
    person set it up, and what Apollo may do on it. No secret: the logins are
    the ones linked to the things. New table: `create_all` is its migration."""
    __tablename__ = "infra_consoles"

    entry_id = Column(String, primary_key=True)            # infra_entries.id: the thing it is the console of
    account = Column(String, nullable=False, index=True)
    way = Column(Text, nullable=False)                     # JSON: {way: ssh, via, port, suffix, first, host_key, classical}
    #                                                        or {way: serial, device, baud}
    family = Column(String, nullable=False)                # console_words.FAMILIES
    apollo = Column(String, nullable=False, default="look")    # consoles.APOLLO: nothing | look | change
    open_prompt = Column(Boolean, nullable=False, default=False)   # a person said it never asks for a login
    twin = Column(Boolean, nullable=False, default=False)  # a spare to rehearse on
    facts = Column(Text, nullable=False, default="{}")     # name, serial, model, version, as it answered
    tested_at = Column(DateTime, nullable=True)


class InfraCommandLine(TimestampMixin, Base):
    """`B2911`. The command line of one thing on a person's map, over SSH on an
    ordinary network (`src/command_lines.py`): the key a person compared, what
    answered, and what Apollo may do there. No secret: the login is the one linked
    to the thing. New table: `create_all` is its migration."""
    __tablename__ = "infra_command_lines"

    entry_id = Column(String, primary_key=True)            # infra_entries.id
    account = Column(String, nullable=False, index=True)
    way = Column(Text, nullable=False)                     # JSON: {at, port, host_key, classical}
    family = Column(String, nullable=False, default="show")     # console_words.FAMILIES, as its prompt says
    apollo = Column(String, nullable=False, default="look")     # consoles.APOLLO: nothing | look | change
    facts = Column(Text, nullable=False, default="{}")     # name, model, version, os (cli_dialects), timer
    tested_at = Column(DateTime, nullable=True)


class InfraConfigCopy(TimestampMixin, Base):
    """`B2916`. One kept copy of a switch's, router's or firewall's configuration
    (`src/config_copies.py`). It holds password hashes and keys, so it is sealed at rest;
    an admin at a screen may read it whole, and a model never. New table: `create_all`
    is its migration."""
    __tablename__ = "infra_config_copies"

    id = Column(String, primary_key=True)
    account = Column(String, nullable=False, index=True)
    entry_id = Column(String, nullable=False, index=True)      # infra_entries.id
    taken_at = Column(DateTime, nullable=False)
    seen_at = Column(DateTime, nullable=False)                 # last looked at and still this
    why = Column(String, nullable=False)                       # config_copies.WHY
    digest = Column(String, nullable=False)
    lines = Column(Integer, nullable=False, default=0)
    sealed = Column(EncryptedText, nullable=False)


class InfraRehearsal(TimestampMixin, Base):
    """`B2796`. One rehearsal Pantheon ran on a spare (`src/console_trials.py`):
    the exact lines, on which device, and how each part ended. A change to the
    real one stands on it, and only on it. New table: `create_all` is its
    migration."""
    __tablename__ = "infra_rehearsals"

    id = Column(String, primary_key=True, index=True)
    account = Column(String, nullable=False, index=True)
    digest = Column(String, nullable=False, index=True)    # of the lines, the undo, the checks and what they ran on
    title = Column(String, nullable=False)
    passed = Column(Boolean, nullable=False, default=False)
    said = Column(Text, nullable=False, default="[]")      # JSON: {said: what each part answered, did: what each step changed}


class GitIdentity(TimestampMixin, Base):
    """`P25-02`. Who a person's commits say they are. One row per account
    (`workstation_access.account_of`: one person, one spelling)."""
    __tablename__ = "git_identities"

    account = Column(String, primary_key=True)
    name    = Column(String, nullable=False)
    email   = Column(String, nullable=False)


class GitCredential(TimestampMixin, Base):
    """`P25-02`. A person's token for one git host, encrypted
    (`src/secret_storage.py`). Never sent back: the routes say only that one
    is set, for which host, as whom and since when."""
    __tablename__ = "git_credentials"

    id       = Column(String, primary_key=True)
    account  = Column(String, nullable=False, index=True)
    host     = Column(String, nullable=False)
    username = Column(String, nullable=False)
    token    = Column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint('account', 'host', name='uq_git_credentials_account_host'),
    )


class VaultKey(TimestampMixin, Base):
    """`P27-03`. Each person's own vault key, wrapped by the server's
    (`src/secret_storage.py`): a copy of the database without the key file
    reads none of anyone's logins, and one person's key opens no one else's."""
    __tablename__ = "vault_keys"

    account      = Column(String, primary_key=True)
    wrapped      = Column(Text, nullable=False)
    idle_minutes = Column(Integer, nullable=False, default=0)


class VaultItem(TimestampMixin, Base):
    """`P27-03`. One thing in a person's vault: a login, a key or a secret
    note. The label and the addresses are in the clear — they are how the
    person and the agent name it, and how a page's origin is checked against
    it; everything else is encrypted with the person's own key. Never sent to
    the model; used by reference (`P27-06`, `P27-07`)."""
    __tablename__ = "vault_items"

    id            = Column(String, primary_key=True)
    account       = Column(String, nullable=False, index=True)
    kind          = Column(String, nullable=False, default="login")
    label         = Column(String, nullable=False)
    addresses     = Column(Text, nullable=False, default="[]")
    sealed        = Column(Text, nullable=False)
    agent_account = Column(Boolean, nullable=False, default=False)
    use           = Column(String, nullable=False, default="ask")
    # `P27-09`. Which of the person's agents may use it: a JSON list of agent
    # ids (`chat` is the plain chat), or `[]` for every one of them.
    agents        = Column(Text, nullable=False, default="[]")
    # `P27-04`. `{name: address}` for an address only the person's network
    # knows, and `{origin: {sha256, pem, subject}}` for a certificate the
    # person pinned on testing it. Neither is a secret.
    mapped        = Column(Text, nullable=False, default="{}")
    pins          = Column(Text, nullable=False, default="{}")
    last_used_at  = Column(DateTime, nullable=True)
    last_used_by  = Column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint('account', 'label', name='uq_vault_items_account_label'),
    )


class DesignSystem(TimestampMixin, Base):
    """`P26-05`. A palette, type, spacing, radii and a sentence of voice
    (`src/design_systems.py`), the person's own. A *project* system is also
    written into that project as `design/systems/<slug>.tokens.json`."""
    __tablename__ = "design_systems"

    id      = Column(String, primary_key=True)
    account = Column(String, nullable=False, index=True)
    name    = Column(String, nullable=False)
    scope   = Column(String, nullable=False, default="project")
    project = Column(Text, nullable=True)
    tokens  = Column(Text, nullable=False, default="{}")


class DesignShare(TimestampMixin, Base):
    """`P26-09`. The studio's one sharing table: a design (`kind` "design",
    `ref` its slug in the owner's `project`) or a design system (`kind`
    "system", `ref` its id), shared by its owner with one other account as
    viewer, commenter or editor. Read in one place, `src/design_access.py`;
    a new table only, so `init_db`'s `create_all` is the whole migration.
    `B2492`: a note (`kind` "note", `ref` its id, `project` empty) shared as
    viewer or editor, read in `src/note_access.py`."""
    __tablename__ = "design_shares"

    id      = Column(String, primary_key=True)
    kind    = Column(String, nullable=False)
    owner   = Column(String, nullable=False, index=True)
    owner_id = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    project = Column(Text, nullable=False, default="")
    ref     = Column(String, nullable=False)
    name    = Column(String, nullable=False, default="")
    invitee = Column(String, nullable=False, index=True)
    invitee_id = Column(String(36), nullable=True, index=True)  # `B2551`: the invitee's account id
    role    = Column(String, nullable=False, default="viewer")

    __table_args__ = (
        UniqueConstraint('kind', 'owner', 'project', 'ref', 'invitee', name='uq_design_shares_item_invitee'),
    )


class DesignNote(TimestampMixin, Base):
    """`P26-09`. A note on a design or a design system, with its author — the
    owner's, an editor's or a commenter's. A note is a note: it changes no
    file. The design is named as a share names it (`kind`, `owner`, `project`,
    `ref`); `selector` is the element it is about, when one was picked."""
    __tablename__ = "design_notes"

    id       = Column(String, primary_key=True)
    kind     = Column(String, nullable=False)
    owner    = Column(String, nullable=False, index=True)
    owner_id = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    project  = Column(Text, nullable=False, default="")
    ref      = Column(String, nullable=False, index=True)
    author   = Column(String, nullable=False)
    text     = Column(Text, nullable=False)
    selector = Column(Text, nullable=True)


class AgentRunReport(Base):
    """`P24-06`. What one finished run of a hire left behind."""
    __tablename__ = "agent_run_reports"

    run_id     = Column(String, ForeignKey("task_runs.id", ondelete="CASCADE"),
                        primary_key=True)
    hire_id    = Column(String, ForeignKey("agent_hires.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow_naive, nullable=False)
    # JSON: {answer, read, wrote, refused, asked, carried, contract}
    report     = Column(Text, nullable=False)

    __table_args__ = (
        Index('ix_agent_run_reports_hire', 'hire_id', 'created_at'),
    )


class LeaderLease(Base):
    """`B2459`. Which copy of Pantheon runs the work only one copy may run.

    The scheduled-task runner, the email pollers and the nightly sweeps each
    assume they are the only one: two copies of the app on one database would
    send a scheduled mail twice and run a task twice. So with more than one
    copy, one of them holds this lease and runs that work, renews it every few
    seconds, and gives it up when it stops; a copy that finds the lease run out
    takes it (`src/leader.py`). One row per lease, by name.

    On SQLite there is one copy by definition and the lease is not used. A new
    table, so `init_db`'s `create_all` is its whole migration.
    """
    __tablename__ = "leader_leases"

    name       = Column(String, primary_key=True)
    #: The copy holding it: its host name, process and a random tag.
    holder     = Column(String, nullable=False)
    #: UTC. Past this, any copy may take it.
    expires_at = Column(DateTime, nullable=False)
    #: UTC. When the holder first took it, so a hand-over shows in the row.
    since      = Column(DateTime, nullable=False)
    #: `B2463`. Where the other copies reach the holder (`http://10.0.3.7:7000`),
    #: so a request only it can answer, about a task it is running, goes to it.
    address    = Column(String, nullable=True)


class AutoApproveAcceptance(Base):
    """`B1703` / `D-2026-10-30-01`. One person accepting Auto-approve's risk.

    The owner: *"Auto-Approve should be appropriately 'warned' and the user
    accepting that risk by enabling it (or 'proceed to auto-approve') — then
    that's on them."* So every way a step stops being asked about — a chat
    set to Auto, a hire whose *allow* effects run after outside content — is
    on only while a row here says who accepted which warning, when, and for
    which chat or hire (`src/approval_mode.py` reads it; no row, the gate
    stays). One table for both subjects, because it is one act.

    **A record, not a switch.** Turning a gate back on stamps `withdrawn_at`
    rather than deleting the row, so what a person accepted stays answerable
    after they stopped; a later acceptance is a new row. `warning` is the
    words they read and `warning_id` their hash (`approval_mode.warning_id`),
    so an acceptance names its warning even after a release rewords it.

    No foreign key: `subject_id` is a chat (`sessions.id`) or a hire
    (`agent_hires.id`), and a record of what someone accepted outliving the
    thing it was for is the point of keeping it. A new table, so
    `init_db`'s `create_all` is its whole migration (`Law 14`, as for
    `agent_hires`).
    """
    __tablename__ = "auto_approve_acceptances"

    id          = Column(String, primary_key=True)
    #: `chat`, `hire` or `workstation` (`src.approval_mode.SUBJECTS`; a
    #: workstation's `subject_id` is its person, `B1725`).
    subject     = Column(String, nullable=False)
    subject_id  = Column(String, nullable=False)
    #: The person, as signed in.
    accepted_by = Column(String, nullable=False)
    accepted_at = Column(DateTime, default=utcnow_naive, nullable=False)
    warning_id  = Column(String, nullable=False)
    warning     = Column(Text, nullable=False)
    #: A hire's: the effects the warning named, as a JSON list — what runs
    #: unasked after outside content on this acceptance. `[]` for a chat,
    #: whose warning is about everything the chat can do.
    effects     = Column(Text, nullable=False, default="[]")
    withdrawn_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index('ix_auto_approve_acceptances_subject', 'subject', 'subject_id', 'accepted_at'),
    )


class ApolloTask(TimestampMixin, Base):
    """Apollo's unit of work: one goal or errand a person handed Apollo.

    The outline (`pantheon/assistant-chat-outline`, settled calls 3, 8 and 9):
    a task is its own record with a state, a next step and the one question
    it is stuck on; each goal is run by a **lead agent** from the roster; and
    the person sets a goal's budget under an admin cap that applies only to
    API-billed models. The work itself runs as a hire of the lead agent, so a
    task's runs are `ScheduledTask` runs (zones, retries, the run log, one run
    at a time) and never a second scheduler.

    `space_id` is the space the task lives in (phase 3, Spaces). NULL is the
    person's top layer. It is a column now so Spaces needs no ALTER.

    A new table, so `init_db`'s `create_all` is its whole migration.
    """
    __tablename__ = "apollo_tasks"

    id          = Column(String, primary_key=True)
    owner       = Column(String, nullable=False, index=True)
    space_id    = Column(String, nullable=True, index=True)
    parent_id   = Column(String, nullable=True, index=True)
    title       = Column(String, nullable=False)
    brief       = Column(Text, nullable=True)
    #: The kind of work, in a few words ("mail reply", "cert renewal"). Trust
    #: is earned per kind (phase 4), so it is recorded from the first task.
    kind        = Column(String, nullable=True)
    #: `working` | `needs_you` | `waiting` | `done` (`src.apollo.tasks.STATES`).
    state       = Column(String, nullable=False, default="working")
    next_step   = Column(Text, nullable=True)
    question    = Column(Text, nullable=True)
    outcome     = Column(Text, nullable=True)
    lead_agent  = Column(String, nullable=True)
    hire_id     = Column(String, nullable=True, index=True)
    #: The task chat: an Agent-mode chat bound to this task's lead agent.
    session_id  = Column(String, nullable=True)
    #: Tokens this goal may spend on API-billed models; NULL is the admin cap.
    budget_tokens = Column(Integer, nullable=True)
    spent_tokens  = Column(Integer, nullable=False, default=0)
    #: Who started it: `person` or `apollo`.
    started_by  = Column(String, nullable=False, default="person")
    done_at     = Column(DateTime, nullable=True)
    #: The model the person picked for the goal, and where it is served. Kept
    #: on the goal itself (its root), and every agent on the goal runs on it
    #: (`src.apollo.runs.goal_model`). NULL: the goal runs on Apollo's model.
    model        = Column(String, nullable=True)
    endpoint_url = Column(String, nullable=True)
    #: `B2429`. The labels a goal made under labels carries (Apollo had read
    #: labeled content, `src/apollo/label_scope.py`), or NULL. Its chat holds
    #: the same labels, and its brief, next step, question and outcome are
    #: sealed with that chat's key.
    label_set   = Column(String, nullable=True)
    sealed      = Column(Boolean, nullable=False, default=False, server_default=false())
    #: Why a task that reads Needs you is asking (`src.apollo.tasks.ASK_KINDS`):
    #: `needs_info`, `destructive`, `design_shift` or `run_stopped`. NULL on a
    #: task that isn't asking, and on one the person put there themselves.
    ask_kind    = Column(String, nullable=True)
    #: A restart the person requested after this exact aborted attempt.
    #: Never a report or a reason to launch a run on its own.
    restart_after_run = Column(String, nullable=True)
    #: Stop can supersede that request before a new run exists. A second
    #: restart of the same abort must have a distinct dispatch identity.
    restart_id = Column(String, nullable=True)
    #: `B2567`. The member of a group space's group a goal in it is handed
    #: to (an account id), who answers, starts, stops and finishes it there
    #: (`src/apollo/group_spaces.py`). NULL: the keeper's alone, as before.
    #: Added by `_migrate_add_goal_handoff_column`.
    handed_to_id = Column(String(36), nullable=True, index=True)

    __table_args__ = (
        Index('ix_apollo_tasks_owner_state', 'owner', 'state', 'updated_at'),
    )


class ApolloNote(TimestampMixin, Base):
    """Apollo's notebook: its working state, kept apart from what it knows.

    Settled call 7: facts and rules go to Brain; working state goes here.
    `open_loop` is something owed or promised, `talked_through` is a thing the
    person already discussed (so a briefing never brings it back as news), and
    `working` is a note to itself. A new table (`create_all` is its migration).
    """
    __tablename__ = "apollo_notes"

    id        = Column(String, primary_key=True)
    owner     = Column(String, nullable=False, index=True)
    space_id  = Column(String, nullable=True, index=True)
    kind      = Column(String, nullable=False, default="working")
    text      = Column(Text, nullable=False)
    #: `open` | `settled` | `dropped`.
    state     = Column(String, nullable=False, default="open")
    task_id   = Column(String, nullable=True)

    __table_args__ = (
        Index('ix_apollo_notes_owner_kind', 'owner', 'kind', 'updated_at'),
    )


class ApolloPassback(TimestampMixin, Base):
    """`B3010`. A message the person typed to an agent that was for Apollo:
    where it was typed, where it went and what became of it
    (`src/apollo/passback.py`). The words are the chats' own; they are kept
    here only while a message that has no row in a chat waits to be sent.
    A new table (`create_all` is its migration)."""
    __tablename__ = "apollo_passbacks"

    id              = Column(String, primary_key=True)
    owner           = Column(String, nullable=False, index=True)
    from_session    = Column(String, nullable=True, index=True)
    from_message_id = Column(String, nullable=True)
    agent_id        = Column(String, nullable=True)
    agent_name      = Column(String, nullable=False, default="")
    task_id         = Column(String, nullable=True)
    space_id        = Column(String, nullable=True)
    to_session      = Column(String, nullable=True)
    to_message_id   = Column(String, nullable=True)
    #: `whole`, or `part` when the agent does its own part of it.
    part            = Column(String, nullable=False, default="whole")
    #: `passback.STATES`.
    state           = Column(String, nullable=False)
    why             = Column(Text, nullable=True)
    #: How it was typed (which door, which switches were on), as JSON, so it
    #: can be given back to the agent the same way.
    how             = Column(Text, nullable=True)
    words           = Column(Text, nullable=True)
    run_id          = Column(String, nullable=True)
    #: The goals Apollo started for it, as a JSON list of ids.
    goals           = Column(Text, nullable=True)


class ApolloSpace(TimestampMixin, Base):
    """One of a person's spaces: an area of work or life under Apollo's top layer.

    The outline (*Spaces: layered chats and projects*, settled calls 11-13): a
    space holds its own tasks, notebook, memory and Apollo chat; a sub-space
    sees its parent; a grant gives one space read of another; an airgapped
    space shares nothing in or out, and may be pinned to local models. Every
    rule is enforced in `src/apollo/spaces.py`, on the server.

    `session_id` is the space's own Apollo chat, made the first time it is
    opened. A new table (`create_all` is its migration).
    """
    __tablename__ = "apollo_spaces"

    id         = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    owner_id   = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    parent_id  = Column(String, nullable=True, index=True)
    name       = Column(String, nullable=False)
    airgapped  = Column(Boolean, nullable=False, default=False)
    local_only = Column(Boolean, nullable=False, default=False)
    session_id = Column(String, nullable=True, index=True)


class ApolloGrant(TimestampMixin, Base):
    """One space's read of another, one way: `reader_id` may read `source_id`'s
    `scope` (memory, files or outcomes). Read only, listed on both spaces,
    logged on each use (`ApolloGrantUse`), revoked by setting `revoked_at`."""
    __tablename__ = "apollo_grants"

    id         = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    reader_id  = Column(String, nullable=False, index=True)
    source_id  = Column(String, nullable=False, index=True)
    scope      = Column(String, nullable=False)
    revoked_at = Column(DateTime, nullable=True)


class ApolloGrantUse(Base):
    """One use of a grant: when, and what it read (in a few words)."""
    __tablename__ = "apollo_grant_uses"

    id       = Column(String, primary_key=True)
    owner    = Column(String, nullable=False, index=True)
    grant_id = Column(String, nullable=False, index=True)
    what     = Column(String, nullable=False)
    used_at  = Column(DateTime, nullable=False, default=utcnow_naive)


class ReasoningCacheEntry(TimestampMixin, Base):
    """One reasoning cache entry (`src/reasoning_cache`): a finished run kept
    as code a small model can rerun for the next request of its kind.

    Per person and per `scope` (a chat, an Apollo space, a scheduled task, a
    hired agent), and never read outside both: one person's entry never answers
    another, and an airgapped space's entries never leave it. `status` is
    `shadow` (checked against the model, never served), `live` (served to a
    person who chose Live) or `retired` (kept for the Cache page, never used).
    `tools` are the read-only tools its code may call, and no others. A new
    table (`create_all` is its migration)."""
    __tablename__ = "reasoning_cache_entries"

    id            = Column(String, primary_key=True)
    owner         = Column(String, nullable=False, index=True)
    scope         = Column(String, nullable=False, index=True)
    applies_when  = Column(Text, nullable=False, default="")
    request       = Column(Text, nullable=False, default="")
    answer        = Column(Text, nullable=False, default="")
    embedding     = Column(Text, nullable=False, default="[]")
    parameters    = Column(Text, nullable=False, default="[]")
    code          = Column(Text, nullable=False)
    root          = Column(String, nullable=False, default="solve")
    tools         = Column(Text, nullable=False, default="[]")
    status        = Column(String, nullable=False, default="shadow")
    agreements    = Column(Integer, nullable=False, default=0)
    disagreements = Column(Integer, nullable=False, default=0)
    served        = Column(Integer, nullable=False, default=0)
    tokens_saved  = Column(Integer, nullable=False, default=0)
    source_tokens = Column(Integer, nullable=False, default=0)
    builder_model = Column(String, nullable=True)
    #: The embedder `embedding` came from (`roles.embed`); a different one
    #: re-embeds `request` before comparing, since vectors from two embedders
    #: share no space.
    embedder      = Column(String, nullable=True)
    #: The target model the entry earned its agreements with; another one sends
    #: a Live entry back to Shadow to earn them again.
    target_model  = Column(String, nullable=True)
    retired_why   = Column(Text, nullable=True)
    last_used_at  = Column(DateTime, nullable=True)

    __table_args__ = (
        Index('ix_reasoning_cache_owner_scope_status', 'owner', 'scope', 'status'),
    )


class ReasoningCacheSeen(Base):
    """`B2242`. A chat request the reasoning cache has seen once and not yet
    built from (`store.note_request`). A chat turn is built from only when a
    request close to one of these comes back, so the cache learns the kinds of
    request a person repeats, on its own, and nothing they asked only once.
    Per person and per scope, like the entries; at most `store.SEEN_LIMIT`
    rows each, oldest dropped first. A new table (`create_all` is its
    migration)."""
    __tablename__ = "reasoning_cache_seen"

    id         = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    scope      = Column(String, nullable=False, index=True)
    request    = Column(Text, nullable=False, default="")
    embedding  = Column(Text, nullable=False, default="[]")
    embedder   = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class ApolloVoice(Base):
    """Apollo's dials per person (phase 4, `src/apollo/voice.py`): warmth
    (terse to warm) and play (dry to playful), -2 to 2, the preset they came
    from, and every change, the person's and Apollo's nudges, so each one can
    be shown and undone. A new table (`create_all` is its migration)."""
    __tablename__ = "apollo_voices"

    owner   = Column(String, primary_key=True)
    warmth  = Column(Integer, nullable=False, default=0)
    play    = Column(Integer, nullable=False, default=0)
    preset  = Column(String, nullable=True)
    changes = Column(Text, nullable=False, default="[]")


class ApolloAdapt(Base):
    """How far Apollo adapts on its own, per person (`src/apollo/adapts.py`):
    whether it may nudge its voice from the person's reactions, and whether it
    offers and uses "just do it" for a kind of work. Both are on until the
    person turns one off in the pane (the owner's call, 2026-11-26: "Keep
    both, add an off switch"). No row reads as both on. A new table
    (`create_all` is its migration)."""
    __tablename__ = "apollo_adapts"

    owner        = Column(String, primary_key=True)
    voice_nudges = Column(Boolean, nullable=False, default=True)
    just_do_it   = Column(Boolean, nullable=False, default=True)
    updated_at   = Column(DateTime, nullable=True)


class ApolloFleetLink(Base):
    """How a child Apollo task came to be (phase 5, the fleet): who handed it
    on, as what (`delegate`, `ask`, `review`), who reviews it, and the ceiling
    its lead is held to — the delegating lead's tools, nevers and asks, so a
    delegate never gets more than the agent that handed it the work.

    A task the person or Apollo started has no row. A new table, so
    `create_all` is its whole migration.
    """
    __tablename__ = "apollo_fleet_links"

    task_id    = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    goal_id    = Column(String, nullable=False, index=True)
    from_agent = Column(String, nullable=True)
    via        = Column(String, nullable=False, default="delegate")
    #: An agent id, `person`, or NULL for no review.
    review_by  = Column(String, nullable=True)
    #: NULL, `in_review`, `passed` or `done`.
    stage      = Column(String, nullable=True)
    rounds     = Column(Integer, nullable=False, default=0)
    #: JSON `{tools, never, ask}`.
    ceiling    = Column(Text, nullable=True)


class CodeChildSession(Base):
    """A sub-task the Code window's chat handed to a child session
    (`code-ide` P9, `B2329`). The child is an Apollo task on the fleet engine
    (`src/apollo/fleet.py`), so the depth and fan-out limits, the narrowing
    and the report up are the fleet's own; this row adds only what the fleet
    doesn't hold: which chat handed it on, which project it works in (as the
    workstation names it), and which kind of child it is (`general` or
    `explore`). A new table, so `create_all` is its whole migration."""
    __tablename__ = "code_child_sessions"

    task_id     = Column(String, primary_key=True)
    owner       = Column(String, nullable=False, index=True)
    #: The Code chat that handed it on.
    session_id  = Column(String, nullable=False, index=True)
    #: The fleet goal standing for that chat (`ApolloTask.kind == "code"`).
    goal_id     = Column(String, nullable=False, index=True)
    agent       = Column(String, nullable=False, default="general")
    description = Column(String, nullable=True)
    #: The project, as the workstation names it; NULL for no project.
    workspace   = Column(Text, nullable=True)
    created_at  = Column(DateTime, nullable=False, default=utcnow_naive)


class CodeGoalBinding(Base):
    """One of a person's Apollo goals bound to a project in their workstation
    (`code-ide` P11, `B2331`): the goal's leads and every teammate under them
    work in that project, so each write they make lands in the Code window's
    checkpoints, its review pane and its undo, as the Code chat's own do. One
    project per goal; binding again moves it. A new table, so `create_all` is
    its whole migration."""
    __tablename__ = "code_goal_bindings"

    goal_id    = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    #: The project, as the workstation names it.
    workspace  = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class ApolloMessage(Base):
    """One typed message on a goal's log (phase 5): `ask`, `delegate`,
    `review`, `report` or `escalate`, from one agent (or the person) to
    another. `task_id` is the task it was said on; `child_id` the task it
    made or came from. A report is unseen by its task's lead until a run of
    that lead is handed it (`seen_at`)."""
    __tablename__ = "apollo_messages"

    id         = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    goal_id    = Column(String, nullable=False, index=True)
    task_id    = Column(String, nullable=False, index=True)
    kind       = Column(String, nullable=False)
    from_agent = Column(String, nullable=True)
    to_agent   = Column(String, nullable=True)
    body       = Column(Text, nullable=True)
    child_id   = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    seen_at    = Column(DateTime, nullable=True)
    #: `B2429`. Sealed with its task's chat key when its task carries labels.
    sealed     = Column(Boolean, nullable=False, default=False, server_default=false())


class ApolloProgress(Base):
    """What a goal's board shows of the work itself (`src/apollo/progress.py`):
    the plan its lead wrote and ticks off (`update_plan`), the tokens its runs
    put through the model whatever the model costs, and what the person said
    that its lead's next run has not read yet.

    The owner's test (2026-11-25): a goal "shows Working with 0 tokens, the
    plan is just the goal". The lead's plan was kept nowhere, and tokens were
    counted only as spend on a paid model, so a local run read 0 for ever.
    One row per Apollo task, made on its first write. A new table, so
    `create_all` is its whole migration.
    """
    __tablename__ = "apollo_progress"

    task_id    = Column(String, primary_key=True)
    owner      = Column(String, nullable=False, index=True)
    #: The lead's checklist as it last wrote it: markdown, `- [ ]` / `- [x]`.
    plan       = Column(Text, nullable=True)
    plan_at    = Column(DateTime, nullable=True)
    #: Tokens every run of this task put through its model, local or paid.
    tokens_in  = Column(Integer, nullable=False, default=0)
    tokens_out = Column(Integer, nullable=False, default=0)
    runs       = Column(Integer, nullable=False, default=0)
    #: The person's words its lead's next run is handed, then cleared.
    said       = Column(Text, nullable=True)
    #: Whether a run of the lead has been handed `said` yet. A run that was
    #: already going when the person spoke lands without having read it.
    said_read  = Column(Boolean, nullable=False, default=False)
    #: The question `said` answers. The lead wrote it, perhaps after reading a
    #: page, so it goes back to the lead as outside content, apart from `said`.
    asked      = Column(Text, nullable=True)
    #: Why no run is going when that isn't the lead's doing (queued, parked).
    note       = Column(Text, nullable=True)
    #: The last run of the lead whose report was taken (`runs.report_landed`).
    #: A goal that reads Working after it is owed its next run (`runs.settle`).
    landed_run = Column(String, nullable=True)
    updated_at = Column(DateTime, nullable=True)
    #: `B2429`. Sealed with its task's chat key when its task carries labels.
    sealed     = Column(Boolean, nullable=False, default=False, server_default=false())
    #: How many times the lead has been sent back to its own plan since the
    #: person last spoke (`src.apollo.runs.keep_going`), how many of those
    #: in a row ticked no step, and how many steps were ticked at the last.
    kept_going      = Column(Integer, nullable=False, default=0, server_default="0")
    kept_going_idle = Column(Integer, nullable=False, default=0, server_default="0")
    kept_going_done = Column(Integer, nullable=False, default=0, server_default="0")


class ApolloAgentProposal(Base):
    """A missing agent (phase 5b, `src/apollo/gaps.py`): the gap a lead found
    on one person's goal, the draft made for it, its proof run, and an admin's
    decision. Only an approved one reaches anyone else, through the platform
    layer of the catalogue. A new table, so `create_all` is its whole
    migration."""
    __tablename__ = "apollo_agent_proposals"

    id          = Column(String, primary_key=True)
    owner       = Column(String, nullable=False, index=True)
    task_id     = Column(String, nullable=True)
    from_agent  = Column(String, nullable=True)
    need        = Column(Text, nullable=False)
    why         = Column(Text, nullable=False)
    #: drafting, proving, waiting, published, rejected or failed.
    state       = Column(String, nullable=False, default="drafting", index=True)
    sentence    = Column(Text, nullable=True)
    agent_id    = Column(String, nullable=True)
    agent_name  = Column(String, nullable=True)
    version     = Column(String, nullable=True)
    #: The drafted `AGENT.md`, and its `evals.json`.
    text        = Column(Text, nullable=True)
    evals       = Column(Text, nullable=True)
    model       = Column(String, nullable=True)
    #: JSON: the proof run's row, as `src/agents/evals.py` writes it.
    proof       = Column(Text, nullable=True)
    badge       = Column(String, nullable=True)
    reviewer    = Column(String, nullable=True)
    review_note = Column(Text, nullable=True)
    created_at  = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at  = Column(DateTime, nullable=True)


class ApolloTrust(Base):
    """Trust per kind of work (phase 4, `src/apollo/trust.py`): for one person,
    one kind of Apollo task and one action, the run of clean Allows, and
    whether "just do it" is drafting, offered, or granted. A new table
    (`create_all` is its migration)."""
    __tablename__ = "apollo_trust"

    id          = Column(String, primary_key=True)
    owner       = Column(String, nullable=False, index=True)
    kind        = Column(String, nullable=False)
    tool        = Column(String, nullable=False)
    space_id    = Column(String, nullable=True)
    state       = Column(String, nullable=False, default="drafting")
    streak      = Column(Integer, nullable=False, default=0)
    allowed     = Column(Integer, nullable=False, default=0)
    denied      = Column(Integer, nullable=False, default=0)
    offered_at  = Column(DateTime, nullable=True)
    granted_at  = Column(DateTime, nullable=True)
    declined_at = Column(DateTime, nullable=True)
    updated_at  = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("owner", "kind", "tool", name="uq_apollo_trust_owner_kind_tool"),
    )


class ApolloRhythm(Base):
    """When Apollo speaks unasked, per person (phase 4, `src/apollo/rhythm.py`).

    `briefing_ids` are the person's briefings, in time order, as daily
    `ScheduledTask` rows bound to their Apollo; `checkin_task_id` is the one
    check-in task, looking every `checkin_hours` (0 is off). Quiet hours are
    local wall-clock `HH:MM`, read in Apollo's zone. `reported` is what Apollo
    last said about each thing, so a thing is news only once it changes. A new
    table (`create_all` is its migration)."""
    __tablename__ = "apollo_rhythms"

    owner           = Column(String, primary_key=True)
    briefing_ids    = Column(Text, nullable=False, default="[]")
    checkin_task_id = Column(String, nullable=True)
    checkin_hours   = Column(Integer, nullable=False, default=3)
    quiet_start     = Column(String, nullable=True)
    quiet_end       = Column(String, nullable=True)
    reported        = Column(Text, nullable=False, default="{}")
    last_spoke_at   = Column(DateTime, nullable=True)


# ── Groups (`B2553`) ──────────────────────────────────────────────────────────
# People working together (team collaboration plan, phase 2). Agent "Teams"
# keep that name (`src/agents/`); people form Groups. Members are kept by
# account id (`B2450`), never by name, so a rename changes nothing here and a
# new account with an old name is in no group. A member who leaves keeps their
# row with `left_at` set, so the group's history still names them (grayed);
# an erased account's row reads "Former member". New tables, so `create_all`
# is their whole migration. The rules are `src/groups.py`.


class Group(TimestampMixin, Base):
    """One group. `name` is unique among groups that are not archived, in any
    case. `created_by_id` is the account that made it, kept for the record;
    who runs it is its members' roles."""
    __tablename__ = "groups"

    id            = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name          = Column(String(80), nullable=False)
    description   = Column(Text, nullable=True)
    created_by_id = Column(String(36), nullable=True)
    archived_at   = Column(DateTime, nullable=True)
    # `B2556`: tokens a month the group's shared work may spend on paid
    # models, set by an admin; NULL is no group cap (each goal's cap still
    # holds). Local models are never counted (`src/group_budget.py`).
    budget_tokens = Column(Integer, nullable=True)


class GroupMember(Base):
    """A person in a group. `role` is `owner` (runs it, at least one while it
    is open), `manager` (adds and removes members) or `member`. `left_at` set
    means they are no longer in it."""
    __tablename__ = "group_members"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    group_id   = Column(String(36), ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    account_id = Column(String(36), nullable=False, index=True)
    role       = Column(String(16), nullable=False, default="member")
    joined_at  = Column(DateTime, nullable=False, default=utcnow_naive)
    left_at    = Column(DateTime, nullable=True)
    added_by_id = Column(String(36), nullable=True)

    __table_args__ = (UniqueConstraint("group_id", "account_id", name="uq_group_members_group_account"),)


class GroupLibraryItem(Base):
    """`B2568`. One entry of a group's library: an agent, a skill or a
    workflow a member offered the group (`src/group_library.py`), kept as the
    text it was offered as (`AGENT.md`, `SKILL.md`, or the workflow's file).
    `state` is `waiting` for a manager, `approved`, `declined` or `withdrawn`.
    Ids are permanent account ids. A new table (`create_all` is its
    migration)."""
    __tablename__ = "group_library_items"

    id          = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    group_id    = Column(String(36), ForeignKey("groups.id", ondelete="CASCADE"), nullable=False, index=True)
    kind        = Column(String(16), nullable=False)
    ref         = Column(String(120), nullable=False)
    name        = Column(String(200), nullable=False)
    text        = Column(Text, nullable=False)
    state       = Column(String(16), nullable=False, default="waiting", index=True)
    proposed_by = Column(String(36), nullable=True, index=True)
    proposed_at = Column(DateTime, nullable=False, default=utcnow_naive)
    decided_by  = Column(String(36), nullable=True)
    decided_at  = Column(DateTime, nullable=True)
    note        = Column(Text, nullable=True)


class CodeProject(Base):
    """`B2564`. Team collaboration plan, phase 8: a Code project its owner
    shared. The folder moved out of their own projects folder into one of its
    own, `<projects root>/group/<slug>` in the workstation
    (`workstation.protocol.SHARED_PROJECTS_DIR`), given to a Unix group of the
    people who edit it. Who may open it is the grants table's (`kind`
    "project", `ref` this id); the owner is an account id, so a rename moves
    nothing. New table, so `create_all` is its whole migration."""
    __tablename__ = "code_projects"

    id         = Column(String(36), primary_key=True)
    slug       = Column(String(40), nullable=False, unique=True)
    name       = Column(String(200), nullable=False, default="")
    path       = Column(Text, nullable=False)
    moved_from = Column(Text, nullable=False, default="")
    owner_id   = Column(String(36), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class CodeReviewRequest(Base):
    """`B2566`. Team collaboration plan, phase 8: one person asking another to
    review their change in a shared Code project (`src/code_reviews.py`).
    `files` is a JSON list of the project's paths; `state` is `open`,
    `approved`, `changes` or `withdrawn`. Both people are account ids, so a
    rename moves nothing and an erased person shows as "Former member"; what
    either wrote stays. New table, so `create_all` is its whole migration."""
    __tablename__ = "code_review_requests"

    id           = Column(String(36), primary_key=True)
    project_id   = Column(String(36), nullable=False, index=True)
    requester_id = Column(String(36), nullable=False, index=True)
    reviewer_id  = Column(String(36), nullable=False, index=True)
    files        = Column(Text, nullable=False, default="[]")
    note         = Column(Text, nullable=False, default="")
    state        = Column(String(16), nullable=False, default="open")
    answer       = Column(Text, nullable=False, default="")
    created_at   = Column(DateTime, nullable=False, default=utcnow_naive)
    answered_at  = Column(DateTime, nullable=True)


class WorkstationPair(Base):
    """`B2570`. Team collaboration plan, phase 10: a pair view. The owner of a
    workstation invited someone in a group with them to watch their screen;
    the guest joins or declines, and while joined the owner may hand them the
    mouse and keyboard (`control`) and take it back (`src/workstation_pairs.py`).
    `state` is `invited`, `joined`, `declined` or `ended`. Ids are permanent
    account ids. A new table (`create_all` is its migration)."""
    __tablename__ = "workstation_pairs"

    id            = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id      = Column(String(36), nullable=False, index=True)
    guest_id      = Column(String(36), nullable=False, index=True)
    group_id      = Column(String(36), nullable=True)
    state         = Column(String(16), nullable=False, default="invited", index=True)
    control       = Column(Boolean, nullable=False, default=False)
    invited_at    = Column(DateTime, nullable=False, default=utcnow_naive)
    joined_at     = Column(DateTime, nullable=True)
    control_since = Column(DateTime, nullable=True)
    ended_at      = Column(DateTime, nullable=True)


class WorkstationWatch(Base):
    """`B2570`. Who is looking at a workstation screen not their own, for the
    banner its owner sees: an admin watching (`kind` `admin`, audited as each
    watch starts) or a pair guest (`pair`). `last_seen` moves while they look;
    a mark older than `src.workstation_pairs.LAPSE_S` is nobody looking. One
    row per (screen, watcher, kind). A new table."""
    __tablename__ = "workstation_watches"
    __table_args__ = (UniqueConstraint("account_id", "watcher_id", "kind", name="uq_workstation_watch"),)

    id          = Column(Integer, primary_key=True, autoincrement=True)
    account_id  = Column(String(36), nullable=False, index=True)
    watcher_id  = Column(String(36), nullable=False, index=True)
    kind        = Column(String(8), nullable=False)
    first_seen  = Column(DateTime, nullable=False, default=utcnow_naive)
    last_seen   = Column(DateTime, nullable=False, default=utcnow_naive)


class Grant(Base):
    """`B2554`. Team collaboration plan, phase 3: who may reach one shared
    thing, and as what. The one table behind every share (`src/access.py`):
    a design (`kind` "design", `ref` its slug, `scope` its owner's project),
    a design system ("system", its id), a note ("note", its id) or a board
    ("board", its id). Owner and principal are account ids, never names, so a
    rename moves nothing; `principal_kind` is "account" or "group". `role` is
    `viewer`, `commenter`, `editor` or `manager` (the owner holds no row: the
    resource says whose it is). A grant past `expires_at` or with `revoked_at`
    set counts for nothing and is kept, so the access review can say when it
    stopped. New table, so `create_all` is its whole migration; the shares it
    replaces are moved in by `src.access.move_old_shares` at start."""
    __tablename__ = "grants"

    id             = Column(String(64), primary_key=True)
    kind           = Column(String(16), nullable=False, index=True)
    ref            = Column(String(255), nullable=False)
    scope          = Column(Text, nullable=False, default="")
    owner_id       = Column(String(36), nullable=False, index=True)
    principal_kind = Column(String(8), nullable=False, default="account")
    principal_id   = Column(String(36), nullable=False, index=True)
    role           = Column(String(16), nullable=False, default="viewer")
    label          = Column(String(200), nullable=False, default="")
    granted_by_id  = Column(String(36), nullable=True)
    created_at     = Column(DateTime, nullable=False, default=utcnow_naive)
    updated_at     = Column(DateTime, nullable=False, default=utcnow_naive)
    expires_at     = Column(DateTime, nullable=True)
    revoked_at     = Column(DateTime, nullable=True)

    __table_args__ = (Index("ix_grants_item", "kind", "ref", "owner_id"),)


class Notification(Base):
    """`B2555`. Team collaboration plan, phase 4: one line in one person's
    inbox (`src/notifications.py`). Filed by the recipient's account id, so a
    rename moves nothing and an erasure takes them all. `kind` is `mention`,
    `share` or another the producers name; `actor_id` is who did it (shown as
    "Former member" once that account is gone); `link` is a place in the app
    (`#/boards/...`) or empty. `deliver_after` holds a push or a mail while
    the person's quiet hours last; `delivered_at` says it has been sent or
    that there was nothing to send. New table, so `create_all` is its whole
    migration."""
    __tablename__ = "notifications"

    id           = Column(String(64), primary_key=True)
    recipient_id = Column(String(36), nullable=False, index=True)
    kind         = Column(String(16), nullable=False)
    actor_id     = Column(String(36), nullable=True)
    title        = Column(String(200), nullable=False, default="")
    body         = Column(String(500), nullable=False, default="")
    link         = Column(String(500), nullable=False, default="")
    subject      = Column(String(300), nullable=False, default="")
    created_at   = Column(DateTime, nullable=False, default=utcnow_naive, index=True)
    read_at      = Column(DateTime, nullable=True)
    deliver_after = Column(DateTime, nullable=True)
    delivered_at = Column(DateTime, nullable=True, index=True)


class NotificationSettings(Base):
    """`B2555`. How one person hears about their inbox: push to their own
    devices (on by default, and only once they turn push on for a device),
    mail through their own mail account (off by default), and quiet hours,
    read in their profile's time zone, during which a push or a mail waits."""
    __tablename__ = "notification_settings"

    account_id  = Column(String(36), primary_key=True)
    push        = Column(Boolean, nullable=False, default=True)
    mail        = Column(Boolean, nullable=False, default=False)
    quiet_from  = Column(String(5), nullable=True)
    quiet_to    = Column(String(5), nullable=True)
    muted       = Column(Text, nullable=False, default="[]")
    updated_at  = Column(DateTime, nullable=False, default=utcnow_naive)


# ── Pantheon Boards (`B2465`) ─────────────────────────────────────────────────
# The Kanban that people, Apollo and agents work from
# (`/mnt/project-files/pantheon/kanban/plan.md`; `src/boards/`). A board has no
# runtime of its own: a card handed to an agent is bound to an Apollo goal
# (`Card.goal_id`), and the goal's state moves the card
# (`_boards_follow_their_goals` below, `src.boards.goals.follow`). Every row
# carries the board owner's name in `owner`; a member a board is shared with
# reaches it through `Board.members`, never through a row of their own. New
# tables, so `create_all` is their whole migration.


class Board(TimestampMixin, Base):
    """One board. `key` prefixes its cards' numbers (PAN-42). `project_path` is
    a project in the owner's Code page, or NULL for work that is not code
    (marketing, ops). `autopilot`: `off` (people start every card), `suggest`
    (Apollo proposes the lead, a person starts it) or `auto` (Ready cards
    start on their own). `budget_tokens` caps a card's goal on paid models
    only; local models have no cap. `members` is JSON: [{"name", "role"}],
    role `viewer`, `editor` or `admin`. `seq` is the last `CardEvent.seq`."""
    __tablename__ = "boards"

    id            = Column(String, primary_key=True)
    owner         = Column(String, nullable=False, index=True)
    owner_id      = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    key           = Column(String, nullable=False)
    name          = Column(String, nullable=False)
    project_path  = Column(Text, nullable=True)
    guidance      = Column(Text, nullable=True)
    autopilot     = Column(String, nullable=False, default="suggest")
    budget_tokens = Column(Integer, nullable=True)
    # `B2556`: the group whose budget the board's goals spend, pulse and
    # autopilot included; NULL spends no group's (`src/group_budget.py`).
    group_id      = Column(String(36), nullable=True, index=True)
    # `B2710`: how the board's work is planned (`src/boards/planning.py`):
    # NULL or `flow`, `agile` (sprints) or `waterfall` (phases). `sprint_days`
    # is a new sprint's length; NULL is two weeks.
    method        = Column(String(16), nullable=True)
    sprint_days   = Column(Integer, nullable=True)
    members       = Column(Text, nullable=False, default="[]")
    next_number   = Column(Integer, nullable=False, default=1)
    seq           = Column(Integer, nullable=False, default=0)
    archived      = Column(Boolean, nullable=False, default=False, server_default=false())


class BoardColumn(Base):
    """A column. `kind` is what automation reads (`inbox`, `backlog`, `ready`,
    `in_progress`, `review`, `done`); a renamed or added column keeps one, so
    a goal moving to Working always finds the in-progress column."""
    __tablename__ = "board_columns"

    id        = Column(String, primary_key=True)
    board_id  = Column(String, nullable=False, index=True)
    owner     = Column(String, nullable=False, index=True)
    name      = Column(String, nullable=False)
    kind      = Column(String, nullable=False)
    wip_limit = Column(Integer, nullable=True)
    position  = Column(Integer, nullable=False, default=0)


class Card(TimestampMixin, Base):
    """One unit of work on a board. `assignee` is the person accountable;
    `delegate` the agent doing it (a saved agent's id, `apollo`, or a lead
    written for its goal). `acceptance` is JSON [{"text", "done"}]; `plan`
    is a markdown checklist in `ApolloProgress.plan`'s form; `notes` is what
    was done and why. `flag` is the live badge: `working`, `needs_you`,
    `waiting`, `stuck` or NULL. `rank` orders a column (a float between its
    neighbours, so a drag rewrites one row)."""
    __tablename__ = "board_cards"

    id          = Column(String, primary_key=True)
    board_id    = Column(String, nullable=False, index=True)
    owner       = Column(String, nullable=False, index=True)
    number      = Column(Integer, nullable=False)
    title       = Column(String, nullable=False)
    body        = Column(Text, nullable=True)
    kind        = Column(String, nullable=False, default="task")
    priority    = Column(String, nullable=False, default="none")
    labels      = Column(Text, nullable=False, default="[]")
    due         = Column(DateTime, nullable=True)
    column_id   = Column(String, nullable=False, index=True)
    rank        = Column(Float, nullable=False, default=0.0)
    assignee    = Column(String, nullable=True)
    delegate    = Column(String, nullable=True)
    parent_id   = Column(String, nullable=True, index=True)
    acceptance  = Column(Text, nullable=False, default="[]")
    plan        = Column(Text, nullable=True)
    notes       = Column(Text, nullable=True)
    #: Apollo's proposal on a Suggest board: the lead and the plan it would
    #: start with, waiting for a person's press (JSON {"lead", "plan", "why"}).
    proposal    = Column(Text, nullable=True)
    source      = Column(String, nullable=False, default="person")
    source_ref  = Column(Text, nullable=True)
    goal_id     = Column(String, nullable=True, index=True)
    branch      = Column(String, nullable=True)
    pr_url      = Column(Text, nullable=True)
    flag        = Column(String, nullable=True)
    created_by  = Column(String, nullable=False)
    archived    = Column(Boolean, nullable=False, default=False, server_default=false())
    done_at     = Column(DateTime, nullable=True)
    #: `B2710`: the sprint or phase the card is in (`BoardStage.id`), its size
    #: in points, and the day its work starts (`due` is the day it ends).
    stage_id    = Column(String(36), nullable=True, index=True)
    points      = Column(Integer, nullable=True)
    starts      = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("board_id", "number", name="uq_board_cards_board_number"),
        Index("ix_board_cards_board_column_rank", "board_id", "column_id", "rank"),
    )


class BoardStage(TimestampMixin, Base):
    """`B2710`. A stretch of a board's work, in order (`position`): a sprint on
    an Agile board, a phase on a Waterfall one (`kind`). `state` is `planned`,
    `active` or `done`; one stage of a board runs at a time. `starts_on` and
    `ends_on` are calendar days (midnight UTC, `ends_on` included), set by a
    person or when the stage starts; a planned stage with neither follows the
    one before it for `days` (`planning.schedule`). `baseline_on` is where a
    phase was first due to end, so a late plan can say by how much. `summary`
    is JSON: what a finished stage got done."""
    __tablename__ = "board_stages"

    id          = Column(String(36), primary_key=True)
    board_id    = Column(String, nullable=False, index=True)
    owner       = Column(String, nullable=False, index=True)
    kind        = Column(String(16), nullable=False)
    name        = Column(String, nullable=False)
    goal        = Column(Text, nullable=True)
    position    = Column(Integer, nullable=False, default=0)
    state       = Column(String(16), nullable=False, default="planned")
    days        = Column(Integer, nullable=False, default=14)
    starts_on   = Column(DateTime, nullable=True)
    ends_on     = Column(DateTime, nullable=True)
    baseline_on = Column(DateTime, nullable=True)
    started_at  = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    summary     = Column(Text, nullable=True)


class CardEvent(Base):
    """Append-only: what happened on a board, numbered per board (`seq`). It
    is a card's activity tab, the board's audit trail and its live feed
    (`GET /api/boards/{id}/watch?since=`). `data` is JSON."""
    __tablename__ = "board_card_events"

    id         = Column(String, primary_key=True)
    board_id   = Column(String, nullable=False)
    owner      = Column(String, nullable=False, index=True)
    card_id    = Column(String, nullable=True, index=True)
    seq        = Column(Integer, nullable=False)
    kind       = Column(String, nullable=False)
    actor      = Column(String, nullable=False)
    data       = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (
        UniqueConstraint("board_id", "seq", name="uq_board_card_events_board_seq"),
    )


class CardComment(Base):
    """A comment on a card, by a person or an agent (`agent:<name>`)."""
    __tablename__ = "board_card_comments"

    id         = Column(String, primary_key=True)
    board_id   = Column(String, nullable=False, index=True)
    owner      = Column(String, nullable=False, index=True)
    card_id    = Column(String, nullable=False, index=True)
    author     = Column(String, nullable=False)
    body       = Column(Text, nullable=False)
    reply_to   = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)


class CardWatcher(Base):
    """`B2556`. A person who hears about a card: its comments and who it is
    assigned to (`src/boards/service.py`, `watch`). By account id, so a
    rename keeps them watching; the row goes with an erased account."""
    __tablename__ = "board_card_watchers"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    card_id    = Column(String, nullable=False, index=True)
    board_id   = Column(String, nullable=False, index=True)
    account_id = Column(String(36), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (UniqueConstraint("card_id", "account_id", name="uq_board_card_watchers_card_account"),)


class GroupSpend(Base):
    """`B2556`. Tokens a group's shared work spent on a paid model, one row a
    charge, logged to the person it was spent for (`account_id`): the
    person who handed the card on, or the board's owner when Apollo started
    it. `source` says what spent it ("board"), `ref` which one. Kept when an
    account is erased, as a ledger is: the group page names them "Former
    member" (`src/group_budget.py`)."""
    __tablename__ = "group_spend"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    group_id   = Column(String(36), nullable=False, index=True)
    account_id = Column(String(36), nullable=True, index=True)
    tokens     = Column(Integer, nullable=False, default=0)
    source     = Column(String(16), nullable=False, default="board")
    ref        = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive, index=True)


class CardLink(Base):
    """`card_id` `kind` `other_id`: blocks, duplicates or relates. "Blocked
    by" is the same row read from the other end."""
    __tablename__ = "board_card_links"

    id         = Column(String, primary_key=True)
    board_id   = Column(String, nullable=False, index=True)
    owner      = Column(String, nullable=False, index=True)
    card_id    = Column(String, nullable=False, index=True)
    other_id   = Column(String, nullable=False, index=True)
    kind       = Column(String, nullable=False)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)

    __table_args__ = (
        UniqueConstraint("card_id", "other_id", "kind", name="uq_board_card_links"),
    )


@event.listens_for(_OrmSession, "before_flush")
def _boards_follow_their_goals(session, flush_context, instances):
    """A card bound to an Apollo goal moves with it (`B2465`). Every write of
    a goal's state goes through a flush, wherever in Apollo it is made, so
    this is the one place that sees them all. Cheap when no goal moved."""
    moved = []
    for obj in session.dirty:
        if isinstance(obj, ApolloTask):
            try:
                if inspect(obj).attrs.state.history.has_changes():
                    moved.append(obj)
            except Exception:
                continue
    if moved:
        from src.boards import goals as _board_goals
        _board_goals.follow(session, moved)


@event.listens_for(_OrmSession, "before_flush")
def _new_shareable_rows_carry_their_owners_id(session, flush_context, instances):
    """`B2551`. A new row of a table that can be shared is stamped with its
    owner's account id (and a share with its invitee's), from the name it is
    filed under. Nothing happens where the app registered no accounts."""
    if session.new:
        from src import owner_ids as _owner_ids
        _owner_ids.stamp(session)


class Event(Base):
    """One thing that happened, with the time it happened at (`P14-01`).

    The phase this table opens exists because of a single line elsewhere in this
    file. `Session` carries `message_count`, `total_input_tokens` and
    `total_output_tokens` as **running counters on a row** — so the platform
    knows what a conversation has cost in total and can never say what it cost
    on Tuesday, whether one model is cheaper than another, or whether a change
    helped. The time dimension is not hard to query. It was discarded at write.

    APPEND-ONLY, AND DELIBERATELY NOT A FOREIGN KEY.

    `session_id` is a plain column. A `ForeignKey(... ondelete="CASCADE")` would
    be the tidy choice and it would delete the cost of a conversation along with
    the conversation, which defeats the point: "what did last month cost" must
    survive tidying up. Nothing here is conversation content — no message text,
    no prompts, no responses — so keeping it after a session is gone leaks
    nothing that deleting the session was meant to remove. What it keeps is the
    shape of the usage.

    That is not licence to keep it forever: `src/events.py` prunes on a
    retention window that ships finite (`events_retention_days`, 90). An
    append-only table with no ceiling is a defect on someone's home server, not
    a feature.

    WHAT IS POPULATED TODAY. `P14-01` writes from `accumulate_token_usage`, the
    one place four call paths already converge, so it sees: timestamp, session,
    owner, model, endpoint label, tokens in and out, and outcome. `duration_ms`
    is nullable and **NULL for now** — round latency is not available at that
    insertion point and threading it through is `P14-02`, which this table is
    shaped to receive. A column that exists and is honestly empty beats a
    column added later by a migration nobody wants to write.
    """
    __tablename__ = "events"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    ts         = Column(DateTime, nullable=False, default=utcnow_naive, index=True)
    # 'llm_round' today. P14-02 adds tool calls, approvals, retrieval — same
    # table, because the question "what happened at 14:02" should have one place
    # to look, not five.
    kind       = Column(String, nullable=False, default="llm_round")
    session_id = Column(String, nullable=True)      # NOT a FK — see above
    # One turn's worth of events share a run_id (`P4-25`). A receipt is every
    # row with the same one: the config that was resolved, the rounds that ran,
    # the tools that were called, the approvals that were asked for. That is why
    # this is a column rather than a key inside `detail` — a receipt is a range
    # scan, and JSON extraction in SQLite is neither indexable nor pleasant.
    run_id     = Column(String, nullable=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    # What the event is ABOUT, when that is not a model: the tool that ran, the
    # store that was searched, the capability that was approved. Added by
    # `P14-02` one commit after the table shipped, which was the cheapest moment
    # it could be added — a generic events table needs a subject column, and
    # `llm_round` simply leaves it null because `model` already is one.
    name       = Column(String, nullable=True)
    model      = Column(String, nullable=True)
    # The endpoint LABEL, never its URL. Endpoint URLs can carry credentials in
    # userinfo or query (`core/log_safety.redact_url` exists for that reason),
    # and this table is read by the usage views P14-05 will build and may be
    # carried in a P16-14 diagnostic bundle. A label is what a person recognises
    # anyway.
    endpoint   = Column(String, nullable=True)
    input_tokens  = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    duration_ms   = Column(Integer, nullable=True)   # P14-02 fills this
    outcome    = Column(String, nullable=True)       # 'ok' | 'error'
    detail     = Column(Text, nullable=True)         # JSON, for P14-02's extras

    __table_args__ = (
        # The two questions this phase asks: "what happened lately" and "what
        # has this owner used". Both are range scans on ts.
        Index("ix_events_ts_kind", "ts", "kind"),
        # "which tool fails most" and "how often does retrieval come back empty"
        # are both (kind, name) group-bys over a time range.
        Index("ix_events_kind_name_ts", "kind", "name", "ts"),
        Index("ix_events_owner_ts", "owner", "ts"),
        Index("ix_events_session_ts", "session_id", "ts"),
        # `B2745`: the end of one audit chain, and what a destination has not
        # had yet, are both one kind of row by id.
        Index("ix_events_kind_id", "kind", "id"),
    )


class Memory(Base):
    """
    SQLAlchemy model for Memory table.
    Represents persistent memory entries with metadata.
    """
    __tablename__ = "memories"
    
    # Primary key
    id = Column(String, primary_key=True, index=True)
    
    # Memory content
    text = Column(Text, nullable=False)
    
    # Categorization
    category = Column(String, default='fact')
    source = Column(String, default='user')

    # Owner (username)
    owner = Column(String, nullable=True, index=True)

    # Reference to session (nullable)
    session_id = Column(String, ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True, index=True)

    # Timestamp as Unix timestamp
    timestamp = Column(Integer, default=lambda: int(utcnow_naive().timestamp()))

    # Relationship to Session
    session = relationship("Session", backref="memories")

    # Indexes - optimized composites
    __table_args__ = (
        Index('ix_memories_lookup', 'category', 'timestamp'),  # Composite for category-based queries
        Index('ix_memories_session', 'session_id', 'timestamp'),  # Composite for session-based queries
    )

def _migrate_add_session_apollo_space(bind=None):
    """`B2954`. Say on each chat which Apollo space it was held in: the space's
    own chat, its tasks' chats, and its earlier conversations, which nothing
    tied to it but their name (`src/apollo/conversations._file_as_earlier`:
    "Apollo · <space>, Dec 3, 2026"). On any database, once: when the column
    is not there yet."""
    bind = bind or engine
    log = logging.getLogger(__name__)
    try:
        with bind.begin() as conn:
            tables = set(inspect(conn).get_table_names())
            if "sessions" not in tables or "apollo_space_id" in {c["name"] for c in inspect(conn).get_columns("sessions")}:
                return
            conn.execute(text("ALTER TABLE sessions ADD COLUMN apollo_space_id VARCHAR"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_sessions_apollo_space_id ON sessions (apollo_space_id)"))
            links = []
            if "apollo_spaces" in tables:
                spaces = conn.execute(text("SELECT id, owner, name, session_id, airgapped FROM apollo_spaces")).fetchall()
                links += [(chat, space) for space, _, _, chat, _ in spaces]
                for chat, owner, name in conn.execute(text(
                        "SELECT id, owner, name FROM sessions WHERE folder = 'Apollo · earlier'")).fetchall():
                    if " · " in (name or ""):
                        hers = [s for s in spaces if s[1] == owner]
                        # One whose space was renamed since says no space there is. It
                        # may be an airgapped one's, so with one it is held inside.
                        links += [(chat, s[0]) for s in ([s for s in hers if f" · {s[2]}, " in name]
                                                         or [s for s in hers if s[4]])[:1]]
            if "apollo_tasks" in tables:
                links += conn.execute(text("SELECT session_id, space_id FROM apollo_tasks")).fetchall()
                if {"agent_hire_tasks", "scheduled_tasks"} <= tables:   # the chat a goal's lead writes its runs into
                    links += conn.execute(text(
                        "SELECT r.session_id, t.space_id FROM apollo_tasks t JOIN agent_hire_tasks h ON h.hire_id = t.hire_id "
                        "JOIN scheduled_tasks r ON r.id = h.task_id")).fetchall()
            for chat, space in links:
                if chat and space:
                    conn.execute(text("UPDATE sessions SET apollo_space_id = :s WHERE id = :c AND apollo_space_id IS NULL"),
                                 {"s": space, "c": chat})
        log.info("Migrated: added 'apollo_space_id' to sessions")
    except Exception as e:
        log.warning(f"sessions.apollo_space_id migration failed: {e}")


def _migrate_add_apollo_space_columns():
    """Add `space_id` to `apollo_tasks` and `apollo_notes` (Apollo phase 3,
    Spaces), and a goal's picked `model` and `endpoint_url` to `apollo_tasks`.

    Both tables shipped in phase 1, tagged `apollo-phase-1` on dev; an install
    built from that tag has them without the column, and `create_all` never
    alters an existing table. Guarded on the column list, so it's a no-op on a
    database made after this commit. NULL is the top layer, which is where
    every earlier task and note was.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        for table in ("apollo_tasks", "apollo_notes"):
            if not list(conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))):
                continue        # create_all will build it complete
            columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
            if "space_id" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN space_id VARCHAR")
                logging.getLogger(__name__).info(f"Migrated: added 'space_id' to {table}")
            conn.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_space_id ON {table}(space_id)")
            if table == "apollo_tasks":
                # The model a goal was picked to run on (2026-12-04, the
                # owner's test on Cybertooth). NULL: Apollo's model, as before.
                for column in ("model", "endpoint_url"):
                    if column not in columns:
                        conn.execute(f"ALTER TABLE apollo_tasks ADD COLUMN {column} VARCHAR")
                        logging.getLogger(__name__).info(f"Migrated: added '{column}' to apollo_tasks")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"apollo space_id migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_add_telemetry_source_options():
    """Add `options` to `telemetry_sources` (`B2629`). The table shipped in
    `B2595` without it, and `create_all` never alters an existing table.
    Guarded on the column list, so it is a no-op on a database made after
    this. NULL reads as no options, which is right for every source linked
    before: Prometheus and Grafana need none."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        table = "telemetry_sources"
        if not list(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))):
            return              # create_all will build it complete
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        if "options" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN options TEXT")
            logging.getLogger(__name__).info(f"Migrated: added 'options' to {table}")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"telemetry source column migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_add_reasoning_cache_model_columns():
    """Add `embedder` and `target_model` to `reasoning_cache_entries`
    (`B2242`). The table shipped in `B2241` a commit before them, so an
    install built from that commit has it without them, and `create_all`
    never alters an existing table. Guarded on the column list, so it's a
    no-op on a database made after this. NULL makes the gate re-embed the
    entry and send it back to Shadow, which is right for an entry whose
    embedder and target model nobody recorded."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        table = "reasoning_cache_entries"
        if not list(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))):
            return              # create_all will build it complete
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        for column in ("embedder", "target_model"):
            if column not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} VARCHAR")
                logging.getLogger(__name__).info(f"Migrated: added '{column}' to {table}")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"reasoning cache column migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_tool_allow_rule_effects():
    """`B2328`. `effect` and `project` on `tool_allow_rules`, and the identity
    index that holds them.

    `create_all` never alters an existing table, and an install that saved a
    rule before this has the table without either column. Every earlier row
    is an allow for everywhere, which is what the defaults say. Guarded on the
    column list, so it is a no-op on a database made after this commit.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        if not list(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tool_allow_rules'")):
            return          # create_all will build it complete
        columns = [row[1] for row in conn.execute("PRAGMA table_info(tool_allow_rules)")]
        if "effect" not in columns:
            conn.execute("ALTER TABLE tool_allow_rules ADD COLUMN effect VARCHAR NOT NULL DEFAULT 'allow'")
            logging.getLogger(__name__).info("Migrated: added 'effect' to tool_allow_rules")
        if "project" not in columns:
            conn.execute("ALTER TABLE tool_allow_rules ADD COLUMN project VARCHAR NOT NULL DEFAULT ''")
            logging.getLogger(__name__).info("Migrated: added 'project' to tool_allow_rules")
        conn.execute("DROP INDEX IF EXISTS ix_tool_allow_rules_identity")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_tool_allow_rules_identity_v2 ON "
                     "tool_allow_rules(owner, tool_name, match_kind, pattern, effect, project)")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"tool_allow_rules effect migration failed: {e}")
    finally:
        if conn is not None:
            conn.close()


def _migrate_add_events_name_column():
    """Add `name` and `run_id` to events (`P14-02`, `P4-25`).

    `Base.metadata.create_all` creates missing TABLES; it never alters an
    existing one. `events` shipped in `P14-01` one commit earlier, so an install
    that ran that build already has the table without this column and would fail
    every insert. Guarded on the column list, so it is a no-op everywhere else.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='events'")]
        if not tables:
            return          # create_all will build it complete
        columns = [row[1] for row in conn.execute("PRAGMA table_info(events)")]
        if "name" not in columns:
            conn.execute("ALTER TABLE events ADD COLUMN name TEXT")
            logging.getLogger(__name__).info("Migrated: added 'name' to events")
        if "run_id" not in columns:
            conn.execute("ALTER TABLE events ADD COLUMN run_id TEXT")
            logging.getLogger(__name__).info("Migrated: added 'run_id' to events")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_events_kind_name_ts "
                     "ON events(kind, name, ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_events_run_id "
                     "ON events(run_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_events_kind_id "
                     "ON events(kind, id)")            # `B2745`
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"events.name migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_last_message_at_column():
    """Add last_message_at to sessions + backfill from the latest message
    timestamp per session (fallback to last_accessed / created_at when a
    session has no messages). Idempotent: column-add is guarded, and the
    backfill only touches rows where last_message_at is still NULL so it
    won't clobber live values on later restarts."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "last_message_at" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN last_message_at DATETIME")
        # Backfill any NULL rows: newest message timestamp, else last_accessed,
        # else created_at. Only fills NULLs so it's safe on every startup.
        conn.execute(
            """
            UPDATE sessions
               SET last_message_at = COALESCE(
                   (SELECT MAX(timestamp) FROM chat_messages
                     WHERE chat_messages.session_id = sessions.id),
                   last_accessed,
                   created_at
               )
             WHERE last_message_at IS NULL
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_sessions_last_message_at "
            "ON sessions(archived, last_message_at)"
        )
        conn.commit()
        logging.getLogger(__name__).info("Migrated: added + backfilled 'last_message_at' on sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"last_message_at migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_document_archived_column():
    """Add `archived` to documents (soft-archive flag). Guarded + idempotent."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(documents)")
        columns = [row[1] for row in cursor.fetchall()]
        if "archived" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN archived BOOLEAN DEFAULT 0")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'archived' to documents")
    except Exception as e:
        logging.getLogger(__name__).warning(f"documents.archived migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_owner_column():
    """Add owner column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "owner" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN owner TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sessions_owner ON sessions(owner)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'owner' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_model_endpoints():
    """Recreate model_endpoints table if schema changed (url->base_url)."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "base_url" not in columns:
            conn.execute("DROP TABLE IF EXISTS model_endpoints")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: dropped old model_endpoints table (schema change)")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints migration check failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_hidden_models_column():
    """Add hidden_models column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "hidden_models" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN hidden_models TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'hidden_models' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"hidden_models migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_model_endpoint_owner_column():
    """Add owner column to model_endpoints if it doesn't exist.

    Without this column, the per-user model picker query
    `(owner == user) | (owner IS NULL)` fails with `OperationalError:
    no such column: model_endpoints.owner`, leaving non-admin users
    with an empty picker even when `allowed_models` is unrestricted.
    Backfills NULL for existing rows (treated as shared by the filter).
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "owner" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN owner VARCHAR")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_model_endpoints_owner ON model_endpoints(owner)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'owner' column + index to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints.owner migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_provider_auth_id_column():
    """Add provider_auth_id column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "provider_auth_id" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN provider_auth_id VARCHAR")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_model_endpoints_provider_auth_id ON model_endpoints(provider_auth_id)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'provider_auth_id' column + index to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints.provider_auth_id migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_model_type_column():
    """Add model_type column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "model_type" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_type TEXT DEFAULT 'llm'")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'model_type' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_type migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_model_endpoint_refresh_columns():
    """Add endpoint classification / refresh policy columns if missing."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "endpoint_kind" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN endpoint_kind TEXT DEFAULT 'auto'")
        if columns and "model_refresh_mode" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_refresh_mode TEXT DEFAULT 'auto'")
        if columns and "model_refresh_interval" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_refresh_interval INTEGER")
        if columns and "model_refresh_timeout" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN model_refresh_timeout INTEGER")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"model_endpoints refresh-policy migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_vault_item_agents():
    """`P27-09`. `vault_items.agents`, for a database `P27-03` made first."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(vault_items)").fetchall()]
        if columns and "agents" not in columns:
            conn.execute("ALTER TABLE vault_items ADD COLUMN agents TEXT NOT NULL DEFAULT '[]'")
        if columns and "mapped" not in columns:   # `P27-04`
            conn.execute("ALTER TABLE vault_items ADD COLUMN mapped TEXT NOT NULL DEFAULT '{}'")
        if columns and "pins" not in columns:
            conn.execute("ALTER TABLE vault_items ADD COLUMN pins TEXT NOT NULL DEFAULT '{}'")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"vault_items agents migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass  # closing a connection that never opened: nothing to release


def _migrate_add_task_run_model_column():
    """Add model column to task_runs if it doesn't exist (records which model ran)."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(task_runs)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "model" not in columns:
            conn.execute("ALTER TABLE task_runs ADD COLUMN model TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'model' column to task_runs")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task_runs model migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_task_run_steps_column():
    """Add steps column to task_runs if it doesn't exist (JSON log of a run's steps).

    `P8-25`. `TaskRun.steps` was declared on the model and never migrated, so a
    database built by `create_all` had the column and every database that
    existed before the declaration did not — which is every upgraded install. A
    fresh dev box therefore passed and a real deployment raised
    `OperationalError: no such column: steps` on the first write. The column is
    nullable, so a run that predates it reads as "no step log recorded", which
    is exactly what those runs are.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(task_runs)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "steps" not in columns:
            conn.execute("ALTER TABLE task_runs ADD COLUMN steps TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'steps' column to task_runs")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task_runs steps migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            # Never opened, or already closed by the error path above.
            pass

def _migrate_add_task_run_trigger_column():
    """`B1861`. Add `task_runs.trigger_envelope` where it is missing — every
    install from before the column (`P8-25`'s lesson: a declared column that
    is never migrated works on a fresh box and raises on every upgraded one).
    Nullable, so a run from before it reads as "no trigger kept", and the
    walker falls back to its first step's record as it always did."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(task_runs)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "trigger_envelope" not in columns:
            conn.execute("ALTER TABLE task_runs ADD COLUMN trigger_envelope TEXT")
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: added 'trigger_envelope' column to task_runs")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task_runs trigger_envelope migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            # Never opened, or already closed by the error path above.
            pass

def _migrate_add_task_run_node_columns():
    """`P22-11` / `P22-12`. Three columns on `task_run_nodes`, and their index.

    The table is Slice B's and may already exist on an install, so `create_all`
    cannot add them — an ALTER, modelled on the two task-run migrations above,
    guarded by `PRAGMA table_info` and idempotent. All three are nullable: a
    record written before them is a step's own record (`item` NULL) that waits
    for nothing (`resume_at`, `waiting` NULL), which is what every one of them
    is. The `(status, resume_at)` index the sweeper reads is created after the
    columns, `IF NOT EXISTS`, because `create_all` makes indexes only with the
    table it creates.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(task_run_nodes)")
        columns = [row[1] for row in cursor.fetchall()]
        if not columns:
            return
        for name, ddl in (("item", "INTEGER"), ("resume_at", "DATETIME"),
                          ("waiting", "TEXT")):
            if name not in columns:
                conn.execute(f"ALTER TABLE task_run_nodes ADD COLUMN {name} {ddl}")
                logging.getLogger(__name__).info(
                    "Migrated: added '%s' column to task_run_nodes", name)
        conn.execute("CREATE INDEX IF NOT EXISTS ix_task_run_nodes_wait "
                     "ON task_run_nodes (status, resume_at)")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"task_run_nodes column migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            # Never opened, or already closed by the error path above.
            pass


def _migrate_add_scheduled_task_else_column():
    """Add `else_task_id` to scheduled_tasks if it isn't there.

    `P8-28`. Modelled line for line on the two task-run migrations above, for
    the reason `P8-25` learned the hard way: a column declared on the model and
    not migrated exists on a fresh `create_all` box and on no install that was
    created before the declaration. The asymmetry is invisible until a real
    deployment writes to it.

    The `REFERENCES` clause is carried across, so a migrated database gets the
    same `ON DELETE SET NULL` behaviour a fresh one gets — SQLite allows a
    foreign key on `ADD COLUMN` as long as the new column defaults to NULL,
    which this one does, and every existing row therefore satisfies it.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(scheduled_tasks)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "else_task_id" not in columns:
            conn.execute(
                "ALTER TABLE scheduled_tasks ADD COLUMN else_task_id TEXT "
                "REFERENCES scheduled_tasks(id) ON DELETE SET NULL"
            )
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: added 'else_task_id' column to scheduled_tasks")
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"scheduled_tasks else_task_id migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            # Never opened, or already closed by the error path above.
            pass


def _migrate_add_scheduled_task_execution_columns():
    """Add `tz_name`, `max_retries` and `timeout_seconds` to scheduled_tasks.

    `P8-32`, modelled line for line on `_migrate_add_scheduled_task_else_column`
    above — which was itself modelled on the two task-run migrations, for the
    reason `P8-25` learned the hard way (`Law 20`): a column declared on the
    model and not migrated exists on a fresh `create_all` box and on **no**
    install that was created before the declaration, and the asymmetry is
    invisible until a real deployment writes to it.

    Three columns, one migration, one loop — rather than three functions that
    would each have to be added to `init_db` and each be forgotten separately.
    All three are nullable with no default, so every existing row satisfies
    them and reads as "this task has no opinion", which is exactly what those
    rows mean.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    # `B1475`'s `networks` rides the same loop: one more nullable column a run
    # reads about its own execution, NULL for every row that exists. So do
    # `B675`'s `deferred_until` and `defer_reason`.
    # `B1075`'s `pending_trigger` too.
    wanted = (("tz_name", "TEXT"), ("max_retries", "INTEGER"),
              ("timeout_seconds", "INTEGER"), ("networks", "TEXT"),
              ("deferred_until", "DATETIME"), ("defer_reason", "TEXT"),
              ("pending_trigger", "TEXT"))
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(scheduled_tasks)")
        columns = [row[1] for row in cursor.fetchall()]
        if not columns:
            return
        added = []
        for name, sql_type in wanted:
            if name in columns:
                continue
            conn.execute(f"ALTER TABLE scheduled_tasks ADD COLUMN {name} {sql_type}")
            added.append(name)
        if added:
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: added %s to scheduled_tasks", ", ".join(added))
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"scheduled_tasks execution-column migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            # Never opened, or already closed by the error path above.
            pass


def _migrate_add_supports_tools_column():
    """Add supports_tools column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "supports_tools" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN supports_tools BOOLEAN")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'supports_tools' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"supports_tools migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_comparison_vote_meta_column():
    """Give the vote path its own column, and move what it stored into it. `P13-12`.

    Two halves, and the second is the one that makes this a `Law 7` fix rather
    than a new field beside an old mess:

    1. **Add `comparisons.vote_meta`.** Declaring a column without this is the
       `P8-25` defect exactly — `create_all` builds it on a fresh box and every
       test passes, while every install that predates the declaration raises
       `OperationalError: table comparisons has no column named vote_meta` on
       the first vote. Modelled on `_migrate_add_supports_tools_column`, which
       is the pattern `P13-12` names.

    2. **Move the vote blobs out of `blind_mapping`.** Rows written by
       `POST /api/compare/record` hold `{"models": [...]}` there — not a blind
       mapping, and `/vote` raises `KeyError` on `mapping["left"]` when it meets
       one. Copying the blob and clearing the old cell is what leaves the column
       with one meaning; copying without clearing would leave two readers of one
       cell, which is the defect this row is about.

    The shape test is deliberately narrow: a dict with `models` and **no**
    `left`. A blob carrying both is not one this code has ever written, so it is
    left exactly where it is for a person to look at rather than guessed about.
    """
    import json
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(comparisons)")]
        if not columns:
            return  # no comparisons table yet; create_all will build it whole
        if "vote_meta" not in columns:
            conn.execute("ALTER TABLE comparisons ADD COLUMN vote_meta TEXT")
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: added 'vote_meta' column to comparisons")

        moved = 0
        rows = conn.execute(
            "SELECT id, blind_mapping FROM comparisons "
            "WHERE blind_mapping IS NOT NULL AND vote_meta IS NULL"
        ).fetchall()
        for comp_id, blob in rows:
            try:
                parsed = json.loads(blob)
            except (ValueError, TypeError):
                continue
            if not isinstance(parsed, dict):
                continue
            if "models" not in parsed or "left" in parsed:
                continue
            conn.execute(
                "UPDATE comparisons SET vote_meta = ?, blind_mapping = NULL WHERE id = ?",
                (blob, comp_id),
            )
            moved += 1
        if moved:
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: moved %d vote payload(s) from comparisons.blind_mapping "
                "to comparisons.vote_meta", moved)
    except Exception as e:
        logging.getLogger(__name__).warning(f"vote_meta migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_cached_models_column():
    """Add cached_models column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "cached_models" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN cached_models TEXT")
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"cached_models migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_pinned_models_column():
    """Add pinned_models column to model_endpoints if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "pinned_models" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN pinned_models TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'pinned_models' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"pinned_models migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_forge_name_column():
    """Add forge_name to model_endpoints if it doesn't exist. `B2101`.

    Rows that predate it stay NULL, so the Forge renames none of them: an
    existing name is kept whoever gave it."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "forge_name" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN forge_name VARCHAR")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'forge_name' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"forge_name migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_cookbook_serve_session_id_column():
    """Add cookbook_serve_session_id to model_endpoints if it doesn't exist. `B1928`.

    Rows that predate it stay NULL, and a NULL row is never deleted by a
    Forge serve's crash watchdog or scheduled stop."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(model_endpoints)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "cookbook_serve_session_id" not in columns:
            conn.execute("ALTER TABLE model_endpoints ADD COLUMN cookbook_serve_session_id VARCHAR")
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: added 'cookbook_serve_session_id' column to model_endpoints")
    except Exception as e:
        logging.getLogger(__name__).warning(f"cookbook_serve_session_id migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass   # `conn` is None when connect() failed: there is nothing to close


def _migrate_add_notes_sort_order():
    """Add sort_order, image_url, repeat columns to notes if they don't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(notes)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "sort_order" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN sort_order INTEGER DEFAULT 0")
        if columns and "image_url" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN image_url TEXT")
        if columns and "repeat" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN repeat TEXT DEFAULT 'none'")
        if columns and "agent_session_id" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN agent_session_id TEXT")
        # `B80` — the rest of a note-level agent run's bookkeeping.
        if columns and "agent_status" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN agent_status TEXT")
        if columns and "agent_session_title" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN agent_session_title TEXT")
        if columns and "agent_stream_completed_at" not in columns:
            conn.execute("ALTER TABLE notes ADD COLUMN agent_stream_completed_at TEXT")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"notes migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_mode_column():
    """Add mode column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "mode" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN mode TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'mode' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for mode failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_approval_mode_column():
    """Add the `approval_mode` column to sessions if it isn't there.

    `D-2026-10-09-01` §2, shaped exactly like `_migrate_add_mode_column` above.
    An existing install's chats come back NULL, which reads as Manual approve —
    the ruling's default — so an upgrade changes no chat's behaviour.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "approval_mode" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN approval_mode TEXT")
            conn.commit()
            logging.getLogger(__name__).info(
                "Migrated: added 'approval_mode' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"Migration check for approval_mode failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_folder_column():
    """Add folder column to sessions table if it doesn't exist."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "folder" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN folder TEXT")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'folder' column to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for folder failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_token_columns():
    """Add cumulative token tracking columns to sessions table."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(sessions)")
        columns = [row[1] for row in cursor.fetchall()]
        if "total_input_tokens" not in columns:
            conn.execute("ALTER TABLE sessions ADD COLUMN total_input_tokens INTEGER DEFAULT 0")
            conn.execute("ALTER TABLE sessions ADD COLUMN total_output_tokens INTEGER DEFAULT 0")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added token tracking columns to sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration check for token columns failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_owner_to_table(table_name: str, index_name: str):
    """Generic helper: add owner TEXT column + index to a table if missing."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute(f"PRAGMA table_info({table_name})")
        columns = [row[1] for row in cursor.fetchall()]
        if "owner" not in columns:
            conn.execute(f"ALTER TABLE {table_name} ADD COLUMN owner TEXT")
            conn.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name}(owner)")
            conn.commit()
            logging.getLogger(__name__).info(f"Migrated: added 'owner' column to {table_name}")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration owner column for {table_name} failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_add_multiuser_owner_columns():
    """Add owner column to memories, gallery_images, user_tools, comparisons."""
    _migrate_add_owner_to_table("memories", "ix_memories_owner")
    _migrate_add_owner_to_table("gallery_images", "ix_gallery_images_owner")
    _migrate_add_owner_to_table("comparisons", "ix_comparisons_owner")
    _migrate_add_owner_to_table("api_tokens", "ix_api_tokens_owner")
    # documents derived ownership from their session join until this column
    # existed; the legacy-owner sweep (below) backfills it on the next boot.
    _migrate_add_owner_to_table("documents", "ix_documents_owner")


def _migrate_add_gallery_caption_column():
    """Add OCR/vision caption storage for gallery images."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(gallery_images)").fetchall()]
        if columns and "caption" not in columns:
            conn.execute("ALTER TABLE gallery_images ADD COLUMN caption TEXT DEFAULT ''")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added caption column to gallery_images")
    except Exception as e:
        logging.getLogger(__name__).warning(f"Migration gallery caption column failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_api_token_scopes_column():
    """Add API token scopes for existing installs.

    Existing tokens get the current only-supported scope (`chat`) so they keep
    working after the schema migration, but route checks no longer treat tokens
    as an unscoped bearer credential.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(api_tokens)").fetchall()]
        if columns and "scopes" not in columns:
            conn.execute("ALTER TABLE api_tokens ADD COLUMN scopes TEXT NOT NULL DEFAULT 'chat'")
            conn.execute("UPDATE api_tokens SET scopes = 'chat' WHERE scopes IS NULL OR scopes = ''")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added scopes column to api_tokens")
        # `B2741`: NULL on every token already made, so none of them lapses.
        if columns and "expires_at" not in columns:
            conn.execute("ALTER TABLE api_tokens ADD COLUMN expires_at DATETIME")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added expires_at column to api_tokens")
    except Exception as e:
        logging.getLogger(__name__).warning(f"api_tokens.scopes migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def _migrate_assign_legacy_owner():
    """Assign all null-owner data to the first (admin) user.

    Runs at boot AND periodically (sweep_null_owners) so that data created
    while auth is disabled / middleware is bypassed via localhost doesn't
    sit in the DB as world-visible. Previously only swept 5 tables; the
    actual set of owner-bearing tables is much larger.
    """
    import sqlite3
    import json as _json

    # Find admin user from auth.json. The auth schema uses `is_admin: True`,
    # not `role: "admin"` — old code looked for the wrong field and silently
    # fell through to "first user" every time.
    auth_path = os.path.join(os.path.dirname(DATABASE_URL.replace("sqlite:///", "")), "auth.json")
    if not os.path.isabs(auth_path):
        auth_path = AUTH_FILE
    admin_user = None
    try:
        with open(auth_path, "r", encoding="utf-8") as f:
            auth_data = _json.load(f)
        users = auth_data.get("users", {})
        if users:
            for uname, udata in users.items():
                if udata.get("is_admin") is True:
                    admin_user = uname
                    break
            if not admin_user:
                admin_user = next(iter(users))
    except Exception:
        pass

    if not admin_user:
        return

    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return

    logger = logging.getLogger(__name__)
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        # Every table with an `owner` column. New tables added later will be
        # picked up automatically because we only UPDATE when the column
        # exists; the explicit list documents intent.
        # `B1467`: tables that exist and carry an `owner` column. It also
        # named `gallery_people` (never created), `task_runs`, `user_tool_data`
        # and `webhooks` (no `owner` column — skipped every boot), and the two
        # unused tables whose models are gone.
        tables = [
            "sessions", "memories", "gallery_images",
            "comparisons", "documents", "signatures", "notes",
            "calendars", "calendar_events",
            "scheduled_tasks", "crew_members",
            "gallery_albums", "api_tokens",
        ]
        for table in tables:
            try:
                cursor = conn.execute(f"PRAGMA table_info({table})")
                columns = [row[1] for row in cursor.fetchall()]
                if "owner" in columns:
                    res = conn.execute(f"UPDATE {table} SET owner = ? WHERE owner IS NULL", (admin_user,))
                    if res.rowcount > 0:
                        logger.info(f"Assigned {res.rowcount} legacy rows in {table} to '{admin_user}'")
            except Exception as e:
                logger.warning(f"Legacy owner assignment for {table} failed: {e}")
        conn.commit()
    except Exception as e:
        logger.warning(f"Legacy owner migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

    # Also migrate memory.json
    mem_path = MEMORY_FILE
    try:
        if os.path.exists(mem_path):
            with open(mem_path, "r", encoding="utf-8") as f:
                memories = _json.load(f)
            changed = False
            for m in memories:
                if not m.get("owner"):
                    m["owner"] = admin_user
                    changed = True
            if changed:
                from core.atomic_io import atomic_write_text
                atomic_write_text(mem_path, _json.dumps(memories, ensure_ascii=False, indent=2))
                logger.info(f"Assigned {sum(1 for _ in memories)} legacy memories in memory.json to '{admin_user}'")
    except Exception as e:
        logger.warning(f"memory.json legacy migration failed: {e}")

    # Also migrate user_prefs.json to per-user format
    prefs_path = USER_PREFS_FILE
    try:
        if os.path.exists(prefs_path):
            with open(prefs_path, "r", encoding="utf-8") as f:
                prefs = _json.load(f)
            if "_users" not in prefs and prefs:
                # Flat format → nest ordinary preferences under the admin
                # user. Foreground fallback is an explicit per-owner opt-in,
                # so auth-disabled consent must remain inert at the flat root
                # rather than becoming consent for the first named owner.
                foreground_keys = {
                    "foreground_fallback_enabled",
                    "foreground_model_fallbacks",
                }
                named_prefs = {
                    key: value
                    for key, value in prefs.items()
                    if key not in foreground_keys
                }
                new_prefs = {
                    key: prefs[key]
                    for key in foreground_keys
                    if key in prefs
                }
                new_prefs["_users"] = {admin_user: named_prefs}
                # `B1017`. Atomic, like the store's own writer
                # (`routes/prefs_routes.py`): this file holds every user's
                # preferences, and a plain `open(…, "w")` that died mid-dump
                # left it truncated. The read above has already raised on a bad
                # file, and `preserve_unreadable` re-checks at the write.
                from core.atomic_io import atomic_write_json
                atomic_write_json(prefs_path, new_prefs, indent=2, preserve_unreadable=True)
                logger.info(f"Migrated user_prefs.json to per-user format under '{admin_user}'")
    except Exception as e:
        logger.warning(f"user_prefs.json migration failed: {e}")


def _migrate_backfill_document_owner_from_session():
    """Backfill documents.owner from the owner of the linked chat session.

    Must run AFTER the owner column is added and BEFORE the blanket
    legacy-owner sweep, so session-linked docs get their *true* owner
    while only genuinely orphaned (sessionless) docs fall through to the
    admin assignment. Idempotent — only touches NULL-owner rows."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(documents)"))]
            if "owner" not in cols:
                return
            res = conn.execute(text(
                "UPDATE documents SET owner = ("
                "  SELECT s.owner FROM sessions s WHERE s.id = documents.session_id"
                ") WHERE owner IS NULL AND session_id IS NOT NULL "
                "AND EXISTS (SELECT 1 FROM sessions s WHERE s.id = documents.session_id "
                "            AND s.owner IS NOT NULL)"
            ))
            conn.commit()
            if res.rowcount:
                logging.getLogger(__name__).info(
                    f"Backfilled owner on {res.rowcount} session-linked documents")
    except Exception as e:
        logging.getLogger(__name__).warning(f"document owner backfill: {e}")


def _migrate_add_tidy_verdict():
    """Add tidy_verdict column to documents table if missing."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(documents)"))]
            if "tidy_verdict" not in cols:
                conn.execute(text("ALTER TABLE documents ADD COLUMN tidy_verdict VARCHAR"))
                conn.commit()
                logging.getLogger(__name__).info("Added tidy_verdict column to documents")
    except Exception as e:
        logging.getLogger(__name__).warning(f"tidy_verdict migration: {e}")


def _migrate_add_doc_source_email_cols():
    """Add source-email provenance columns to documents (for the Sign-and-Reply flow)."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    cols_to_add = {
        "source_email_uid":        "VARCHAR",
        "source_email_folder":     "VARCHAR",
        "source_email_account_id": "VARCHAR",
        "source_email_message_id": "VARCHAR",
    }
    try:
        with engine.connect() as conn:
            existing = {r[1] for r in conn.execute(text("PRAGMA table_info(documents)"))}
            for col, spec in cols_to_add.items():
                if col not in existing:
                    conn.execute(text(f"ALTER TABLE documents ADD COLUMN {col} {spec}"))
                    logging.getLogger(__name__).info(f"Added {col} column to documents")
            # Index for lookup-by-message-id (the "find existing draft" path)
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_documents_source_email_message_id "
                "ON documents (source_email_message_id)"
            ))
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"doc source-email migration: {e}")


def _migrate_add_document_folder_column():
    """`P21-01` — add `documents.folder` to a database that predates it.

    Modelled on `_migrate_add_document_archived_column`: guarded, idempotent,
    sqlite3 against `DATABASE_URL`. `create_all` builds the new
    `document_folders` table on its own (it creates missing tables) but never
    alters an existing one, so an upgraded install has the table and not the
    column until this runs. Nothing is backfilled: every existing document
    starts Unfiled, which is NULL, which is what an added column holds.
    """
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(documents)").fetchall()]
        if not columns:
            return
        if "folder" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN folder TEXT")
            logging.getLogger(__name__).info("Migrated: added 'folder' to documents")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_documents_folder ON documents(folder)")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"documents.folder migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            # Teardown: `conn` is None when the connect itself failed, and that
            # failure was already logged above.
            pass


def _migrate_add_document_provenance_column():
    """Add `provenance` to documents (`B1325`). Guarded + idempotent.

    Additive and nullable, and NULL on every existing row on purpose: how an
    old document was made cannot be known now, and `document_provenance.is_own`
    reads NULL as not the person's own — the envelope those documents already
    had. Backfilling `authored_here` would hand an imported PDF the trusted one.
    """
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = {r[1] for r in conn.execute(text("PRAGMA table_info(documents)"))}
            if "provenance" not in cols:
                conn.execute(text("ALTER TABLE documents ADD COLUMN provenance VARCHAR"))
                conn.commit()
                logging.getLogger(__name__).info("Added provenance column to documents")
    except Exception as e:
        logging.getLogger(__name__).warning(f"documents.provenance migration: {e}")


def _migrate_add_document_source_name_column():
    """Add `source_name` to documents (`P21-03`). Guarded + idempotent.

    Additive and nullable: an existing document keeps its title, its content
    and every other column, and reads NULL here — nobody can say now what file
    it came from, and guessing from the title would invent a name the person
    never gave it.
    """
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = {r[1] for r in conn.execute(text("PRAGMA table_info(documents)"))}
            if "source_name" not in cols:
                conn.execute(text("ALTER TABLE documents ADD COLUMN source_name VARCHAR"))
                conn.commit()
                logging.getLogger(__name__).info("Added source_name column to documents")
    except Exception as e:
        logging.getLogger(__name__).warning(f"documents.source_name migration: {e}")


def _rebuild_relaxing_not_null(conn, table: str, relax) -> bool:
    """`B1481`. Rebuild `table` with the `relax` columns nullable, keeping every
    other column, type, default, constraint and index exactly as this database
    has them.

    SQLite cannot drop a NOT NULL in place. The rebuild this replaced created
    the new table from a column list written when it was, so on a database old
    enough to need it every column added since was dropped with its data. This
    edits only the three constraints in the table's own `CREATE` statement and
    follows SQLite's own order for a table rebuild — create the new table under
    another name, copy, drop the old, rename the new — because renaming the OLD
    table first rewrites other tables' foreign keys to follow it to the name
    about to be dropped. Returns False, changing nothing, when a constraint is
    not where it is expected.
    """
    row = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"),
                       {"t": table}).fetchone()
    if not row or not row[0]:
        return False
    create_sql = row[0]
    for col in relax:
        create_sql, n = re.subn(
            rf'(["`\[]?\b{re.escape(col)}\b["`\]]?\s+[A-Za-z]+(?:\s*\([^)]*\))?)\s+NOT\s+NULL',
            r"\1", create_sql, count=1, flags=re.IGNORECASE)
        notnull = {r[1]: r[3] for r in conn.execute(text(f"PRAGMA table_info({table})"))}
        if n == 0 and notnull.get(col):
            logging.getLogger(__name__).warning(
                "%s: could not find the NOT NULL on %s in the table's CREATE statement; "
                "left as it is", table, col)
            return False
    staging = f"_rebuild_{table}"
    create_sql, n = re.subn(rf'^\s*CREATE\s+TABLE\s+["`\[]?{re.escape(table)}["`\]]?',
                            f'CREATE TABLE "{staging}"', create_sql, count=1, flags=re.IGNORECASE)
    if n == 0:
        return False
    index_sql = [r[0] for r in conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=:t AND sql IS NOT NULL"),
        {"t": table})]
    cols = ", ".join(f'"{r[1]}"' for r in conn.execute(text(f"PRAGMA table_info({table})")))
    conn.execute(text(f'DROP TABLE IF EXISTS "{staging}"'))
    conn.execute(text(create_sql))
    conn.execute(text(f'INSERT INTO "{staging}" ({cols}) SELECT {cols} FROM "{table}"'))
    conn.execute(text(f'DROP TABLE "{table}"'))
    conn.execute(text(f'ALTER TABLE "{staging}" RENAME TO "{table}"'))
    for sql in index_sql:
        conn.execute(text(sql))
    return True


def _migrate_add_task_automation_columns():
    """Add automation columns to scheduled_tasks table if missing."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    new_cols = {
        "task_type": "VARCHAR DEFAULT 'llm'",
        "action": "VARCHAR",
        "trigger_type": "VARCHAR DEFAULT 'schedule'",
        "trigger_event": "VARCHAR",
        "trigger_count": "INTEGER",
        "trigger_counter": "INTEGER DEFAULT 0",
    }
    try:
        with engine.connect() as conn:
            cols_info = list(conn.execute(text("PRAGMA table_info(scheduled_tasks)")))
            col_names = [r[1] for r in cols_info]
            for col_name, col_def in new_cols.items():
                if col_name not in col_names:
                    conn.execute(text(f"ALTER TABLE scheduled_tasks ADD COLUMN {col_name} {col_def}"))

            # Check if prompt/schedule/scheduled_time are still NOT NULL — need table rebuild
            notnull_map = {r[1]: r[3] for r in cols_info}
            needs_rebuild = (
                notnull_map.get("prompt", 0) == 1 or
                notnull_map.get("schedule", 0) == 1 or
                notnull_map.get("scheduled_time", 0) == 1
            )
            if needs_rebuild:
                logging.getLogger(__name__).info("Rebuilding scheduled_tasks to make prompt/schedule/scheduled_time nullable")
                _rebuild_relaxing_not_null(conn, "scheduled_tasks",
                                           ("prompt", "schedule", "scheduled_time"))

            conn.commit()
            logging.getLogger(__name__).info("Task automation columns migration complete")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task automation migration: {e}")

def _migrate_add_email_oauth_columns():
    """Add Google OAuth and display_name columns to email_accounts if missing."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(email_accounts)"))]
            for col, typedef in [
                ("oauth_provider",      "TEXT"),
                ("oauth_access_token",  "TEXT"),
                ("oauth_refresh_token", "TEXT"),
                ("oauth_token_expiry",  "TEXT"),
                ("display_name",        "TEXT"),
            ]:
                if col not in cols:
                    conn.execute(text(f"ALTER TABLE email_accounts ADD COLUMN {col} {typedef}"))
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"email oauth columns migration: {e}")


def _migrate_add_oauth_config():
    """Add oauth_config column to mcp_servers table if missing."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(mcp_servers)"))]
            if "oauth_config" not in cols:
                conn.execute(text("ALTER TABLE mcp_servers ADD COLUMN oauth_config TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added oauth_config column to mcp_servers")
    except Exception as e:
        logging.getLogger(__name__).warning(f"oauth_config migration: {e}")

def _migrate_add_disabled_tools():
    """Add disabled_tools column to mcp_servers table if missing."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(mcp_servers)"))]
            if "disabled_tools" not in cols:
                conn.execute(text("ALTER TABLE mcp_servers ADD COLUMN disabled_tools TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added disabled_tools column to mcp_servers")
    except Exception as e:
        logging.getLogger(__name__).warning(f"disabled_tools migration: {e}")

def _migrate_add_mcp_tool_overrides_column():
    """Add `tool_overrides` to mcp_servers if missing. `P8-48`.

    Modelled line for line on `_migrate_add_disabled_tools` above, which is the
    sibling column on the same table. A column declared on the model and not
    migrated exists on a fresh `create_all` box and on **no** install created
    before the declaration, and the asymmetry is invisible until a real
    deployment writes to it — which is what `P8-25` learned and
    `_migrate_add_scheduled_task_execution_columns` writes down.

    Nullable with no default: an existing row reads as "this operator has said
    nothing about any of these tools", which is exactly what those rows mean.
    """
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(mcp_servers)"))]
            if "tool_overrides" not in cols:
                conn.execute(text("ALTER TABLE mcp_servers ADD COLUMN tool_overrides TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added tool_overrides column to mcp_servers")
    except Exception as e:
        logging.getLogger(__name__).warning(f"tool_overrides migration: {e}")


def _migrate_add_mcp_oauth_tokens_column():
    """Add oauth_tokens column to mcp_servers table if missing.

    The model declares this column as EncryptedText, but the SQL type is plain
    TEXT on purpose: EncryptedText is a SQLAlchemy TypeDecorator that encrypts at
    the Python layer and stores the ciphertext as TEXT, so the DB column type is
    TEXT. This matches the existing encrypted columns (see _migrate_encrypt_*)."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(mcp_servers)"))]
            if "oauth_tokens" not in cols:
                conn.execute(text("ALTER TABLE mcp_servers ADD COLUMN oauth_tokens TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added oauth_tokens column to mcp_servers")
    except Exception as e:
        logging.getLogger(__name__).warning(f"oauth_tokens migration: {e}")

def _migrate_add_task_v2_columns():
    """Add cron_expression, then_task_id, webhook_token to scheduled_tasks."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    new_cols = {
        "cron_expression": "VARCHAR",
        "then_task_id": "VARCHAR",
        "webhook_token": "VARCHAR",
    }
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(scheduled_tasks)"))]
            for col_name, col_def in new_cols.items():
                if col_name not in cols:
                    conn.execute(text(f"ALTER TABLE scheduled_tasks ADD COLUMN {col_name} {col_def}"))
            if "webhook_token" not in cols:
                conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_scheduled_tasks_webhook ON scheduled_tasks(webhook_token)"))
            conn.commit()
            logging.getLogger(__name__).info("Task v2 columns migration complete")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task v2 migration: {e}")

def _migrate_drop_ping_notes_tasks():
    """One-time cleanup: ping_notes and ping_events used to be seeded as
    user-facing tasks. They're now pure background scanners inside the
    scheduler (no LLM, don't belong in the Tasks UI). Remove existing rows
    + their runs for both. (tidy_sessions/documents/research stay as tasks.)"""
    targets = ("ping_notes", "ping_events")
    try:
        with engine.connect() as conn:
            for action in targets:
                conn.execute(text(
                    "DELETE FROM task_runs WHERE task_id IN "
                    "(SELECT id FROM scheduled_tasks WHERE action=:a)"
                ), {"a": action})
                r = conn.execute(text("DELETE FROM scheduled_tasks WHERE action=:a"), {"a": action})
                if r.rowcount:
                    logging.getLogger(__name__).info(f"Dropped {r.rowcount} {action} task row(s)")
            conn.commit()
    except Exception as e:
        logging.getLogger(__name__).debug(f"drop_ping_notes_tasks: {e}")


def _migrate_add_notifications_enabled():
    """Per-task notification on/off toggle (default ON)."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(scheduled_tasks)"))]
            if "notifications_enabled" not in cols:
                conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN notifications_enabled BOOLEAN DEFAULT 1"))
                conn.commit()
                logging.getLogger(__name__).info("Added notifications_enabled column to scheduled_tasks")
    except Exception as e:
        logging.getLogger(__name__).warning(f"notifications_enabled migration: {e}")


def _migrate_add_crew_member_id():
    """Add crew_member_id column to sessions and scheduled_tasks tables if missing."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(sessions)"))]
            if "crew_member_id" not in cols:
                conn.execute(text("ALTER TABLE sessions ADD COLUMN crew_member_id TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added crew_member_id column to sessions")
            cols2 = [r[1] for r in conn.execute(text("PRAGMA table_info(scheduled_tasks)"))]
            if "crew_member_id" not in cols2:
                conn.execute(text("ALTER TABLE scheduled_tasks ADD COLUMN crew_member_id TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added crew_member_id column to scheduled_tasks")
    except Exception as e:
        logging.getLogger(__name__).warning(f"crew_member_id migration: {e}")

def _migrate_add_assistant_columns():
    """Add is_default_assistant + timezone columns to crew_members for the personal-assistant feature."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(crew_members)"))]
            if "is_default_assistant" not in cols:
                conn.execute(text("ALTER TABLE crew_members ADD COLUMN is_default_assistant BOOLEAN DEFAULT 0"))
                conn.commit()
                logging.getLogger(__name__).info("Added is_default_assistant column to crew_members")
            if "timezone" not in cols:
                conn.execute(text("ALTER TABLE crew_members ADD COLUMN timezone TEXT"))
                conn.commit()
                logging.getLogger(__name__).info("Added timezone column to crew_members")
    except Exception as e:
        logging.getLogger(__name__).warning(f"assistant columns migration: {e}")





class LedgerEntry(TimestampMixin, Base):
    """`P24-30` · One line of a person's ledger — the table the finance agents
    keep (`ledger_table`): what came in, what went out, what is owed and owing.

    A new table only, so `init_db`'s `create_all` is the whole migration. Rows
    are the person's own (`owner`); an agent that writes one marks `source`.
    `amount` is positive; `kind` says which way the money goes.
    """
    __tablename__ = "ledger_entries"

    id           = Column(String, primary_key=True, index=True)
    owner        = Column(String, nullable=True, index=True)
    date         = Column(String, index=True)               # YYYY-MM-DD
    kind         = Column(String, index=True)               # income | expense | invoice | bill | payroll | transfer | tax
    account      = Column(String, default="")               # bank, card, cash, …
    category     = Column(String, default="", index=True)   # the person's own chart: rent, software, sales, …
    counterparty = Column(String, default="", index=True)   # who paid or was paid
    amount       = Column(Float, default=0.0)
    currency     = Column(String, default="")
    memo         = Column(Text, nullable=True)
    status       = Column(String, default="posted", index=True)  # posted | open | paid | void | draft
    due          = Column(String, nullable=True)            # YYYY-MM-DD, for an invoice or a bill
    ref          = Column(String, nullable=True)            # invoice or bill number, receipt id
    source       = Column(String, default="user")           # user | agent | import


class Note(TimestampMixin, Base):
    """A Google Keep-style note or checklist."""
    __tablename__ = "notes"

    id         = Column(String, primary_key=True, index=True)
    owner      = Column(String, nullable=True, index=True)
    owner_id   = Column(String(36), nullable=True, index=True)  # `B2551`: the owner's account id (src/owner_ids.py)
    title      = Column(String, default="")
    content    = Column(Text, nullable=True)
    items      = Column(Text, nullable=True)       # JSON string of [{text, done}]
    note_type  = Column(String, default="note")     # "note" or "checklist"
    color      = Column(String, nullable=True)
    label      = Column(String, nullable=True)
    pinned     = Column(Boolean, default=False)
    archived   = Column(Boolean, default=False)
    due_date   = Column(String, nullable=True)
    source     = Column(String, default="user")     # "user" or "agent"
    session_id = Column(String, nullable=True)
    sort_order = Column(Integer, default=0)
    image_url  = Column(String, nullable=True)      # uploaded image URL (relative path)
    repeat     = Column(String, default="none")     # none, daily, weekly, monthly, yearly
    # (`B1480`: `ai_classification` and `ai_content_hash` were "populated by
    # /api/notes/{id}/classify", a route that does not exist; nothing wrote
    # either. Gone; an install that has them keeps them, unused.)
    # Chat session spawned by the note's "Agent" button (solve-this-todo).
    # The note shows a clickable tag that opens this session for review.
    agent_session_id  = Column(String, nullable=True)
    # `B80`. A note-level solve used to record the session id and nothing else,
    # so a run that outlived the page that started it could not be found,
    # resumed or stopped — the ⋯ menu had no way to tell a run still in flight
    # from one that finished last week. These three are the rest of the
    # bookkeeping a checklist item already carries inside the `items` JSON;
    # a note-level run is not an item, so they are columns.
    agent_status              = Column(String, nullable=True)
    agent_session_title       = Column(String, nullable=True)
    agent_stream_completed_at = Column(String, nullable=True)


class NoteVersion(Base):
    """`B2491`. A past state of a note's words: its title, text, checklist and
    kind, kept when an edit replaced them, so a person can look back and put
    one back. `source` says whose change replaced this state: `user` (their
    own edit), `agent` (the assistant's) or `restore` (a version put back).
    Every agent edit keeps one, so the assistant's change can be undone.
    `owner` is the note's, so account export and erase cover these rows the
    way they cover notes (`src/account_data.py` `_person_tables`). No foreign
    key, as `notes` has none to point at; the three places that delete a note
    delete its versions (`src/note_versions.py` `drop_note_versions`). A new
    table, so `init_db`'s `create_all` is the whole migration."""
    __tablename__ = "note_versions"

    id         = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    note_id    = Column(String, nullable=False, index=True)
    owner      = Column(String, nullable=True, index=True)
    title      = Column(String, default="")
    content    = Column(Text, nullable=True)
    items      = Column(Text, nullable=True)       # JSON string of [{text, done}]
    note_type  = Column(String, default="note")
    source     = Column(String, default="user")    # user | agent | restore
    created_at = Column(DateTime, default=utcnow_naive, index=True)


class CalendarCal(TimestampMixin, Base):
    """A calendar (e.g. 'Personal', 'TimeTree')."""
    __tablename__ = "calendars"

    id    = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    name  = Column(String, nullable=False)
    color = Column(String, default="#5b8abf")
    source = Column(String, default="local")  # "local" or "caldav"
    # UUID of the CalDAV account in user prefs that owns this calendar.
    # NULL for local calendars and for CalDAV calendars created before
    # multi-account support was added (treated as "use any configured account").
    account_id = Column(String, nullable=True, index=True)
    caldav_base_url = Column(String, nullable=True)

    events = relationship("CalendarEvent", back_populates="calendar", cascade="all, delete-orphan")


class CalendarEvent(TimestampMixin, Base):
    """A calendar event."""
    __tablename__ = "calendar_events"

    uid         = Column(String, primary_key=True, index=True)
    calendar_id = Column(String, ForeignKey("calendars.id"), nullable=False, index=True)
    summary     = Column(String, nullable=False, default="")
    description = Column(Text, default="")
    location    = Column(String, default="")
    dtstart     = Column(DateTime, nullable=False, index=True)
    dtend       = Column(DateTime, nullable=False)
    all_day     = Column(Boolean, default=False)
    # True when dtstart/dtend are stored as UTC instants (set on import paths
    # that preserve the source TZID). False = legacy naive-local. Drives the
    # `Z`-suffix on serialization so the frontend interprets correctly.
    is_utc      = Column(Boolean, default=False, nullable=False)
    rrule       = Column(String, default="")
    recurrence_exdates = Column(Text, default="")  # JSON list of skipped occurrence starts
    color       = Column(String, nullable=True)  # per-event color override
    status      = Column(String, default="confirmed")  # confirmed, cancelled
    importance  = Column(String, default="normal")    # low | normal | high | critical
    event_type  = Column(String, nullable=True)        # work | personal | health | travel | meal | social | admin | other
    # (`B1480`: `last_pinged` went with its only writer, `action_ping_events`, `B1470`.)
    # "caldav" = pulled from a CalDAV server (so the sync may prune it when it
    # vanishes upstream). NULL/local = created locally (agent, email triage, or
    # a UI event whose write-back failed) and must NOT be pruned by the sync.
    origin      = Column(String, nullable=True, index=True)
    remote_href = Column(String, nullable=True)        # CalDAV object URL for updates/deletes
    remote_etag = Column(String, nullable=True)        # Last seen CalDAV ETag, when available
    caldav_sync_pending = Column(String, nullable=True) # create | update | delete retry marker
    # `B2953`. JSON of what the server's copy said when it and this row last
    # agreed, so a push writes what was changed here since and nothing else.
    remote_seen = Column(Text, nullable=True)

    calendar = relationship("CalendarCal", back_populates="events")


class CalendarDeletedEvent(TimestampMixin, Base):
    """Hidden CalDAV delete tombstone retained until remote delete succeeds."""
    __tablename__ = "caldav_deleted_events"

    uid = Column(String, primary_key=True, index=True)
    owner = Column(String, nullable=True, index=True)
    calendar_id = Column(String, nullable=True, index=True)
    remote_href = Column(String, nullable=True)
    remote_etag = Column(String, nullable=True)
    caldav_base_url = Column(String, nullable=True)
    summary = Column(String, nullable=True)
    last_error = Column(Text, nullable=True)


# `B1467`. An `Integration` model ("email, RSS, webhook") sat here unused:
# integrations are stored in `data/integrations.json` (`src/integrations.py`).
# Gone; an install that has the `integrations` table keeps it, unused.


def _migrate_email_account_default_invariant():
    """Normalize legacy duplicates and install durable at-most-one enforcement.

    Older databases only had a non-unique ``(owner, is_default)`` lookup index.
    Keep the oldest default deterministically in each normalized owner scope,
    then add the same partial functional unique index used for fresh schemas.
    """
    dialect_name = engine.dialect.name
    index_ddl = _EMAIL_ACCOUNT_DEFAULT_INDEX_DDL.get(dialect_name)
    if index_ddl is None:
        logger.warning(
            "Email-account default uniqueness is not available for database "
            "dialect %s; mutations remain serialized but are not protected by "
            "a database constraint",
            dialect_name,
        )
        return

    try:
        with engine.begin() as conn:
            if not inspect(conn).has_table(EmailAccount.__tablename__):
                return
            default_rows = conn.execute(text("""
                SELECT id, owner
                FROM email_accounts
                WHERE is_default IS TRUE
                ORDER BY
                    COALESCE(owner, ''),
                    CASE WHEN created_at IS NULL THEN 1 ELSE 0 END,
                    created_at,
                    id
            """)).mappings()
            seen_owner_keys = set()
            duplicate_ids = []
            for row in default_rows:
                owner_key = row["owner"] or ""
                if owner_key in seen_owner_keys:
                    duplicate_ids.append(row["id"])
                else:
                    seen_owner_keys.add(owner_key)

            for account_id in duplicate_ids:
                conn.execute(
                    text("UPDATE email_accounts SET is_default = :value WHERE id = :id"),
                    {"value": False, "id": account_id},
                )
            conn.execute(text(index_ddl))

        if duplicate_ids:
            logger.warning(
                "Normalized %d duplicate default email account(s) before "
                "installing %s",
                len(duplicate_ids),
                _EMAIL_ACCOUNT_DEFAULT_INDEX,
            )
    except Exception:
        # Starting without the constraint would silently retain the race this
        # migration is intended to close.  Fail startup so an operator sees and
        # can repair an incompatible schema instead of accepting unsafe writes.
        logger.exception("Failed to enforce the email-account default invariant")
        raise


def _migrate_seed_email_account():
    """Atomically seed one legacy default account when no account exists.

    Reading settings is intentionally done before taking the owner mutex.  The
    decisive emptiness check and insert share one locked transaction, so two
    application workers starting together cannot both seed a default row.
    """
    import json as _json
    import uuid as _uuid

    settings_file = Path(SETTINGS_FILE)
    if not settings_file.exists():
        return
    try:
        s = _json.loads(settings_file.read_text(encoding="utf-8"))
    except Exception:
        return

    imap_host = (s.get("imap_host") or "").strip()
    smtp_host = (s.get("smtp_host") or "").strip()
    if not imap_host and not smtp_host:
        return

    db = None
    try:
        if not inspect(engine).has_table(EmailAccount.__tablename__):
            return
        db = SessionLocal()
        lock_email_account_owner_mutations(db, "")
        existing = db.execute(text("SELECT COUNT(*) FROM email_accounts")).scalar() or 0
        if existing > 0:
            return

        now = utcnow_naive()
        db.execute(text("""
            INSERT INTO email_accounts
              (id, owner, name, is_default, enabled,
               imap_host, imap_port, imap_user, imap_password, imap_starttls,
               smtp_host, smtp_port, smtp_user, smtp_password,
               from_address, created_at, updated_at)
            VALUES
              (:id, :owner, :name, :is_default, :enabled,
               :imap_host, :imap_port, :imap_user, :imap_password, :imap_starttls,
               :smtp_host, :smtp_port, :smtp_user, :smtp_password,
               :from_address, :created_at, :updated_at)
        """), {
            "id": _uuid.uuid4().hex,
            "owner": None,
            "name": "Default",
            "is_default": True,
            "enabled": True,
            "imap_host": imap_host,
            "imap_port": int(s.get("imap_port") or 993),
            "imap_user": s.get("imap_user") or "",
            "imap_password": s.get("imap_password") or "",
            "imap_starttls": bool(s.get("imap_starttls", True)),
            "smtp_host": smtp_host,
            "smtp_port": int(s.get("smtp_port") or 465),
            "smtp_user": s.get("smtp_user") or "",
            "smtp_password": s.get("smtp_password") or "",
            "from_address": s.get("email_from") or "",
            "created_at": now,
            "updated_at": now,
        })
        db.commit()
        logger.info("Seeded email_accounts 'Default' from settings.json")
    except Exception as e:
        if db is not None:
            db.rollback()
        logger.warning("seed email account migration: %s", e)
    finally:
        if db is not None:
            db.close()


# WARNING: Foreign-key enforcement is enabled globally for all SQLite connections.
# Any future migrations or schema changes that temporarily violate foreign-key
# constraints will fail. To perform such operations, foreign_keys must be
# temporarily disabled around the migration workflow.
def _migrate_add_missing_columns(bind=None):
    """`B2458`. Every column and index the models name and the database lacks,
    on a database that is not SQLite.

    `create_all` makes a table that is missing and leaves one that is there as
    it found it, so a Postgres database made by an older Pantheon never got a
    column added since: the ``_migrate_add_*`` functions below read the SQLite
    file by its path and return when there is none, which on Postgres is
    always. This compares the models with what the inspector reports and adds
    the difference with a plain ``ALTER TABLE ... ADD COLUMN``, typed by the
    database's own dialect. A column the model requires is added with the
    model's default where it has one, and as nullable where it has none, so a
    table with rows in it still takes it. SQLite keeps its own migrations, which
    this leaves alone. Idempotent: a column that is there is left as it is."""
    bind = bind or engine
    if bind.dialect.name == "sqlite":
        return []
    log = logging.getLogger(__name__)
    added = []
    try:
        insp = inspect(bind)
        present = set(insp.get_table_names())
        with bind.begin() as conn:
            for table in Base.metadata.sorted_tables:
                if table.name not in present:
                    continue
                have = {c["name"] for c in insp.get_columns(table.name)}
                for column in table.columns:
                    if column.name in have:
                        continue
                    ddl = f"{column.type.compile(dialect=bind.dialect)}"
                    default = _column_default_sql(column, bind)
                    if default is not None:
                        ddl += f" DEFAULT {default}"
                        if not column.nullable:
                            ddl += " NOT NULL"
                    preparer = bind.dialect.identifier_preparer
                    conn.execute(text(
                        f"ALTER TABLE {preparer.quote(table.name)} "
                        f"ADD COLUMN {preparer.quote(column.name)} {ddl}"))
                    added.append(f"{table.name}.{column.name}")
            for table in Base.metadata.sorted_tables:
                if table.name not in present:
                    continue
                for index in table.indexes:
                    index.create(bind=conn, checkfirst=True)
    except Exception as exc:
        log.warning("Adding the columns this database lacks failed: %s", exc)
        return added
    if added:
        log.info("Migrated: added %d column(s): %s", len(added), ", ".join(added))
    return added


def _column_default_sql(column, bind):
    """The SQL for a column's default, or None: the model's server default
    where it states one, else its Python default when that is a plain value."""
    server = column.server_default
    if server is not None and getattr(server, "arg", None) is not None:
        arg = server.arg
        return arg if isinstance(arg, str) else str(arg.compile(dialect=bind.dialect))
    python = column.default
    if python is None or not getattr(python, "is_scalar", False):
        return None
    value = python.arg
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


#: The Postgres advisory lock `init_db` holds: any number no one else uses.
_INIT_LOCK = 0x50414E5448454F4E       # "PANTHEON"


def _one_copy_at_a_time(work):
    """Copies of Pantheon that start together on one Postgres database make and
    upgrade it one after another. Side by side, each saw a table missing and
    made it, and all but the first stopped with an error. The lock is the
    database's own and goes with the connection, so a copy that dies in the
    middle leaves none. Nothing on SQLite, which is one copy's file."""
    @functools.wraps(work)
    def run(*args, **kwargs):
        if engine.dialect.name != "postgresql":
            return work(*args, **kwargs)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            held = False
            try:
                conn.exec_driver_sql("SET lock_timeout = '300s'")
                conn.exec_driver_sql(f"SELECT pg_advisory_lock({_INIT_LOCK})")
                held = True
            except Exception as exc:  # noqa: BLE001 — go on as one copy alone would
                logger.warning("Could not wait for another copy to set the database up: %s", exc)
            finally:
                conn.exec_driver_sql("RESET lock_timeout")
            try:
                return work(*args, **kwargs)
            finally:
                if held:
                    conn.exec_driver_sql(f"SELECT pg_advisory_unlock({_INIT_LOCK})")
    return run


@_one_copy_at_a_time
def init_db():
    """
    Initialize the database by creating all tables.
    Should be called when starting the application.
    """
    _migrate_model_endpoints()
    Base.metadata.create_all(bind=engine)
    _migrate_add_session_apollo_space()          # `B2954`: before the next adds the column bare
    _migrate_add_missing_columns()               # `B2458`: Postgres, before any read
    # `B2411`. First, before anything below reads a session through the ORM,
    # whose SELECT names these columns.
    _migrate_add_label_columns()
    _migrate_add_owner_ids()                     # `B2551`, before any read
    _migrate_add_apollo_keep_going_columns()
    _migrate_add_collab_board_columns()          # `B2556`
    _migrate_add_board_planning_columns()        # `B2710`
    _migrate_add_collab_document_columns()       # `B2557`
    _migrate_add_page_layout_columns()           # `B2558`
    _migrate_add_template_scope_columns()        # `B2559`
    _migrate_add_chat_author_column()            # `B2562`
    _migrate_add_goal_handoff_column()           # `B2567`
    _migrate_add_webhook_scope_columns()
    _seed_sensitivity_labels()
    _migrate_switch_on_confidential()
    # Lock the DB file (and any SQLite sidecars) to 0o600 — it holds bearer-token
    # + bcrypt hashes and encrypted provider keys. POSIX only; safe_chmod no-ops
    # on Windows (ACL-restricted profile dir) and the path helper returns None for
    # Postgres / in-memory. Must stay AFTER create_all: the file is born here at
    # the umask default, and nothing below resets the mode. The path comes from
    # engine.url (SQLAlchemy's parsed URL), so a driver-qualified or query-tagged
    # DATABASE_URL still resolves to the real file instead of slipping through.
    db_path = _sqlite_db_path(engine.url)
    if db_path is not None:
        # Fail closed-loud on the main file: this is the only access control on
        # it, so if the chmod genuinely fails (read-only FS, foreign owner) an
        # operator should hear about it. safe_chmod also returns False as a
        # Windows no-op, so guard on IS_WINDOWS to avoid a spurious warning there.
        if not safe_chmod(db_path, 0o600) and not IS_WINDOWS:
            logger.warning(
                "Could not restrict %s to 0o600; it holds secrets and may be "
                "world-readable. Check filesystem permissions and ownership.",
                db_path,
            )
        # Re-lock any sidecars present at startup. New ones inherit the main
        # file's mode (now 0o600, since we set it first), and they're usually
        # absent here, but a stale -wal/-shm/-journal left by an older 0o644
        # install could still expose secret pages. Absent sidecars are the
        # normal case, not an error — only a failed chmod warrants a warning.
        for suffix in _SQLITE_SIDECARS:
            sidecar = db_path + suffix
            if (
                os.path.exists(sidecar)
                and not safe_chmod(sidecar, 0o600)
                and not IS_WINDOWS
            ):
                logger.warning(
                    "Could not restrict %s to 0o600; it may expose DB pages.",
                    sidecar,
                )
    _migrate_add_hidden_models_column()
    _migrate_add_cached_models_column()
    _migrate_add_pinned_models_column()
    _migrate_add_notes_sort_order()
    _migrate_add_model_type_column()
    _migrate_add_model_endpoint_refresh_columns()
    _migrate_add_model_endpoint_owner_column()
    _migrate_add_provider_auth_id_column()
    _migrate_add_supports_tools_column()
    _migrate_add_cookbook_serve_session_id_column()   # `B1928`
    _migrate_add_forge_name_column()                  # `B2101`
    _migrate_add_comparison_vote_meta_column()
    _migrate_add_task_run_model_column()
    _migrate_add_vault_item_agents()
    _migrate_add_task_run_steps_column()
    _migrate_add_task_run_trigger_column()     # `B1861`
    _migrate_add_task_run_node_columns()
    _migrate_add_scheduled_task_else_column()
    _migrate_add_scheduled_task_execution_columns()
    _migrate_add_owner_column()
    _migrate_add_document_archived_column()
    _migrate_add_last_message_at_column()
    _migrate_add_events_name_column()
    _migrate_add_apollo_space_columns()          # Apollo phase 3, Spaces
    _migrate_add_reasoning_cache_model_columns() # B2242, B2241's model-swap columns
    _migrate_add_telemetry_source_options()      # B2629, a non-Prometheus source's options
    _migrate_tool_allow_rule_effects()           # `B2328`, code-ide P8: deny, ask, per project
    _migrate_add_folder_column()
    _migrate_add_token_columns()
    _migrate_add_mode_column()
    _migrate_add_approval_mode_column()
    _migrate_add_multiuser_owner_columns()
    _migrate_add_gallery_caption_column()
    _migrate_add_api_token_scopes_column()
    _migrate_backfill_document_owner_from_session()
    _migrate_assign_legacy_owner()
    _migrate_add_tidy_verdict()
    _migrate_add_doc_source_email_cols()
    _migrate_add_document_folder_column()


    _migrate_add_document_source_name_column()
    _migrate_add_document_provenance_column()   # `B1325`
    _migrate_add_oauth_config()
    _migrate_add_email_oauth_columns()
    _migrate_add_task_automation_columns()
    _migrate_add_disabled_tools()
    _migrate_add_mcp_tool_overrides_column()
    _migrate_add_mcp_oauth_tokens_column()
    _migrate_add_task_v2_columns()
    _migrate_add_notifications_enabled()
    _migrate_drop_ping_notes_tasks()
    _migrate_add_crew_member_id()
    _migrate_add_assistant_columns()
    _migrate_add_email_smtp_security()
    _migrate_email_account_default_invariant()
    _migrate_seed_email_account()
    _migrate_add_calendar_metadata()
    _migrate_add_calendar_is_utc()
    _migrate_add_calendar_origin()
    _migrate_add_calendar_account_id()
    _migrate_add_caldav_sync_columns()
    _migrate_add_calendar_recurrence_exdates()
    _migrate_chat_messages_fts()
    _migrate_encrypt_email_passwords()
    _migrate_encrypt_signatures()
    _migrate_encrypt_endpoint_keys()
    _migrate_seal_chat_keys()          # `B2955`
    _migrate_encrypt_mcp_env()
    _migrate_backfill_task_folders()
    _migrate_reclassify_admin_refusals()


def _migrate_add_label_columns(bind=None):
    """`B2411`. The label columns on ``sessions`` and ``chat_messages``, on
    any database: added through SQLAlchemy's inspector and a plain ``ALTER
    TABLE ... ADD COLUMN``, which SQLite and Postgres both take, so this needs
    no PRAGMA. Idempotent: a column that is there is left alone."""
    bind = bind or engine
    log = logging.getLogger(__name__)
    wanted = {
        "sessions": (("label_set", "VARCHAR"), ("sealed", "BOOLEAN NOT NULL DEFAULT FALSE"),
                     ("compartment", "VARCHAR"),                           # `B2427`
                     ("headers_sealed", "TEXT")),                          # `B2955`
        "chat_messages": (("sealed", "BOOLEAN NOT NULL DEFAULT FALSE"),),
        "chat_tags": (("sealed_display", "TEXT"),),
        "chat_tag_events": (("sealed_detail", "TEXT"),),
        "model_endpoints": (("baa_on_file", "BOOLEAN NOT NULL DEFAULT FALSE"),   # `B2417`
                            ("model_settings", "TEXT")),                 # `B2476`
        "sensitivity_labels": (("recovery_confirmed_at", "TIMESTAMP"),     # `B2424`
                               ("key_locked_at", "TIMESTAMP")),            # `B2425`
        # `B2429`. Apollo goals made under labels.
        "apollo_tasks": (("label_set", "VARCHAR"), ("sealed", "BOOLEAN NOT NULL DEFAULT FALSE")),
        "apollo_messages": (("sealed", "BOOLEAN NOT NULL DEFAULT FALSE"),),
        "apollo_progress": (("sealed", "BOOLEAN NOT NULL DEFAULT FALSE"),),
    }
    try:
        insp = inspect(bind)
        tables = set(insp.get_table_names())
        with bind.begin() as conn:
            for table, columns in wanted.items():
                if table not in tables:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for name, ddl in columns:
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_sessions_owner_label_set "
                "ON sessions (owner, label_set)"))
    except Exception as e:
        log.warning("label columns migration failed: %s", e)


def _migrate_add_owner_ids(bind=None):
    """`B2551`. ``owner_id`` beside ``owner`` on every table that can be shared,
    and ``invitee_id`` beside ``invitee`` on ``design_shares``
    (`src.owner_ids`). On SQLite, the database file (and any sidecar) is
    retired to ``data/retired`` first (`B2453`). With no copy the columns are
    still added, empty, since the code reads them, but no id is written: the
    backfill waits for a start that can make the copy, and names decide as
    before. On
    Postgres `_migrate_add_missing_columns` has already added them; this adds
    nothing there. Idempotent: a column that is there is left alone."""
    from src.owner_ids import ID_COLUMNS
    bind = bind or engine
    log = logging.getLogger(__name__)
    try:
        insp = inspect(bind)
        present = set(insp.get_table_names())
        missing = []
        for table, _name, column in ID_COLUMNS:
            if table in present and column not in {
                    c["name"] for c in insp.get_columns(table)}:
                missing.append((table, column))
        if not missing:
            return []
        db_path = _sqlite_db_path(bind.url)
        if db_path is not None:
            from src.retired_stores import retire
            try:
                retire(os.path.dirname(db_path) or ".", "pre-owner-ids",
                       [db_path] + [db_path + s for s in _SQLITE_SIDECARS],
                       note="The database before shareable rows carried their "
                            "owner's account id (B2551).")
            except Exception as e:  # noqa: BLE001 — no copy, no ids written
                # The code reads these columns, so they are added either way
                # (empty, nullable: nothing is changed in a row). What the copy
                # protects is the backfill, which writes ids into rows; it waits
                # for a start that can make the copy, and names decide until then.
                from src import owner_ids
                owner_ids.BACKFILL_HELD = str(e) or e.__class__.__name__
                log.error("Could not retire a copy of the database, so owner ids "
                          "are not filled in this start: %s", e)
        with bind.begin() as conn:
            for table, column in missing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} VARCHAR(36)"))
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_{column} "
                                  f"ON {table} ({column})"))
        return missing
    except Exception as e:  # noqa: BLE001 — names still decide
        log.warning("owner id columns migration failed: %s", e)
        return []


def _migrate_add_apollo_keep_going_columns(bind=None):
    """Why a goal asks (`apollo_tasks.ask_kind`) and how often its lead was
    sent back to its own plan (`apollo_progress.kept_going*`), the owner's
    Keystone test (2026-12-05). Same pattern as `_migrate_add_label_columns`:
    the inspector and a plain ADD COLUMN, idempotent. Also keep the aborted
    attempt a person restarted (`apollo_tasks.restart_after_run`)."""
    bind = bind or engine
    wanted = {
        "apollo_tasks": (("ask_kind", "VARCHAR"), ("restart_after_run", "VARCHAR"), ("restart_id", "VARCHAR")),
        "apollo_progress": (("kept_going", "INTEGER NOT NULL DEFAULT 0"),
                            ("kept_going_idle", "INTEGER NOT NULL DEFAULT 0"),
                            ("kept_going_done", "INTEGER NOT NULL DEFAULT 0")),
    }
    try:
        tables = set(inspect(bind).get_table_names())
        with bind.begin() as conn:
            for table, columns in wanted.items():
                if table not in tables:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for name, ddl in columns:
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    except Exception as e:
        logging.getLogger(__name__).warning("apollo keep-going columns migration failed: %s", e)


def _migrate_add_collab_board_columns(bind=None):
    """`B2556`. A board's group (`boards.group_id`) and a group's monthly
    budget (`groups.budget_tokens`), team collaboration phase 5. The same
    pattern as `_migrate_add_apollo_keep_going_columns`: the inspector and a
    plain ADD COLUMN, nullable, idempotent."""
    bind = bind or engine
    wanted = {"boards": (("group_id", "VARCHAR(36)"),), "groups": (("budget_tokens", "INTEGER"),)}
    try:
        tables = set(inspect(bind).get_table_names())
        with bind.begin() as conn:
            for table, columns in wanted.items():
                if table not in tables:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for name, ddl in columns:
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    except Exception as e:
        logging.getLogger(__name__).warning("board and group budget columns migration failed: %s", e)


def _migrate_add_board_planning_columns(bind=None):
    """`B2710`. How a board is planned (`boards.method`, `sprint_days`) and a
    card's place in the plan (`board_cards.stage_id`, `points`, `starts`).
    `board_stages` is a new table, so `create_all` makes it. Nullable and
    idempotent, as `B2556`'s: a board made before this is on Flow, which is
    what it always was."""
    bind = bind or engine
    wanted = {"boards": (("method", "VARCHAR(16)"), ("sprint_days", "INTEGER")),
              "board_cards": (("stage_id", "VARCHAR(36)"), ("points", "INTEGER"),
                              ("starts", "TIMESTAMP"))}
    try:
        tables = set(inspect(bind).get_table_names())
        with bind.begin() as conn:
            for table, columns in wanted.items():
                if table not in tables:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for name, ddl in columns:
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            if "board_cards" in tables:
                conn.execute(text("CREATE INDEX IF NOT EXISTS ix_board_cards_stage_id "
                                  "ON board_cards (stage_id)"))
    except Exception as e:
        logging.getLogger(__name__).warning("board planning columns migration failed: %s", e)


def _migrate_add_collab_document_columns(bind=None):
    """`B2557`. Who saved a document version (`document_versions.author_id`),
    and who wrote a comment and which one it answers
    (`document_comments.author`, `reply_to`), team collaboration phase 6.
    Every comment before this was its document owner's, so an old comment's
    author is its `owner`. Nullable and idempotent, as `B2556`'s."""
    bind = bind or engine
    wanted = {"document_versions": (("author_id", "VARCHAR(36)"),),
              "document_comments": (("author", "VARCHAR"), ("reply_to", "VARCHAR"))}
    try:
        tables = set(inspect(bind).get_table_names())
        with bind.begin() as conn:
            for table, columns in wanted.items():
                if table not in tables:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for name, ddl in columns:
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            if "document_comments" in tables:
                conn.execute(text("UPDATE document_comments SET author = owner WHERE author IS NULL"))
    except Exception as e:
        logging.getLogger(__name__).warning("document collaboration columns migration failed: %s", e)


def _migrate_add_page_layout_columns(bind=None):
    """`B2558`. A document's and a template's page (`layout`), team
    collaboration phase 6b. Nullable, and NULL is how every page looked
    before; idempotent, as `B2557`'s."""
    bind = bind or engine
    try:
        tables = set(inspect(bind).get_table_names())
        with bind.begin() as conn:
            for table in ("documents", "document_templates"):
                if table not in tables:
                    continue
                if "layout" not in {c["name"] for c in inspect(conn).get_columns(table)}:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN layout TEXT"))
    except Exception as e:
        logging.getLogger(__name__).warning("page layout columns migration failed: %s", e)


def _migrate_add_template_scope_columns(bind=None):
    """`B2559`. Who a template is for, its versions and locks, and which
    template a document came from (team collaboration phase 6b). Every
    template already kept is its owner's ("personal", version 1); every
    document already kept came from no template. Idempotent."""
    bind = bind or engine
    wanted = {
        "document_templates": (("scope", "VARCHAR(16) NOT NULL DEFAULT 'personal'"), ("group_id", "VARCHAR(36)"),
                               ("source_id", "VARCHAR"), ("published_by_id", "VARCHAR(36)"),
                               ("version", "INTEGER NOT NULL DEFAULT 1"), ("locked", "TEXT"),
                               ("withdrawn_at", "DATETIME")),
        "documents": (("template_id", "VARCHAR"), ("template_version", "INTEGER"), ("locked_parts", "TEXT")),
    }
    try:
        tables = set(inspect(bind).get_table_names())
        with bind.begin() as conn:
            for table, columns in wanted.items():
                if table not in tables:
                    continue
                have = {c["name"] for c in inspect(conn).get_columns(table)}
                for name, kind in columns:
                    if name not in have:
                        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {kind}"))
    except Exception as e:
        logging.getLogger(__name__).warning("template scope columns migration failed: %s", e)


#: `B2411`. The labels a new install starts with (plan section 3, Dec 3
#: rulings). Every value is the admin's to change; a seed is written only
#: when its key is missing, so an edit is never undone by a restart.
#: Confidential and Trade Secret start off: they ship air-gapped, and
#: separate storage arrives with `labels-4-airgap`.
SEED_LABELS = (
    dict(key="health", name="Health", level=2, color_token="--label-health",
         cloud_policy="allow", key_mode="simple", isolation="standard",
         export_allowed=True, enabled=True),
    dict(key="legal", name="Legal", level=2, color_token="--label-legal",
         cloud_policy="allow", key_mode="simple", isolation="standard",
         export_allowed=True, enabled=True),
    dict(key="financial", name="Financial", level=2, color_token="--label-financial",
         cloud_policy="allow", key_mode="simple", isolation="standard",
         export_allowed=True, enabled=True),
    dict(key="confidential", name="Confidential", level=2, color_token="--label-confidential",
         cloud_policy="local_only", key_mode="simple", isolation="airgap",
         export_allowed=False, enabled=True),
    dict(key="trade_secret", name="Trade Secret", level=3, color_token="--label-trade-secret",
         cloud_policy="local_only", key_mode="strict", isolation="airgap",
         export_allowed=False, enabled=False),
)


def _migrate_add_chat_author_column(bind=None):
    """`B2562`. Who sent a message in a chat (`chat_messages.author_id`),
    team collaboration phase 7. NULL is how every message read before a chat
    had participants: its owner's. Nullable and idempotent, as `B2557`'s."""
    bind = bind or engine
    try:
        if "chat_messages" not in set(inspect(bind).get_table_names()):
            return
        with bind.begin() as conn:
            have = {c["name"] for c in inspect(conn).get_columns("chat_messages")}
            if "author_id" not in have:
                conn.execute(text("ALTER TABLE chat_messages ADD COLUMN author_id VARCHAR(36)"))
    except Exception as e:
        logging.getLogger(__name__).warning("chat author column migration failed: %s", e)


def _migrate_add_webhook_scope_columns(bind=None):
    """Whose events a webhook hears and where it may be delivered
    (`webhooks.only_for_id`, `webhooks.public_only`). NULL in both is what every
    webhook did before: every chat, and an address on the LAN allowed."""
    bind = bind or engine
    try:
        if "webhooks" not in set(inspect(bind).get_table_names()):
            return
        with bind.begin() as conn:
            have = {c["name"] for c in inspect(conn).get_columns("webhooks")}
            for name, kind in (("only_for_id", "VARCHAR(36)"), ("public_only", "BOOLEAN")):
                if name not in have:
                    conn.execute(text(f"ALTER TABLE webhooks ADD COLUMN {name} {kind}"))
    except Exception as e:
        logging.getLogger(__name__).warning("webhook scope column migration failed: %s", e)


def _migrate_add_goal_handoff_column(bind=None):
    """`B2567`. Who a goal in a group space is handed to
    (`apollo_tasks.handed_to_id`), team collaboration phase 9. NULL is every
    goal before it: its keeper's alone. Nullable and idempotent."""
    bind = bind or engine
    try:
        if "apollo_tasks" not in set(inspect(bind).get_table_names()):
            return
        with bind.begin() as conn:
            have = {c["name"] for c in inspect(conn).get_columns("apollo_tasks")}
            if "handed_to_id" not in have:
                conn.execute(text("ALTER TABLE apollo_tasks ADD COLUMN handed_to_id VARCHAR(36)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_apollo_tasks_handed_to_id "
                              "ON apollo_tasks (handed_to_id)"))
    except Exception as e:
        logging.getLogger(__name__).warning("goal hand-off column migration failed: %s", e)


def _seed_sensitivity_labels(bind=None):
    """Write each seed label whose key is missing (`B2411`)."""
    factory = sessionmaker(bind=bind) if bind is not None else SessionLocal
    db = factory()
    try:
        have = {k for (k,) in db.query(SensitivityLabel.key).all()}
        for seed in SEED_LABELS:
            if seed["key"] not in have:
                db.add(SensitivityLabel(builtin=True, audit_retention_days=2190,
                                        label_memory=False, **seed))
        db.commit()
    except Exception as e:
        db.rollback()
        logging.getLogger(__name__).warning("label seed failed: %s", e)
    finally:
        db.close()


def _migrate_switch_on_confidential(bind=None):
    """`B2427`. Confidential shipped off, waiting for separate storage; with
    compartments here it is on, as a new install seeds it. Once only: the
    switch is written to the label audit as a catalog change, and any catalog
    change to Confidential (this one, or an admin's) means it is left as it
    is. A label an admin set to standard storage, or one already on, is not
    touched."""
    factory = sessionmaker(bind=bind) if bind is not None else SessionLocal
    db = factory()
    try:
        row = db.get(SensitivityLabel, "confidential")
        if row is None or row.enabled or not row.builtin or row.isolation != "airgap":
            return False
        touched = (db.query(Event.id)
                   .filter(Event.kind == "label_audit", Event.name == "catalog_change",
                           Event.detail.like('%"confidential"%'))
                   .first())
        if touched is not None:
            return False
        row.enabled = True
        db.commit()
    except Exception as e:
        db.rollback()
        logging.getLogger(__name__).warning("switching Confidential on failed: %s", e)
        return False
    finally:
        db.close()
    from src.events import record_label_audit
    record_label_audit("catalog_change", labels=["confidential"], actor="system",
                       detail={"changed": ["enabled"], "why": "separate storage arrived"})
    return True


def _migrate_reclassify_admin_refusals():
    """Re-file pre-`B07` admin-privilege refusals from `error` to `skipped`.

    **Migrated rather than left, and the reason is that leaving them is the
    worse of the two wrongs.** Doing nothing would leave the Errors chip in the
    Activity view showing historical refusals while every new one is filed as
    `skipped` and stays out of it — the same event classified two ways
    depending on when it happened. Anyone reading an error rate across the
    upgrade sees a step change that looks like the product got more reliable,
    and the rows that remain say `error` about something the code beside them
    now documents as not a failure.

    The predicate is exact, which is what makes this safe to run unattended.
    `TaskRun.error` is written at seven sites in `src/task_scheduler.py` and one
    in `task_action_policy`; only the refusal ever ends it with
    `ADMIN_REFUSAL_SUFFIX` (the others write a traceback, an abort reason, a
    commit failure or a "no longer active" line), and a task action name
    cannot contain that sentence because `ADMIN_ONLY_TASK_ACTIONS` is a closed
    frozenset of four identifiers. Narrowing to `status = 'error'` means a row
    already re-filed is not touched again, so the migration is idempotent and a
    later genuine failure of the same task is left alone.

    The cost of migrating is the mirror of the cost of not: a person who
    remembers a red row in Activity will find it grey. That is one-time, it is
    in the direction of the truth, and the row's text is unchanged — it still
    says why the task was paused.
    """
    try:
        from src.task_action_policy import ADMIN_REFUSAL_SUFFIX
    except Exception:
        return
    try:
        with engine.connect() as conn:
            res = conn.execute(
                text(
                    "UPDATE task_runs SET status = 'skipped' "
                    "WHERE status = 'error' AND error LIKE :pat"
                ),
                {"pat": f"%{ADMIN_REFUSAL_SUFFIX}"},
            )
            conn.commit()
            if res.rowcount:
                logging.getLogger(__name__).info(
                    f"Re-filed {res.rowcount} admin-privilege refusal run(s) from "
                    f"'error' to 'skipped' (B07)")
    except Exception as e:
        logging.getLogger(__name__).warning(f"admin refusal reclassification: {e}")


def _migrate_backfill_task_folders():
    """Backfill folder='Tasks' on pre-existing task/research sessions.

    Sessions created by the task scheduler (LLM tasks, action tasks, research
    runs) now set folder='Tasks' at creation time.  This migration tags any
    older sessions that predate that assignment.  Idempotent — only touches
    rows where folder is NULL or empty and the title matches known prefixes.
    """
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        with engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(sessions)"))]
            if "folder" not in cols:
                return
            res = conn.execute(text(
                "UPDATE sessions SET folder = 'Tasks' "
                "WHERE (folder IS NULL OR folder = '') "
                "AND (name LIKE '[Task] %' OR name LIKE '[Research] %')"
            ))
            conn.commit()
            if res.rowcount:
                logging.getLogger(__name__).info(
                    f"Backfilled folder='Tasks' on {res.rowcount} task/research sessions")
    except Exception as e:
        logging.getLogger(__name__).warning(f"task folder backfill: {e}")


def _migrate_chat_messages_fts():
    """Create and backfill the session transcript FTS index for SQLite."""
    if not DATABASE_URL.startswith("sqlite"):
        return

    db_path = DATABASE_URL.replace("sqlite:///", "")
    if db_path == ":memory:":
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        fts_content_expr_new = (
            "CASE WHEN instr(COALESCE(new.content, ''), ';base64,') > 0 "
            "OR instr(COALESCE(new.content, ''), 'data:image/') > 0 "
            "OR instr(COALESCE(new.content, ''), 'data:audio/') > 0 "
            "THEN '[inline media omitted from search index]' "
            "ELSE COALESCE(new.content, '') END"
        )
        fts_content_expr_cm = (
            "CASE WHEN instr(COALESCE(cm.content, ''), ';base64,') > 0 "
            "OR instr(COALESCE(cm.content, ''), 'data:image/') > 0 "
            "OR instr(COALESCE(cm.content, ''), 'data:audio/') > 0 "
            "THEN '[inline media omitted from search index]' "
            "ELSE COALESCE(cm.content, '') END"
        )
        try:
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._pantheon_fts5_probe USING fts5(content)")
            conn.execute("DROP TABLE IF EXISTS temp._pantheon_fts5_probe")
        except Exception as e:
            logging.getLogger(__name__).warning(f"chat_messages FTS migration skipped; FTS5 unavailable: {e}")
            return

        # `B2411`. Rows marked sealed stay out of the index. A table older than
        # the column (one this runs on before `_migrate_add_label_columns`)
        # has no sealed rows, so every row is indexed as it always was.
        has_sealed = any(r[1] == "sealed" for r in conn.execute("PRAGMA table_info(chat_messages)"))
        plain_new = "COALESCE(new.sealed, 0) = 0" if has_sealed else "1"
        plain_cm = "COALESCE(cm.sealed, 0) = 0" if has_sealed else "1"
        conn.executescript(
            f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS chat_messages_fts USING fts5(
                content,
                message_id UNINDEXED,
                session_id UNINDEXED,
                role UNINDEXED
            );

            DROP TRIGGER IF EXISTS chat_messages_fts_ai;
            DROP TRIGGER IF EXISTS chat_messages_fts_ad;
            DROP TRIGGER IF EXISTS chat_messages_fts_au;

            CREATE TRIGGER IF NOT EXISTS chat_messages_fts_ai
            AFTER INSERT ON chat_messages
            WHEN {plain_new} BEGIN
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                VALUES ({fts_content_expr_new}, new.id, new.session_id, new.role);
            END;

            CREATE TRIGGER IF NOT EXISTS chat_messages_fts_ad
            AFTER DELETE ON chat_messages BEGIN
                DELETE FROM chat_messages_fts WHERE message_id = old.id;
            END;

            CREATE TRIGGER IF NOT EXISTS chat_messages_fts_au
            AFTER UPDATE ON chat_messages BEGIN
                DELETE FROM chat_messages_fts WHERE message_id = old.id;
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                SELECT {fts_content_expr_new}, new.id, new.session_id, new.role
                WHERE {plain_new};
            END;
            """
        )
        # `B2018`. `message_id` is UNINDEXED, so a `NOT EXISTS` lookup per
        # message read the whole index for every message, on every start. Its
        # ids go once into a keyed temp table and one join finds the messages
        # it lacks: the same rows as before. The write lock comes first, as the
        # one statement took it: asked for after the read, SQLite refuses it at
        # once while another process writes, and the backfill would be skipped.
        # No row-count gate (upstream's): an index row left by a delete the
        # triggers missed would hide a message they missed.
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _pantheon_fts_message_ids "
            "(message_id TEXT PRIMARY KEY) WITHOUT ROWID"
        )
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM temp._pantheon_fts_message_ids")
        conn.execute(
            "INSERT OR IGNORE INTO temp._pantheon_fts_message_ids(message_id) "
            "SELECT message_id FROM chat_messages_fts"
        )
        conn.execute(
            f"""
            INSERT INTO chat_messages_fts(content, message_id, session_id, role)
            SELECT {fts_content_expr_cm}, cm.id, cm.session_id, cm.role
            FROM chat_messages cm
            LEFT JOIN temp._pantheon_fts_message_ids known ON known.message_id = cm.id
            WHERE known.message_id IS NULL AND {plain_cm}
            """
        )
        # `B2411`. A labeled chat's messages are never in the index: whatever
        # an older start put there for a now-sealed row goes.
        if has_sealed:
            conn.execute(
                "DELETE FROM chat_messages_fts WHERE message_id IN "
                "(SELECT id FROM chat_messages WHERE COALESCE(sealed, 0) = 1)"
            )
        _scrub_legacy_chat_message_fts_media(conn, has_sealed)
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"chat_messages FTS migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _scrub_legacy_chat_message_fts_media(conn, has_sealed: bool = True) -> None:
    """Replace already-indexed inline media rows with searchable text only."""
    try:
        from src.attachment_refs import search_index_text
    except Exception as e:
        logging.getLogger(__name__).warning(f"chat_messages FTS media scrub skipped: {e}")
        return

    try:
        plain = "COALESCE(sealed, 0) = 0" if has_sealed else "1"
        rows = conn.execute(
            f"""
            SELECT id, session_id, role, content
            FROM chat_messages
            WHERE {plain}
              AND (instr(COALESCE(content, ''), ';base64,') > 0
               OR instr(COALESCE(content, ''), 'data:image/') > 0
               OR instr(COALESCE(content, ''), 'data:audio/') > 0)
            """
        ).fetchall()
        for message_id, session_id, role, content in rows:
            conn.execute("DELETE FROM chat_messages_fts WHERE message_id = ?", (message_id,))
            conn.execute(
                """
                INSERT INTO chat_messages_fts(content, message_id, session_id, role)
                VALUES (?, ?, ?, ?)
                """,
                (search_index_text(content), message_id, session_id, role),
            )
    except Exception as e:
        logging.getLogger(__name__).warning(f"chat_messages FTS media scrub failed: {e}")


def _migrate_add_email_smtp_security():
    """Add explicit SMTP security mode for Proton Bridge/custom local SMTP."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(email_accounts)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "smtp_security" not in columns:
            conn.execute("ALTER TABLE email_accounts ADD COLUMN smtp_security TEXT DEFAULT 'ssl'")
            conn.execute(
                "UPDATE email_accounts SET smtp_security = CASE "
                "WHEN COALESCE(smtp_port, 465) = 587 THEN 'starttls' "
                "WHEN COALESCE(smtp_port, 465) = 465 THEN 'ssl' "
                "ELSE 'ssl' END "
                "WHERE smtp_security IS NULL OR smtp_security = ''"
            )
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added smtp_security column to email_accounts")
    except Exception as e:
        logging.getLogger(__name__).warning(f"smtp_security migration skipped: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_encrypt_endpoint_keys():
    """Encrypt any plaintext provider API keys in model_endpoints. Idempotent;
    raw SQL so the EncryptedText decorator isn't applied twice."""
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping endpoint-key migration: {e}")
        return
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, api_key FROM model_endpoints")).fetchall()
            migrated = 0
            for rid, key in rows:
                if key and not is_encrypted(key):
                    conn.execute(text("UPDATE model_endpoints SET api_key = :k WHERE id = :id"),
                                 {"k": encrypt(key), "id": rid})
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext API key on {migrated} endpoint row(s)")
    except Exception as e:
        logger.warning(f"Endpoint-key encryption migration skipped: {e}")


def _migrate_seal_chat_keys(bind=None):
    """`B2955`. Move the provider keys the chats' rows hold in plain text to the
    sealed column. Asked at every start, since an older Pantheon run on the same
    database in between writes the plain one. On SQLite the pages the keys stood
    on are wiped too, and so is the write-ahead log, or the file would go on
    holding them."""
    bind = bind or engine
    try:
        from src.secret_storage import encrypt
        with bind.connect() as conn:
            sqlite = conn.dialect.name == "sqlite"
            if sqlite:
                conn.execute(text("PRAGMA secure_delete=ON"))
            rows = conn.execute(text("SELECT id, CAST(headers AS TEXT) FROM sessions WHERE headers IS NOT NULL "
                                     "AND CAST(headers AS TEXT) NOT IN ('{}', 'null', '')")).fetchall()
            for sid, headers in rows:
                conn.execute(text("UPDATE sessions SET headers_sealed = :h, headers = '{}' "
                                  "WHERE id = :id AND CAST(headers AS TEXT) = :was"),
                             {"h": encrypt(headers), "id": sid, "was": headers})
            conn.commit()
            if rows:
                if sqlite:
                    conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)")).fetchall()
                logger.info(f"Sealed the provider key kept with {len(rows)} chat(s)")
    except Exception as e:
        logger.warning(f"Sealing the chats' provider keys was skipped: {e.__class__.__name__}")


def _migrate_encrypt_mcp_env():
    """Encrypt any plaintext `mcp_servers.env` blobs still in the table.

    `P8-39`. Same shape as the three migrations around it, for the same
    reason: idempotent (a row already prefixed `enc:` is skipped), and raw SQL
    so the `EncryptedText` decorator is not applied a second time on top of
    the ciphertext it is reading back.

    Existing rows are migrated, never orphaned — the value is re-read through
    the model afterwards and comes back as the same JSON string it was."""
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping MCP env migration: {e}")
        return
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, env FROM mcp_servers")).fetchall()
            migrated = 0
            for rid, env in rows:
                if env and not is_encrypted(env):
                    conn.execute(text("UPDATE mcp_servers SET env = :e WHERE id = :id"),
                                 {"e": encrypt(env), "id": rid})
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext env on {migrated} MCP server row(s)")
    except Exception as e:
        logger.warning(f"MCP env encryption migration skipped: {e}")


def _migrate_encrypt_signatures():
    """Encrypt any plaintext signature images still in the signatures table.
    Idempotent — rows already prefixed with `enc:` are skipped. Uses raw SQL
    so the EncryptedText type decorator isn't applied twice."""
    if engine.dialect.name != "sqlite":  # `B2461`: SQLite's own; `_migrate_add_missing_columns` does the rest
        return
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping signature migration: {e}")
        return
    try:
        with engine.connect() as conn:
            # `B1480` stopped declaring `svg`: a database made since has no such
            # column, and one made before keeps it — with whatever it held, so
            # that is still encrypted where it is there.
            cols = {r[1] for r in conn.execute(text("PRAGMA table_info(signatures)")).fetchall()}
            if not cols:
                return
            has_svg = "svg" in cols
            rows = conn.execute(text(
                "SELECT id, data_png, svg FROM signatures" if has_svg
                else "SELECT id, data_png, NULL FROM signatures"
            )).fetchall()
            migrated = 0
            for rid, data_png, svg in rows:
                updates = {}
                if data_png and not is_encrypted(data_png):
                    updates["data_png"] = encrypt(data_png)
                if svg and not is_encrypted(svg):
                    updates["svg"] = encrypt(svg)
                if updates:
                    sets = ", ".join(f"{k} = :{k}" for k in updates)
                    conn.execute(text(f"UPDATE signatures SET {sets} WHERE id = :id"), {**updates, "id": rid})
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext signature(s) on {migrated} row(s)")
    except Exception as e:
        logger.warning(f"Signature encryption migration skipped: {e}")


def _migrate_encrypt_email_passwords():
    """Encrypt any plaintext IMAP/SMTP passwords still in the email_accounts
    table. Idempotent — rows already prefixed with `enc:` are skipped.
    Safe to run on every startup."""
    try:
        from src.secret_storage import encrypt, is_encrypted
    except Exception as e:
        logger.warning(f"secret_storage import failed; skipping password migration: {e}")
        return
    try:
        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT id, imap_password, smtp_password FROM email_accounts"
            )).fetchall()
            migrated = 0
            for row in rows:
                rid, imap_pw, smtp_pw = row
                updates = {}
                if imap_pw and not is_encrypted(imap_pw):
                    updates["imap_password"] = encrypt(imap_pw)
                if smtp_pw and not is_encrypted(smtp_pw):
                    updates["smtp_password"] = encrypt(smtp_pw)
                if updates:
                    sets = ", ".join(f"{k} = :{k}" for k in updates)
                    params = {**updates, "id": rid}
                    conn.execute(text(f"UPDATE email_accounts SET {sets} WHERE id = :id"), params)
                    migrated += 1
            if migrated:
                conn.commit()
                logger.info(f"Encrypted plaintext passwords on {migrated} email account row(s)")
    except Exception as e:
        logger.warning(f"Password migration failed (will retry next start): {e}")


def _migrate_add_calendar_is_utc():
    """Add is_utc column to calendar_events so imported events can preserve
    their original UTC timestamps (Z-suffix on the wire) without touching
    legacy naive-local rows."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendar_events)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "is_utc" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN is_utc BOOLEAN DEFAULT 0 NOT NULL")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'is_utc' column to calendar_events")
    except Exception as e:
        logging.getLogger(__name__).warning(f"is_utc migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_calendar_origin():
    """Add `origin` to calendar_events so the CalDAV sync can tell server-pulled
    rows (prunable when they vanish upstream) from locally-created ones (agent /
    email triage / failed write-back), which must never be pruned. Idempotent."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendar_events)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "origin" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN origin TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_calendar_events_origin ON calendar_events(origin)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'origin' column to calendar_events")
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events.origin migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_calendar_account_id():
    """Add `account_id` to calendars so each CalDAV-backed calendar knows which
    credential set (from caldav_accounts in user prefs) owns it. Idempotent."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendars)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "account_id" not in columns:
            conn.execute("ALTER TABLE calendars ADD COLUMN account_id TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_calendars_account_id ON calendars(account_id)")
            conn.commit()
            logging.getLogger(__name__).info("Migrated: added 'account_id' column to calendars")
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendars.account_id migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_caldav_sync_columns():
    """Add remote CalDAV metadata used for bidirectional sync."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    try:
        conn = sqlite3.connect(db_path)
        ev_columns = [row[1] for row in conn.execute("PRAGMA table_info(calendar_events)").fetchall()]
        if ev_columns and "remote_href" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN remote_href TEXT")
        if ev_columns and "remote_etag" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN remote_etag TEXT")
        if ev_columns and "caldav_sync_pending" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN caldav_sync_pending TEXT")
        if ev_columns and "remote_seen" not in ev_columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN remote_seen TEXT")

        cal_columns = [row[1] for row in conn.execute("PRAGMA table_info(calendars)").fetchall()]
        if cal_columns and "caldav_base_url" not in cal_columns:
            conn.execute("ALTER TABLE calendars ADD COLUMN caldav_base_url TEXT")
        conn.commit()
        conn.close()
    except Exception as e:
        logging.getLogger(__name__).warning(f"CalDAV sync metadata migration failed: {e}")


def _migrate_add_calendar_metadata():
    """Add importance/event_type columns to calendar_events table."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.execute("PRAGMA table_info(calendar_events)")
        columns = [row[1] for row in cursor.fetchall()]
        if columns and "importance" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN importance TEXT DEFAULT 'normal'")
        if columns and "event_type" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN event_type TEXT")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _migrate_add_calendar_recurrence_exdates():
    """Add skipped recurrence occurrences for deleting one instance of a series."""
    import sqlite3
    db_path = DATABASE_URL.replace("sqlite:///", "")
    if not os.path.exists(db_path):
        return
    conn = None
    try:
        conn = sqlite3.connect(db_path)
        columns = [row[1] for row in conn.execute("PRAGMA table_info(calendar_events)").fetchall()]
        if columns and "recurrence_exdates" not in columns:
            conn.execute("ALTER TABLE calendar_events ADD COLUMN recurrence_exdates TEXT DEFAULT ''")
        conn.commit()
    except Exception as e:
        logging.getLogger(__name__).warning(f"calendar_events recurrence_exdates migration failed: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass

def get_db():
    """
    Dependency to get a database session.
    Used in FastAPI routes to inject database sessions.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

from contextlib import contextmanager
from typing import Generator

@contextmanager
def get_db_session() -> Generator:
    """Context manager for database sessions"""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

def bulk_insert_messages(session_id: str, messages: list):
    """Efficiently insert multiple messages"""
    with get_db_session() as db:
        db.bulk_insert_mappings(
            ChatMessage,
            [
                {
                    'session_id': session_id,
                    'role': msg['role'],
                    'content': msg['content'],
                    'timestamp': utcnow_naive()
                }
                for msg in messages
            ]
        )

def cleanup_old_sessions(days: int = 30):
    """Remove sessions older than specified days"""
    from datetime import timedelta
    
    with get_db_session() as db:
        cutoff_date = utcnow_naive() - timedelta(days=days)
        
        deleted_count = db.query(Session).filter(
            Session.archived == True,
            Session.last_accessed < cutoff_date,
            Session.is_important == False
        ).delete()
        
        return deleted_count

def get_session_stats():
    """Get database statistics"""
    with get_db_session() as db:
        stats = {
            'total_sessions': db.query(Session).count(),
            'active_sessions': db.query(Session).filter(Session.archived == False).count(),
            'archived_sessions': db.query(Session).filter(Session.archived == True).count(),
            'total_messages': db.query(ChatMessage).count(),
            'total_memories': db.query(Memory).count()
        }
        return stats

def get_detailed_stats():
    """Get comprehensive database statistics including file size"""
    stats = get_session_stats()  # Use existing function
    
    # Add database file size
    db_size_mb = 0.0
    if "sqlite" in DATABASE_URL:
        db_path = DATABASE_URL.replace("sqlite:///", "")
        if not os.path.isabs(db_path):
            db_path = os.path.abspath(db_path)
        
        if os.path.exists(db_path):
            db_size = os.path.getsize(db_path)
            db_size_mb = round(db_size / (1024 * 1024), 2)
    
    stats['database_size_mb'] = db_size_mb
    return stats

def update_session_last_accessed(session_id: str):
    """Update the last_accessed timestamp for a session"""
    with get_db_session() as db:
        db_session = db.query(Session).filter(Session.id == session_id).first()
        if db_session:
            db_session.last_accessed = utcnow_naive()
            db.commit()
            return True
    return False

def get_session_mode(session_id: str):
    """Return a session's persisted `mode`, or None if unset/unknown.

    Best-effort: never raises (returns None on any DB error) so callers on hot
    request paths needn't guard it. Routed through get_db_session() so the
    connection is always returned to the pool."""
    try:
        with get_db_session() as db:
            return db.query(Session.mode).filter(Session.id == session_id).scalar()
    except Exception:
        logger.warning("Failed to read mode for session %s", session_id)
        return None

def set_session_mode(session_id: str, mode: str) -> bool:
    """Persist a session's `mode`. Best-effort: never raises, returns success.

    Routed through get_db_session() so a failure mid-write (e.g. a SQLite
    'database is locked' under concurrent streams) still returns the connection
    to the pool instead of leaking it — repeated leaks would exhaust it."""
    try:
        with get_db_session() as db:
            db.query(Session).filter(Session.id == session_id).update({"mode": mode})
        return True
    except Exception:
        logger.warning("Failed to persist mode %r for session %s", mode, session_id)
        return False

def get_session_approval_mode(session_id: str):
    """Return a chat's persisted `approval_mode`, or None if unset/unknown.

    `D-2026-10-09-01` §2. Best-effort in the shape of `get_session_mode` above:
    never raises, so the agent loop can ask on a hot path without guarding it,
    and None — an unknown chat, an unmigrated column, a locked database — reads
    as the install default through `src/approval_mode.coerce_approval_mode`,
    which is Manual approve. The one direction a failure here can go is "ask
    the person".
    """
    try:
        with get_db_session() as db:
            return db.query(Session.approval_mode).filter(
                Session.id == session_id).scalar()
    except Exception:
        logger.warning("Failed to read approval_mode for session %s", session_id)
        return None

def set_session_approval_mode(session_id: str, mode: str) -> bool:
    """Persist a chat's `approval_mode`. Best-effort, returns success.

    `D-2026-10-09-01` §2. `set_session_mode`'s shape: routed through
    `get_db_session()` so a write that fails mid-flight still returns the
    connection to the pool. The caller (`src/approval_mode.set_mode_for`) has
    already coerced the value and the route has already checked the privilege.
    """
    try:
        with get_db_session() as db:
            db.query(Session).filter(Session.id == session_id).update(
                {"approval_mode": mode})
        return True
    except Exception:
        logger.warning(
            "Failed to persist approval_mode %r for session %s", mode, session_id)
        return False

def _auto_approve_acceptance_dict(row) -> dict:
    """`B1703`. One `AutoApproveAcceptance` as the routes and the gate read it."""
    import json as _json
    try:
        effects = _json.loads(row.effects or "[]")
    except (TypeError, ValueError):
        effects = []
    return {
        "subject": row.subject, "subject_id": row.subject_id,
        "by": row.accepted_by,
        "at": row.accepted_at.isoformat() + "Z" if row.accepted_at else None,
        "warning_id": row.warning_id, "warning": row.warning,
        "effects": [e for e in effects if isinstance(e, str)] if isinstance(effects, list) else [],
        "withdrawn_at": row.withdrawn_at.isoformat() + "Z" if row.withdrawn_at else None,
    }

def _withdraw_auto_approve(db, subject: str, subject_id: str) -> int:
    rows = db.query(AutoApproveAcceptance).filter(
        AutoApproveAcceptance.subject == subject,
        AutoApproveAcceptance.subject_id == str(subject_id),
        AutoApproveAcceptance.withdrawn_at.is_(None)).all()
    now = utcnow_naive()
    for row in rows:
        row.withdrawn_at = now
    return len(rows)

def record_auto_approve_acceptance(subject: str, subject_id: str, accepted_by: str,
                                   warning_id: str, warning: str, effects=(), *, db=None) -> dict:
    """`B1703`. Record that `accepted_by` accepted `warning` for one chat or
    hire, ending any acceptance of it still open (one current acceptance per
    subject; the old one stays, withdrawn, as the record of what was).

    Raises on a failed write — the caller refuses the act rather than turn a
    gate off with nothing on record. `db`: the caller's session, so a hire and
    its acceptance are one commit (`make_hire` writes nothing on a refusal);
    without one, its own."""
    import json as _json
    import uuid as _uuid

    def _write(session):
        _withdraw_auto_approve(session, subject, subject_id)
        row = AutoApproveAcceptance(
            id=str(_uuid.uuid4()), subject=subject, subject_id=str(subject_id),
            accepted_by=accepted_by, accepted_at=utcnow_naive(),
            warning_id=warning_id, warning=warning,
            effects=_json.dumps(sorted({str(e) for e in effects or ()})))
        session.add(row)
        session.flush()
        return _auto_approve_acceptance_dict(row)

    if db is not None:
        return _write(db)
    with get_db_session() as session:
        return _write(session)

def withdraw_auto_approve_acceptance(subject: str, subject_id: str, *, db=None) -> int:
    """`B1703`. Turning a gate back on: stamp the open acceptance withdrawn.
    Answers how many were open. Raises on a failed write, like the record."""
    if db is not None:
        return _withdraw_auto_approve(db, subject, subject_id)
    with get_db_session() as session:
        return _withdraw_auto_approve(session, subject, subject_id)

def current_auto_approve_acceptance(subject: str, subject_id: str, *, db=None):
    """`B1703`. The open acceptance for one chat or hire, or None.

    Never raises: a table that cannot be read — a locked database, an install
    whose `create_all` has not run — is None, and None is *no acceptance on
    record*, which keeps the gate. The one direction a failure here can go is
    "ask the person", as for `get_session_approval_mode`."""
    if not subject_id:
        return None

    def _read(session):
        row = session.query(AutoApproveAcceptance).filter(
            AutoApproveAcceptance.subject == subject,
            AutoApproveAcceptance.subject_id == str(subject_id),
            AutoApproveAcceptance.withdrawn_at.is_(None),
        ).order_by(AutoApproveAcceptance.accepted_at.desc()).first()
        return _auto_approve_acceptance_dict(row) if row is not None else None

    try:
        if db is not None:
            return _read(db)
        with get_db_session() as session:
            return _read(session)
    except Exception:
        logger.warning("Failed to read the Auto-approve acceptance for %s %s", subject, subject_id)
        return None

def open_auto_approve_acceptances(*, db=None) -> list:
    """`B1705`. Every acceptance still open, across chats and hires, newest
    first — what an admin reads to see who accepted Auto where.

    Each is `_auto_approve_acceptance_dict` plus `name` (the chat's title or
    the hire's name, `None` when the chat or hire is gone — the record
    outlives it on purpose) and `owner` (whose chat or hire it is). Raises on
    a failed read: the admin's list says it could not load rather than
    showing nobody, which would read as *no one has Auto on*."""
    def _read(session):
        rows = session.query(AutoApproveAcceptance).filter(
            AutoApproveAcceptance.withdrawn_at.is_(None),
        ).order_by(AutoApproveAcceptance.accepted_at.desc()).all()
        chat_ids = [r.subject_id for r in rows if r.subject == "chat"]
        hire_ids = [r.subject_id for r in rows if r.subject == "hire"]
        chats = {c.id: c for c in session.query(Session).filter(Session.id.in_(chat_ids))} if chat_ids else {}
        hires = {h.id: h for h in session.query(AgentHire).filter(AgentHire.id.in_(hire_ids))} if hire_ids else {}
        out = []
        for row in rows:
            item = _auto_approve_acceptance_dict(row)
            if row.subject == "workstation":
                # `B1725`. A person's own workstation, keyed by its person.
                item["name"] = None
                item["owner"] = row.accepted_by
                out.append(item)
                continue
            thing = (chats if row.subject == "chat" else hires).get(row.subject_id)
            item["name"] = getattr(thing, "name", None) if thing is not None else None
            item["owner"] = getattr(thing, "owner", None) if thing is not None else None
            out.append(item)
        return out

    if db is not None:
        return _read(db)
    with get_db_session() as session:
        return _read(session)

def get_session_by_id(session_id: str):
    """Get a session by ID"""
    with get_db_session() as db:
        return db.query(Session).filter(Session.id == session_id).first()

def get_upcoming_events(owner, horizon_days: int = 60, limit: int = 40):
    """Upcoming, non-cancelled events as {uid, title, start} dicts, soonest first.

    owner=None means NO owner scoping (single-user / legacy). Multi-user callers
    MUST pass the owning username — otherwise they read every tenant's events.
    The autonomous email->calendar pass relies on this to avoid disclosing (and
    acting on) other users' calendars."""
    from datetime import timedelta
    now = utcnow_naive()
    with get_db_session() as db:
        q = db.query(CalendarEvent).join(CalendarCal).filter(
            CalendarEvent.dtstart >= now,
            CalendarEvent.dtstart <= now + timedelta(days=horizon_days),
            CalendarEvent.status != "cancelled",
        )
        if owner is not None:
            q = q.filter(CalendarCal.owner == owner)
        return [
            {
                "uid": e.uid,
                "title": e.summary or "",
                "start": e.dtstart.isoformat() if e.dtstart else "",
            }
            for e in q.order_by(CalendarEvent.dtstart).limit(limit).all()
        ]

# (`B1470`: `archive_session(session_id)` was here; the route archives inline.)

# Initialize the database by creating all tables. `P23-07`: with the patient
# wait — `uvicorn app:app` imports this inside its running loop, and a
# migration refused for a lock is skipped until the next boot.


# `B2411`. A labeled chat's messages are sealed and opened in ChatMessage's
# mapper events, so every reader that loads a message gets plain text and a
# raw read of the database finds none.
from src.label_crypto import install_sealing as _install_sealing  # noqa: E402
_install_sealing(ChatMessage)
# `B2429`. An Apollo goal made under labels: its words are sealed with its
# labeled chat's key, as that chat's messages are.
from src.apollo import label_scope as _apollo_label_scope  # noqa: E402
_install_sealing(ApolloTask, ("brief", "next_step", "question", "outcome"),
                 sid_of=_apollo_label_scope.task_chat_of_task,
                 ident_of=lambda t: f"apollo_task:{t.id}")
_install_sealing(ApolloProgress, ("plan", "said", "asked"),
                 sid_of=_apollo_label_scope.task_chat_of_child,
                 ident_of=lambda t: f"apollo_progress:{t.task_id}")
_install_sealing(ApolloMessage, ("body",),
                 sid_of=_apollo_label_scope.task_chat_of_child,
                 ident_of=lambda t: f"apollo_message:{t.id}")


with patient_database_waits():
    init_db()
