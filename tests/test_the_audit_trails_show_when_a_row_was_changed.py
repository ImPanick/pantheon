# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2745`: every audit trail is a chain with one writer.

The sign-in trail had no hashes, so a row edited or taken out of it left no
trace, and the chains that did have them could fork when two copies of
Pantheon wrote at once. Driven against real databases: SQLite here, and
Postgres where `PANTHEON_TEST_POSTGRES_URL` names a server (the CI job
`postgres` sets it).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from src import audit_chain, events

ROOT = Path(__file__).resolve().parent.parent
PG = os.environ.get("PANTHEON_TEST_POSTGRES_URL", "").strip()


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}", connect_args={"timeout": 30})
    cdb.Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", make)
    monkeypatch.setattr(events, "_maybe_prune", lambda: None)
    yield make
    engine.dispose()


def _run(make, sql, **kw):
    with make() as s:
        s.execute(text(sql), kw)
        s.commit()


def _ids(make, kind="auth"):
    with make() as s:
        return [i for (i,) in s.query(cdb.Event.id).filter(cdb.Event.kind == kind).order_by(cdb.Event.id)]


def _sign_ins(*names):
    for n in names:
        assert events.record_auth_event("login", actor=n, detail={"via": "password"})


# ── the sign-in trail ───────────────────────────────────────────────────────

def test_an_untouched_sign_in_trail_checks_out(db):
    _sign_ins("alice", "bob")
    events.record_auth_event("login", actor="eve", outcome="error", detail={"reason": "bad_password"})
    found = audit_chain.verify("auth")
    assert found["ok"] and found["checked"] == 3 and found["unchained"] == 0


@pytest.mark.parametrize("change", [
    "UPDATE events SET owner = 'bob' WHERE id = :i",
    "UPDATE events SET outcome = 'ok' WHERE id = :i",
    "UPDATE events SET name = 'logout' WHERE id = :i",
    "UPDATE events SET ts = '2020-01-01 00:00:00.000000' WHERE id = :i",
    "UPDATE events SET detail = replace(detail, 'bad_password', 'expired') WHERE id = :i",
])
def test_an_edited_sign_in_shows_where(db, change):
    _sign_ins("alice")
    events.record_auth_event("login", actor="eve", outcome="error", detail={"reason": "bad_password"})
    _sign_ins("bob")
    middle = _ids(db)[1]
    _run(db, change, i=middle)
    found = audit_chain.verify("auth")
    assert not found["ok"] and found["broken_at"] == middle
    assert "changed after it was written" in found["why"]


def test_a_sign_in_taken_out_shows_where(db):
    _sign_ins("alice", "eve", "bob")
    first, middle, last = _ids(db)
    _run(db, "DELETE FROM events WHERE id = :i", i=middle)
    found = audit_chain.verify("auth")
    assert not found["ok"] and found["broken_at"] == last


def test_rows_from_before_the_upgrade_are_left_alone_and_counted(db):
    with db() as s:
        for n in range(3):
            s.add(cdb.Event(kind="auth", name="login", owner=f"old{n}", outcome="ok",
                            detail=json.dumps({"via": "password"})))
        s.commit()
    _sign_ins("alice", "bob")
    found = audit_chain.verify("auth")
    assert found["ok"] and found["unchained"] == 3 and found["checked"] == 2
    shown = events.auth_events()
    assert len(shown["events"]) == 5
    assert {e["actor"] for e in shown["events"]} == {"old0", "old1", "old2", "alice", "bob"}


def test_a_row_an_older_copy_wrote_during_an_upgrade_does_not_break_the_chain(db):
    _sign_ins("alice")
    with db() as s:
        s.add(cdb.Event(kind="auth", name="login", owner="mid", outcome="ok"))
        s.commit()
    _sign_ins("bob")
    found = audit_chain.verify("auth")
    assert found["ok"] and found["unhashed_after"] == 1 and found["checked"] == 2


def test_the_reader_shows_what_happened_and_not_the_chain(db):
    _sign_ins("alice")
    [row] = events.auth_events()["events"]
    assert row["detail"] == {"via": "password"}


def test_the_chains_written_before_still_check_out(db):
    """Hashed exactly as the label and access audits wrote them until now."""
    import hashlib
    ts = cdb.utcnow_naive().replace(microsecond=0)
    prev = "0" * 64
    with db() as s:
        for n in range(3):
            payload = {"action": "grant", "actor": "ann", "actor_id": "1", "subject": "bob",
                       "subject_id": "2", "group_id": None, "group": None, "detail": {"n": n},
                       "retain_days": 2190, "prev_hash": prev}
            prev = hashlib.sha256(json.dumps(
                {"ts": ts.isoformat(), "owner": None, "session_id": None, "payload": payload},
                sort_keys=True, default=str).encode()).hexdigest()
            s.add(cdb.Event(kind="access_audit", ts=ts, name="grant", outcome="ok",
                            detail=json.dumps({**payload, "row_hash": prev}, sort_keys=True)))
        s.commit()
    assert events.record_access_audit("revoke", actor="ann", subject="bob")
    assert events.verify_access_audit() == {"ok": True, "checked": 4, "broken_at": None, "why": None}


