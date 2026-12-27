# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the assistant made and a person has to look at is not passed by the assistant.

A mail the assistant writes waits for the person while *Hold agent email for
approval* is on, and an agent it drafts waits for an admin. The assistant
reaches this server's own routes as the person it works for, so both the
routes that answer and the bridge that reaches them ask who is there.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from src.apollo import gaps as G
from src.tools.system import do_app_api
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, as_person
from tests.test_agent_draft_endpoints import _stage, _status, db  # noqa: F401  (fixture)
from tests.test_apollos_gaps_draft_prove_and_publish_agents import (  # noqa: F401  (fixtures)
    _proposed, agent_text, client_as, data, models)

BRIDGE = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}


def _mail(who):
    from routes.email_helpers import require_owner
    from routes.email_routes import setup_email_routes
    app = as_person(FastAPI(), who)
    app.dependency_overrides[require_owner] = lambda: who
    app.include_router(setup_email_routes())
    return TestClient(app)


def test_a_held_mail_is_sent_by_the_person_and_not_by_the_assistant(db):
    _stage(db, "d1", ADMIN)
    client = _mail(ADMIN)
    got = client.post("/api/email/pending/d1/approve", headers=BRIDGE)
    assert got.status_code == 403 and "person" in got.json()["detail"]
    assert _status(db, "d1")[0] == "agent_draft"
    assert client.post("/api/email/pending/d1/approve").json() == {"success": True}
    assert _status(db, "d1")[0] == "pending"


def test_a_drafted_agent_is_published_by_an_admin_and_not_by_the_assistant(
        client_as, apollo_db, models, monkeypatch):
    monkeypatch.setattr(G, "start_build", lambda pid, **kw: None)
    session = apollo_db()
    pid = _proposed(session, owner=ADMIN).id
    asyncio.run(G.build(pid))
    session.close()
    admin = client_as(ADMIN)
    for path, body in ((f"review/{pid}/approve", {}), (f"review/{pid}/edit", {"text": agent_text()}),
                       ("platform/leave-answerer/rollback", {"version": "1.0.0"})):
        got = admin.post(f"/api/apollo/agents/{path}", json=body, headers=BRIDGE)
        assert got.status_code == 403 and "person" in got.json()["detail"], path
    assert admin.get("/api/apollo/agents/review").json()["waiting"][0]["state"] == "waiting"
    assert admin.post(f"/api/apollo/agents/review/{pid}/approve").json()["state"] == "published"


@pytest.mark.parametrize("path, points_at", [
    ("/api/email/send", "send_email"), ("/api/email/schedule", "send_email"),
    ("/api/email/x/../send", "send_email"), ("/api/email/pending/d1/approve", "Email window"),
    ("/api/apollo/agents/review/p1/approve", "admin"),
])
def test_the_bridge_says_whose_it_is_and_asks_for_nothing(monkeypatch, path, points_at):
    asked = []

    class Client:
        def __init__(self, *_a, **_k):
            asked.append(path)
            raise RuntimeError("a request was made")

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    said = asyncio.run(do_app_api(json.dumps({"method": "POST", "path": path, "body": {}}), owner=ADMIN))
    assert said["exit_code"] == 1 and points_at in said["error"]
    assert asked == []


def test_the_held_mail_can_still_be_looked_at(db):
    _stage(db, "d1", ADMIN)
    got = _mail(ADMIN).get("/api/email/pending", headers=BRIDGE)
    assert [m["id"] for m in got.json()["pending"]] == ["d1"]
