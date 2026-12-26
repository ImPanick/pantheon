# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon on Postgres, and still on SQLite (`B2458`).

More than one copy of the app needs one database they all reach, and that is
Postgres: `DATABASE_URL` has always taken one, and nothing ran it. These tests
do, in the CI job `postgres`, which starts a Postgres server and hands its
address in `PANTHEON_TEST_POSTGRES_URL`. Each test makes its own database on
that server and drops it after, and runs Pantheon in a child process, because
the engine is made once, when `core.database` is imported.

  * a new database is made whole, and making it twice changes nothing;
  * a database an older Pantheon made gets the columns and indexes added
    since: `create_all` leaves a table that exists as it is, and the SQLite
    migrations read the file by its path, so on Postgres nobody added them;
  * the app starts on it and says it is ready, and a chat written through
    the ORM reads back;
  * one copy holds the duties lease (`B2459`, `src/leader.py`), and the app
    takes it when it starts;
  * a bare `postgresql://` URL, the one every guide shows, reaches the
    driver Pantheon ships (`B2460`): SQLAlchemy 2.1 reads it as psycopg 3,
    which Pantheon does not install. The children here are handed the bare
    URL, so they would fail the way an install did.

The boot test also runs on a SQLite file everywhere, because one copy of
Pantheon on one machine stays the default and must keep starting.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PG = os.environ.get("PANTHEON_TEST_POSTGRES_URL", "").strip()
needs_postgres = pytest.mark.skipif(
    not PG, reason="PANTHEON_TEST_POSTGRES_URL names no Postgres server (the CI job `postgres` sets it)")


def _with_driver(url: str) -> str:
    """This test's own engines name psycopg2, the driver Pantheon ships; the
    app is handed the bare URL, as an operator writes it."""
    from sqlalchemy.engine import make_url
    parsed = make_url(url)
    if parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg2")
    return parsed.render_as_string(hide_password=False)


def test_a_postgres_url_gets_the_driver_pantheon_ships():
    from core.database import with_shipped_driver
    assert with_shipped_driver("postgresql://u:p@h:5432/db") == "postgresql+psycopg2://u:p@h:5432/db"
    assert with_shipped_driver("postgres://u:p@h/db") == "postgresql+psycopg2://u:p@h/db"
    assert with_shipped_driver("postgresql+psycopg://u@h/db") == "postgresql+psycopg://u@h/db"
    assert with_shipped_driver("postgresql+asyncpg://u@h/db") == "postgresql+asyncpg://u@h/db"
    assert with_shipped_driver("sqlite:////data/app.db") == "sqlite:////data/app.db"
    assert with_shipped_driver("not a url") == "not a url"
    # The password survives, unmasked, since the engine needs it.
    assert "s3cret" in with_shipped_driver("postgresql://u:s3cret@h/db")


@pytest.fixture
def postgres_url():
    """A database of its own on the server, dropped after the test."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    name = f"pantheon_t_{uuid.uuid4().hex[:12]}"
    admin = create_engine(_with_driver(PG), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield make_url(PG).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _env(url: str, data_dir: Path) -> dict:
    env = dict(os.environ)
    env.update(DATABASE_URL=url, PANTHEON_DATA_DIR=str(data_dir), PYTHONPATH=str(ROOT))
    return env


def _run(code: str, url: str, data_dir: Path):
    """Run `code` in a child Pantheon on `url`; return what it printed last, as JSON."""
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT, env=_env(url, data_dir),
        capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


_WHAT_IS_MISSING = """
    import json
    import core.database as d
    from sqlalchemy import inspect
    insp = inspect(d.engine)
    tables = set(insp.get_table_names())
    missing = []
    for table in d.Base.metadata.sorted_tables:
        if table.name not in tables:
            missing.append(table.name)
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        missing += [f"{table.name}.{c.name}" for c in table.columns if c.name not in have]
        names = {i["name"] for i in insp.get_indexes(table.name)}
        names |= {u["name"] for u in insp.get_unique_constraints(table.name)}
        missing += [f"index {i.name}" for i in table.indexes if i.name not in names]
    print(json.dumps(missing))
