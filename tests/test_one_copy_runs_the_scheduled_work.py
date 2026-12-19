# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2459`. With more than one copy of Pantheon on one database, one copy runs
the scheduled work: the task runner, the email pollers, the nightly sweeps.

The lease (`src/leader.py`) over a database file of its own, as two copies
would see it: the first to ask holds it, the second does not until it runs
out or is given up, and the holder renews it. Then the app: on SQLite every
duty starts at startup as it always has, and the email pollers start only on
the copy that leads. Postgres runs the same lease in
`test_pantheon_runs_on_postgres.py`.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from src import leader

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def lease_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'lease.db'}")
    cdb.Base.metadata.create_all(engine, tables=[cdb.LeaderLease.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine))
    yield engine
    engine.dispose()


def _row():
    with cdb.SessionLocal() as db:
        return db.get(cdb.LeaderLease, leader.LEASE)


def test_the_first_copy_to_ask_holds_it_and_the_second_does_not(lease_db):
    assert leader._try_hold("copy-a") is True
    assert leader._try_hold("copy-b") is False
    assert _row().holder == "copy-a"


def test_the_holder_renews_it_ahead(lease_db):
    leader._try_hold("copy-a")
    first = _row().expires_at
    assert leader._try_hold("copy-a") is True
    assert _row().expires_at >= first
    assert _row().holder == "copy-a"


def test_a_lease_that_ran_out_goes_to_the_next_copy_that_asks(lease_db, monkeypatch):
    leader._try_hold("copy-a")
    with cdb.SessionLocal() as db:
        row = db.get(cdb.LeaderLease, leader.LEASE)
        row.expires_at = cdb.utcnow_naive() - timedelta(seconds=1)
        db.commit()
    assert leader._try_hold("copy-b") is True
    leader._mark_taken("copy-b")
    assert _row().holder == "copy-b"
    # and the copy that lost it learns so at its next renewal
    assert leader._try_hold("copy-a") is False


def test_a_lease_given_up_is_free_at_once_and_only_its_holder_can_give_it_up(lease_db):
    leader._try_hold("copy-a")
    leader._give_up("copy-b")
    assert _row().holder == "copy-a"
    leader._give_up("copy-a")
    assert _row() is None
    assert leader._try_hold("copy-b") is True


def test_on_sqlite_there_is_one_copy_and_a_duty_runs_at_once():
    assert cdb.engine.dialect.name == "sqlite"
    assert leader.alone() and leader.is_leader()
    ran = []

    async def duty():
        ran.append(True)

    asyncio.run(leader.run_as_leader(duty))
    assert ran == [True]
    assert leader._renewer is None, "SQLite asks no lease"


def test_on_a_shared_database_a_duty_waits_for_the_lease(lease_db, monkeypatch):
    monkeypatch.setattr(leader, "alone", lambda: False)
    monkeypatch.setattr(leader, "RENEW_EVERY", 0.05)
    monkeypatch.setattr(leader, "_state", {"leader": False})
    monkeypatch.setattr(leader, "_renewer", None)
    monkeypatch.setattr(leader, "_became_leader", None)
    leader._try_hold("another-copy")
    ran = []

    async def duty():
        ran.append(True)

    async def scenario():
        waiting = asyncio.create_task(leader.run_as_leader(duty))
        await asyncio.sleep(0.3)
        assert ran == [], "a follower ran the work the leader holds"
        leader._give_up("another-copy")
        await asyncio.wait_for(waiting, 5)
        assert leader.is_leader()
        await leader.stop()

    asyncio.run(scenario())
    assert ran == [True]
    assert _row() is None, "a copy that stops gives the lease up"


def test_the_email_pollers_start_only_where_this_copy_leads(monkeypatch):
    from routes import email_pollers

    monkeypatch.setattr(email_pollers, "_inprocess_pollers_enabled", lambda: True)
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    monkeypatch.setattr(email_pollers, "_poller_task", None)
    email_pollers._start_poller()
    assert email_pollers._poller_task is None


def test_the_app_runs_each_single_copy_duty_through_the_lease():
    src = (ROOT / "app.py").read_text(encoding="utf-8")
    for duty in ("_provision_all", "_hold_workstation_backend", "_refill_knowledge",
                 "_scheduled_work", "_null_owner_sweep_loop", "_skill_audit_nightly_loop",
                 "_label_key_health_loop", "_label_compartment_sweep",
                 "_label_retention_nightly_loop", "cookbook_serve_lifecycle_loop",
                 "_telemetry_alert_watch_loop"):
        assert f"asyncio.create_task({duty}(" not in src, f"{duty} starts on every copy"
        assert duty in src
    assert "await _leader.stop()" in src, "a copy that stops keeps the lease until it runs out"
