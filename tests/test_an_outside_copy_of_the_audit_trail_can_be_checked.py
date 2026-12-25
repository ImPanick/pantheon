# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2747`: `scripts/verify_audit_copy.py` finds what a chain alone cannot.

Someone who can write the whole database can recompute every hash in it. The
copy that already left says otherwise. Run as an admin runs it: the script, on
a file, against an install's database.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from src import audit_chain, audit_forward, events

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    cdb.Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", make)
    monkeypatch.setattr(events, "_maybe_prune", lambda: None)
    for n in range(8):
        events.record_auth_event("login", actor=f"p{n}", outcome="error" if n == 4 else "ok")
        events.record_admin_audit("settings_change", actor="ann", detail={"changes": [{"setting": f"s{n}"}]})
    rows, _ = audit_forward.next_batch({"cursor": {}})
    copy = tmp_path / "copy.jsonl"
    # As a log server keeps them: a prefix, a batch that came twice, a test.
    lines = [f"<110>1 host Pantheon - auth - {json.dumps(r)}" for r in rows]
    copy.write_text("\n".join(lines + lines[:3] + [json.dumps(audit_forward.test_record())]) + "\n")
    yield make, copy, tmp_path
    engine.dispose()


def _run(world, *args):
    _, copy, folder = world
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_audit_copy.py"), str(copy), *args],
                       env={**os.environ, "DATABASE_URL": f"sqlite:///{folder / 'app.db'}",
                            "PANTHEON_DATA_DIR": str(folder), "PYTHON_DOTENV_DISABLED": "1"},
                       capture_output=True, text=True, timeout=300)
    assert "Traceback" not in r.stderr, r.stderr[-2000:]
    return r.returncode, r.stdout


def test_an_untouched_copy_and_install_hold(world):
    code, said = _run(world, "--against-this-install")
    assert code == 0 and "16 rows (8 admin_audit, 8 auth): everything holds." in said


def test_a_row_edited_or_missing_in_the_copy_is_named(world):
    copy = world[1]
    lines = copy.read_text().splitlines()
    copy.write_text("\n".join([line.replace('"p4"', '"p5"') if '"p4"' in line else line
                               for line in lines if '"s2"' not in line]) + "\n")
    code, said = _run(world)
    assert code == 1
    assert "auth row 9" in said and "changed after Pantheon sent it" in said
    assert "Rows are missing between admin_audit row 4 and admin_audit row 8" in said


def test_a_database_rewritten_with_good_hashes_is_caught_by_the_copy(world):
    make, copy, _ = world
    # The failed sign-in becomes a success and every hash after it is made
    # again, as someone holding the database could do.
    with make() as s:
        prev = None
        for ev in s.query(cdb.Event).filter(cdb.Event.kind == "auth").order_by(cdb.Event.id):
            ev.outcome = "ok"
            d = json.loads(ev.detail)
            d["prev_hash"] = prev or d["prev_hash"]
            d["row_hash"] = prev = audit_chain.row_hash(
                ev.ts.isoformat(), ev.owner, None, audit_chain.payload_of("auth", ev.name, "ok", d))
            ev.detail = json.dumps(d)
        s.commit()
    assert audit_chain.verify("auth")["ok"]              # the chain alone is fooled
    code, said = _run(world, "--against-this-install")
    assert code == 1 and "auth row 9" in said and "not here as it was sent" in said


def test_rows_retention_took_are_not_reported(world):
    make, _, _ = world
    with make() as s:
        s.query(cdb.Event).filter(cdb.Event.id <= 5).delete()
        s.commit()
    assert _run(world, "--against-this-install")[0] == 0
    with make() as s:
        s.query(cdb.Event).filter(cdb.Event.id == 9).delete()
        s.commit()
    code, said = _run(world, "--against-this-install")
    assert code == 1 and "auth row 9" in said and "not here" in said


def test_a_person_erased_since_is_no_disagreement(world):
    audit_chain.erase_person(("auth",), ["p3"])
    assert _run(world, "--against-this-install")[0] == 0