# ── a person renamed, a person erased ───────────────────────────────────────

def test_a_rename_moves_the_rows_and_keeps_the_chain(db):
    from routes.auth_routes import move_owner_rows
    _sign_ins("alice", "bob")
    events.record_label_audit("open", owner="alice", session_id="c", labels=["health"])
    move_owner_rows("alice", "alicia")
    move_owner_rows("alicia", "ali")
    _sign_ins("ali")
    assert audit_chain.verify("auth")["ok"] and audit_chain.verify("label_audit")["ok"]
    mine = events.auth_events(party="ali")["events"]
    assert len(mine) == 2
    assert mine[-1]["detail"]["name then"] == "alice"
    # The name in the hash is still held to it.
    _run(db, "UPDATE events SET detail = replace(detail, '\"owner_was\": \"alice\"', '\"owner_was\": \"eve\"') "
             "WHERE kind = 'auth'")
    assert not audit_chain.verify("auth")["ok"]


def test_erasing_a_person_takes_them_out_and_leaves_the_chain_whole(db):
    from src.account_data import _erase_rows, name_has_data
    _sign_ins("bob", "alice", "bob", "alice", "bob")
    with db() as s:     # and one from before the trail was a chain
        s.add(cdb.Event(kind="auth", name="login", owner="alice", outcome="ok"))
        s.add(cdb.Event(kind="llm_round", owner="alice"))
        s.commit()
    erased = _erase_rows(["alice"])
    assert erased["events"] == 4
    with db() as s:
        rows = s.query(cdb.Event).all()
        assert not any("alice" in f"{r.owner} {r.detail} {r.session_id}" for r in rows)
        assert not any(r.kind == "llm_round" for r in rows)
    found = audit_chain.verify("auth")
    assert found["ok"] and found["erased"] == 2
    shown = [e for e in events.auth_events()["events"] if "erased" in e["detail"]]
    assert len(shown) == 2 and all(e["actor"] == "" and e["action"] == "login" for e in shown)
    assert "events" not in name_has_data("alice")


def test_erasing_many_rows_names_every_one(db):
    from src.audit_chain import erase_person
    _sign_ins(*(["alice"] * 95))
    assert erase_person(("auth",), ["alice"]) == 95
    found = audit_chain.verify("auth")
    assert found["ok"] and found["erased"] == 95


def test_a_row_blanked_by_hand_is_not_taken_for_an_erasure(db):
    _sign_ins("alice", "eve", "bob")
    middle = _ids(db)[1]
    with db() as s:
        row = s.get(cdb.Event, middle)
        d = json.loads(row.detail)
        row.owner = None
        row.detail = json.dumps({"erased": "the account was erased", "prev_hash": d["prev_hash"],
                                 "row_hash": d["row_hash"]})
        s.commit()
    found = audit_chain.verify("auth")
    assert not found["ok"] and found["broken_at"] == middle


# ── retention ───────────────────────────────────────────────────────────────

def _age(make, days, ids):
    for i in ids:
        with make() as s:
            s.get(cdb.Event, i).ts = cdb.utcnow_naive() - timedelta(days=days)
            s.commit()


def test_retention_cuts_only_the_oldest_end(db):
    """A clock that was wrong for a while leaves an old-looking row in the
    middle; taking that one out would read as tampering."""
    _sign_ins("a", "b", "c", "d")
    ids = _ids(db)
    _age(db, 400, [ids[0], ids[2]])
    events.prune_events(0, auth_days=90, budget_seconds=0)
    assert _ids(db) == ids[1:]


def test_a_short_label_beside_a_long_one_does_not_break_the_chain(db, monkeypatch):
    from src import label_policy
    monkeypatch.setattr(label_policy, "rows_for", lambda *a: [])
    with db() as s:
        s.add(cdb.SensitivityLabel(key="short", name="Short", audit_retention_days=10))
        s.commit()
    times = []
    real = cdb.utcnow_naive
    for keep, chat in ((3000, "long"), (30, "short"), (3000, "long2")):
        monkeypatch.setattr(cdb, "utcnow_naive", lambda: real() - timedelta(days=400))
        events.record_label_audit("open", owner="alice", session_id=chat, labels=["x"], retain_days=keep)
        times.append(chat)
    monkeypatch.setattr(cdb, "utcnow_naive", real)
    assert events.verify_label_audit()["ok"]
    assert events.prune_label_audit(budget_seconds=0) == 1
    with db() as s:
        assert "short" not in {r.session_id for r in s.query(cdb.Event)}
    found = audit_chain.verify("label_audit")
    assert found["ok"] and found["erased"] == 1
    assert events.prune_label_audit(budget_seconds=0) == 0


