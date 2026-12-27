# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2685` — what was done to a host, read back per host (host-access phase H9).

The plan the owner approved on 2026-12-22 (*"Knock them out"*): *"Per-host
command history view."*

**Measured before this file:** every change step was a row in the hash-chained
access audit, and nothing showed one host's rows; the owner read them from the
admin's whole audit or not at all.

Driven: the real audit writer and reader on SQLite (`src/events.py`), the real
`hosts.history`, and the real route.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import hosts as H

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOvKbmUbVk/0lrZ8mMlnRVbM6DmQ8gVR5o6tXWb0Q6Ex"


@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    import src.settings as st
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__, cdb.Event.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    monkeypatch.setattr(st, "get_setting", lambda key, default=None: default)
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: user in ("ada", "bob"))
    monkeypatch.setattr(H, "_account", lambda user: None)
    r430 = H.save_host({"name": "r430", "backend": "ssh", "address": "10.0.0.5", "host_key": KEY, "owner": "ada"})
    nas = H.save_host({"name": "nas", "backend": "ssh", "address": "10.0.0.6", "host_key": KEY, "owner": "ada"})
    from src.agent_tools import hosts_tools as HT
    HT._audit(r430, "ada", "lead-1", 1, "sudo -n /usr/bin/systemctl restart nginx", {"exit_code": 0},
              "restart_service")
    HT._audit(r430, "ada", "lead-1", 1, "journalctl --vacuum-time=7d", {"exit_code": 1, "allowed": False,
                                                                       "error": "held"},
              None, {"window_id": "w1", "created_by": "ada"})
    HT._audit(nas, "ada", "lead-2", 1, "echo other host", {"exit_code": 0})
    H._audit("host_registered", "ada", r430, detail={"backend": "ssh"})
    return {"r430": r430, "nas": nas}


def test_a_hosts_history_is_its_own_rows_newest_first(world):
    rows = H.history(world["r430"])
    assert [r["action"] for r in rows] == ["host_registered", "host_change", "host_change"]
    held, ran = rows[1], rows[2]
    assert held["command"] == "journalctl --vacuum-time=7d" and held["refused"]
    assert held["approved_by"] == "autopilot (window w1, turned on by ada)"
    assert ran["command"] == "sudo -n /usr/bin/systemctl restart nginx" and ran["exit_code"] == 0
    assert ran["playbook"] == "restart_service" and ran["approved_by"] == "ada"
    assert [r["command"] for r in H.history(world["nas"])] == ["echo other host"]


def test_the_route_shows_it_to_whoever_reaches_the_host(world, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.host_routes as HR
    import src.auth_helpers as AH
    who = {"name": "ada"}
    monkeypatch.setattr(AH, "get_current_user", lambda request: who["name"])

    def _require_admin(request):
        raise HTTPException(403, "admin")
    monkeypatch.setattr(HR, "require_admin", _require_admin)
    app = FastAPI()
    app.include_router(HR.setup_host_routes())
    c = TestClient(app)
    got = c.get(f"/api/hosts/{world['r430']['id']}/history")
    assert got.status_code == 200 and len(got.json()["history"]) == 3
    who["name"] = "bob"
    assert c.get(f"/api/hosts/{world['r430']['id']}/history").status_code == 404