"""


@needs_postgres
def test_copies_that_start_together_set_one_database_up(postgres_url, tmp_path):
    """Three copies on a new, empty database at once: each starts. The one that
    came first makes the tables and the others find them made."""
    from concurrent.futures import ThreadPoolExecutor
    code = """
        import json
        import core.database as d
        d.init_db()
        with d.SessionLocal() as db:
            print(json.dumps(db.query(d.LeaderLease).count()))
    """
    with ThreadPoolExecutor(3) as pool:
        copies = [pool.submit(_run, code, postgres_url, tmp_path / f"copy-{n}") for n in range(3)]
        assert [c.result() for c in copies] == [0, 0, 0]


@needs_postgres
def test_a_new_postgres_database_is_made_whole_and_making_it_again_changes_nothing(postgres_url, tmp_path):
    # Importing `core.database` runs `init_db` once; this runs it a second time.
    _run("import core.database as d; d.init_db(); print('null')", postgres_url, tmp_path)
    assert _run(_WHAT_IS_MISSING, postgres_url, tmp_path) == []
    _run("import core.database as d; d.init_db(); print('null')", postgres_url, tmp_path)
    assert _run(_WHAT_IS_MISSING, postgres_url, tmp_path) == []


# A column from each of several of the SQLite migrations, and an index: what
# an older Pantheon's database lacks.
_TAKEN_AWAY = [
    ("model_endpoints", "hidden_models"),
    ("model_endpoints", "owner"),
    ("sessions", "label_set"),
    ("sessions", "sealed"),
    ("task_runs", "model"),
]


@needs_postgres
def test_a_postgres_database_an_older_pantheon_made_gets_what_was_added_since(postgres_url, tmp_path):
    from sqlalchemy import create_engine, inspect, text

    _run("import core.database as d; print('null')", postgres_url, tmp_path)
    # Made older from outside the app: importing `core.database` starts it,
    # and starting it is what puts the columns back (`init_db` at import).
    engine = create_engine(_with_driver(postgres_url))
    try:
        with engine.begin() as conn:
            for table, column in _TAKEN_AWAY:
                conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN "{column}" CASCADE'))
        insp = inspect(engine)
        for table, column in _TAKEN_AWAY:
            assert column not in {c["name"] for c in insp.get_columns(table)}
    finally:
        engine.dispose()

    assert _run(_WHAT_IS_MISSING, postgres_url, tmp_path) == []


@needs_postgres
def test_starting_on_postgres_sends_it_nothing_only_sqlite_understands(postgres_url, tmp_path):
    """`B2461`: SQLite's own migrations stay on SQLite. Each sent `PRAGMA
    table_info` to Postgres on every start, which failed in a `try` and left
    a syntax error in the database's log for an operator to find."""
    got = _run("""
        import json
        from sqlalchemy import event
        from sqlalchemy.engine import Engine
        sent = []
        @event.listens_for(Engine, "before_cursor_execute")
        def _seen(conn, cursor, statement, parameters, context, executemany):
            if conn.dialect.name != "sqlite":
                sent.append(statement)
        import core.database as d
        d.init_db()
        print(json.dumps(sorted({s.strip()[:60] for s in sent
                                 if s.lstrip().upper().startswith("PRAGMA") or "sqlite_" in s})))
    """, postgres_url, tmp_path)
    assert got == []


@needs_postgres
def test_a_chat_written_on_postgres_reads_back(postgres_url, tmp_path):
    got = _run("""
        import json
        import core.database as d
        d.init_db()
        with d.SessionLocal() as db:
            db.add(d.Session(id="chat-1", owner="ada", name="Plans", model="m", endpoint_url="http://x"))
            db.add(d.ChatMessage(id="m-1", session_id="chat-1", role="user", content="the plan"))
            db.commit()
        with d.SessionLocal() as db:
            row = db.get(d.ChatMessage, "m-1")
            print(json.dumps([row.content, row.session_id, db.get(d.Session, "chat-1").sealed]))
    """, postgres_url, tmp_path)
    assert got == ["the plan", "chat-1", False]


@needs_postgres
def test_one_copy_holds_the_duties_lease_on_postgres(postgres_url, tmp_path):
    got = _run("""
        import json
        import core.database as d
        from src import leader
        d.init_db()
        print(json.dumps([leader.alone(), leader._try_hold("copy-a"),
                          leader._try_hold("copy-b"), leader._try_hold("copy-a")]))
    """, postgres_url, tmp_path)
    assert got == [False, True, False, True]


def _lease_holder(url: str):
    from sqlalchemy import create_engine, text
    engine = create_engine(_with_driver(url))
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT holder FROM leader_leases WHERE name = 'duties'")).scalar()
    finally:
        engine.dispose()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _served_ready(url: str, data_dir: Path, then=None) -> dict:
    port = _free_port()
    log = (data_dir / "serve.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=_env(url, data_dir), stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            assert proc.poll() is None, (data_dir / "serve.log").read_text(encoding="utf-8")[-4000:]
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ready", timeout=5) as r:
                    answer = json.loads(r.read())
                if then is not None:
                    then()
                return answer
            except OSError:
                time.sleep(1)
        pytest.fail("the app did not answer /api/ready in 180s:\n"
                    + (data_dir / "serve.log").read_text(encoding="utf-8")[-4000:])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.mark.parametrize("backend", [
    "sqlite",
    pytest.param("postgres", marks=needs_postgres),
])
def test_the_app_starts_and_is_ready(backend, request, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    seen = {}
    if backend == "sqlite":
        url = f"sqlite:///{data_dir / 'app.db'}"
        then = None
    else:
        url = request.getfixturevalue("postgres_url")

        def then():
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not seen.get("holder"):
                seen["holder"] = _lease_holder(url)
                time.sleep(0.5)
    assert _served_ready(url, data_dir, then)["ready"] is True
    if backend == "postgres":
        assert seen.get("holder"), "the app started on Postgres and nobody took the duties lease"