# ── one writer at a time ────────────────────────────────────────────────────

def test_many_threads_write_one_chain(db):
    def write(n):
        for _ in range(10):
            assert events.record_auth_event("login", actor=f"t{n}")
    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    found = audit_chain.verify("auth")
    assert found["ok"] and found["checked"] == 80


_WRITER = textwrap.dedent("""
    import sys, time
    from src import audit_chain, events
    events._maybe_prune = lambda: None
    # A pause between reading the last row and writing the next, where two
    # writers fork a chain nobody holds.
    head = audit_chain._head
    def slow_head(*a):
        found = head(*a)
        time.sleep(0.005)
        return found
    audit_chain._head = slow_head
    who = sys.argv[1]
    for n in range(40):
        assert events.record_auth_event("login", actor=who, detail={"n": n})
        assert events.record_admin_audit("settings_change", actor=who, detail={"n": n})
""")


def _two_copies(url, tmp_path):
    """Two processes, as two copies of Pantheon are, writing the same chains."""
    env = {**os.environ, "DATABASE_URL": url, "PANTHEON_DATA_DIR": str(tmp_path),
           "PYTHONPATH": str(ROOT), "PYTHON_DOTENV_DISABLED": "1"}
    made = subprocess.run([sys.executable, "-c", "import core.database"], env=env, cwd=ROOT,
                          capture_output=True, text=True, timeout=300)
    assert made.returncode == 0, made.stderr[-2000:]
    copies = [subprocess.Popen([sys.executable, "-c", _WRITER, f"copy{n}"], env=env, cwd=ROOT,
                               stderr=subprocess.PIPE, text=True) for n in range(3)]
    for c in copies:
        _, err = c.communicate(timeout=300)
        assert c.returncode == 0, err[-2000:]
    check = subprocess.run(
        [sys.executable, "-c", "import json; from src import audit_chain; "
                               "print('RESULT=' + json.dumps(audit_chain.verify_all()))"],
        env=env, cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert check.returncode == 0, check.stderr[-2000:]
    return json.loads(check.stdout.split("RESULT=")[1])


def test_two_processes_on_one_file_write_one_chain(tmp_path):
    found = _two_copies(f"sqlite:///{tmp_path / 'shared.db'}", tmp_path)
    for kind in ("auth", "admin_audit"):
        assert found[kind]["ok"] and found[kind]["checked"] == 120, found[kind]


@pytest.mark.skipif(not PG, reason="PANTHEON_TEST_POSTGRES_URL names no Postgres server "
                                   "(the CI job `postgres` sets it)")
def test_copies_on_one_postgres_write_one_chain(tmp_path):
    from sqlalchemy.engine import make_url
    url = make_url(PG)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg2")
    name = f"audit_{uuid.uuid4().hex[:8]}"
    server = create_engine(url, isolation_level="AUTOCOMMIT")
    with server.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    try:
        found = _two_copies(url.set(database=name).render_as_string(hide_password=False), tmp_path)
    finally:
        with server.connect() as c:
            c.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        server.dispose()
    for kind in ("auth", "admin_audit"):
        assert found[kind]["ok"] and found[kind]["checked"] == 120, found[kind]


def test_an_older_database_gets_the_index_and_the_destinations_table(tmp_path):
    """The upgrade: a file made before `B2745`, opened by this version."""
    path = tmp_path / "old.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path}", "PANTHEON_DATA_DIR": str(tmp_path),
           "PYTHONPATH": str(ROOT), "PYTHON_DOTENV_DISABLED": "1"}

    def start():
        r = subprocess.run([sys.executable, "-c", "import core.database"], env=env, cwd=ROOT,
                           capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stderr[-2000:]
    start()
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as c:
        c.execute(text("DROP INDEX ix_events_kind_id"))
        c.execute(text("DROP TABLE audit_destinations"))
        c.execute(text("INSERT INTO events (kind, ts, name, owner, outcome, detail) VALUES "
                       "('auth', '2026-12-01 10:00:00.000000', 'login', 'ann', 'ok', '{\"via\": \"password\"}')"))
    start()
    with engine.connect() as c:
        have = {r[0] for r in c.execute(text("SELECT name FROM sqlite_master"))}
        assert {"ix_events_kind_id", "audit_destinations"} <= have
        assert c.execute(text("SELECT owner FROM events WHERE kind = 'auth'")).scalar() == "ann"
    engine.dispose()
