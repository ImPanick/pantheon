# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2456`. With more than one copy, a request about tasks reaches the copy running them.

What a running task is doing lives in the memory of the copy holding the duties
lease. A person's *Run now*, *Stop*, or answer to a workflow's question can
reach any copy, so a copy that does not hold the lease passes such a request,
as it came, to the one that does (`src/leader_forward.py`), and an event that
brings a task to its threshold on such a copy is left to the one running tasks.

The copy running tasks here is a small app served by uvicorn on a free port,
which says back what it was sent; the copy passing it on is the middleware
around an app that answers "here".
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time
from datetime import timedelta

import httpx
import pytest
import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.routing import Route

import core.database as cdb
from core.middleware import INTERNAL_TOOL_HEADER
from src import leader, leader_forward
from src.leader_forward import FORWARDED_BY, ForwardToTheLeader, needs_the_leader


async def _echo(request: Request):
    return JSONResponse({
        "method": request.method, "path": request.url.path, "query": request.url.query,
        "body": (await request.body()).decode(), "cookie": request.headers.get("cookie"),
        "host": request.headers.get("host"),
        "forwarded_by": request.headers.get(FORWARDED_BY),
        "forwarded_for": request.headers.get("x-forwarded-for"),
    }, status_code=201, headers={"x-from": "the-copy-running-tasks"})


async def _stream(request: Request):
    async def parts():
        for i in range(3):
            yield f"data: {i}\n\n".encode()
            await asyncio.sleep(0.01)
    return StreamingResponse(parts(), media_type="text/event-stream")


@pytest.fixture(scope="module")
def running_copy():
    app = Starlette(routes=[
        Route("/api/tasks/{rest:path}", _echo, methods=["GET", "POST", "PUT", "DELETE"]),
        Route("/api/workflows/{wid}/runs/{rid}/events", _stream),
    ])
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def _here_app():
    async def here(request: Request):
        return PlainTextResponse("here")
    return Starlette(routes=[Route("/{rest:path}", here, methods=["GET", "POST"])])


@pytest.fixture
def follower(monkeypatch, running_copy):
    monkeypatch.setattr(leader, "alone", lambda: False)
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    monkeypatch.setattr(leader, "leader_address", lambda: running_copy)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=ForwardToTheLeader(_here_app()),
                                                           client=("203.0.113.9", 5000)),
                             base_url="http://pantheon.example")


def test_the_paths_only_the_copy_running_tasks_can_answer():
    for path in ("/api/tasks", "/api/tasks/abc/run", "/api/tasks/abc/runs/r1/answer",
                 "/api/workflows/w/runs/r/answer", "/api/apollo/tasks/t/stop",
                 "/api/assistant/run/t", "/api/agents/a1/try"):
        assert needs_the_leader(path), path
    for path in ("/api/chat", "/api/tasksmith", "/api/agents/a1", "/api/apollo/chat",
                 "/api/auth/login", "/"):
        assert not needs_the_leader(path), path


def test_a_task_request_is_passed_on_as_it_came(follower):
    async def go():
        async with follower as http:
            return await http.post("/api/tasks/abc/run?dry=true", content=b'{"x": 1}',
                                   headers={"cookie": "pantheon_token=t1",
                                            "content-type": "application/json"})
    r = asyncio.run(go())
    assert r.status_code == 201
    assert r.headers["x-from"] == "the-copy-running-tasks"
    got = r.json()
    assert got["method"] == "POST" and got["path"] == "/api/tasks/abc/run"
    assert got["query"] == "dry=true" and got["body"] == '{"x": 1}'
    assert got["cookie"] == "pantheon_token=t1"
    assert got["host"] == "pantheon.example"
    assert got["forwarded_by"] == leader.REPLICA_ID
    assert got["forwarded_for"] == "203.0.113.9"


def test_a_streamed_answer_streams_through(follower):
    async def go():
        async with follower as http:
            async with http.stream("GET", "/api/workflows/w/runs/r/events") as r:
                return r.status_code, [c async for c in r.aiter_text()]
    status, chunks = asyncio.run(go())
    assert status == 200
    assert "".join(chunks) == "data: 0\n\ndata: 1\n\ndata: 2\n\n"


def test_other_requests_are_answered_here(follower):
    async def go():
        async with follower as http:
            return await http.get("/api/chat/sessions")
    assert asyncio.run(go()).text == "here"


def test_the_agents_own_loopback_call_is_answered_where_the_agent_runs(follower):
    async def go():
        async with follower as http:
            return await http.post("/api/tasks/abc/run", headers={INTERNAL_TOOL_HEADER: "x"})
    assert asyncio.run(go()).text == "here"


def test_a_request_already_passed_on_once_is_not_passed_again(follower):
    async def go():
        async with follower as http:
            return await http.post("/api/tasks/abc/run", headers={FORWARDED_BY: "copy-a"})
    r = asyncio.run(go())
    assert r.status_code == 503 and r.headers["retry-after"] == "2"
    assert "Try again" in r.json()["detail"]


def test_with_nobody_running_tasks_the_answer_says_try_again(follower, monkeypatch):
    monkeypatch.setattr(leader, "leader_address", lambda: None)

    async def go():
        async with follower as http:
            return await http.get("/api/tasks")
    r = asyncio.run(go())
    assert r.status_code == 503 and "No copy" in r.json()["detail"]


def test_a_copy_running_tasks_that_does_not_answer_is_said(follower, monkeypatch):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{s.getsockname()[1]}"
    monkeypatch.setattr(leader, "leader_address", lambda: dead)

    async def go():
        async with follower as http:
            return await http.get("/api/tasks")
    r = asyncio.run(go())
    assert r.status_code == 503 and "did not answer" in r.json()["detail"]


def test_the_copy_running_tasks_and_one_copy_on_sqlite_answer_here(monkeypatch, running_copy):
    app = ForwardToTheLeader(_here_app())

    async def ask():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://x") as http:
            return (await http.get("/api/tasks")).text

    monkeypatch.setattr(leader, "alone", lambda: False)
    monkeypatch.setattr(leader, "is_leader", lambda: True)
    monkeypatch.setattr(leader, "leader_address", lambda: running_copy)
    assert asyncio.run(ask()) == "here"
    monkeypatch.setattr(leader, "alone", lambda: True)
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    assert asyncio.run(ask()) == "here"


def test_the_lease_says_where_its_holder_is_reached(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'lease.db'}")
    cdb.Base.metadata.create_all(engine, tables=[cdb.LeaderLease.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(leader, "alone", lambda: False)
    monkeypatch.setattr(leader, "REPLICA_ADDRESS", "http://10.0.3.7:7000")
    assert leader.leader_address() is None
    assert leader._try_hold("copy-a")
    assert leader.leader_address() == "http://10.0.3.7:7000"
    with cdb.SessionLocal() as db:
        row = db.get(cdb.LeaderLease, leader.LEASE)
        row.expires_at = cdb.utcnow_naive() - timedelta(seconds=1)
        db.commit()
    assert leader.leader_address() is None      # run out: nobody to send it to
    engine.dispose()


def test_the_address_a_copy_gives_is_the_operators_when_set(monkeypatch):
    monkeypatch.setenv("PANTHEON_REPLICA_ADDRESS", "10.1.2.3:7000/")
    assert leader._own_address() == "http://10.1.2.3:7000"
    monkeypatch.setenv("PANTHEON_REPLICA_ADDRESS", "https://p-1.pantheon:7000")
    assert leader._own_address() == "https://p-1.pantheon:7000"
    monkeypatch.delenv("PANTHEON_REPLICA_ADDRESS")
    monkeypatch.setenv("PANTHEON_REPLICA_PORT", "7860")
    assert leader._own_address().endswith(":7860")


def test_an_event_on_a_copy_not_running_tasks_is_left_to_the_one_that_is(monkeypatch):
    from src import event_bus

    started = []

    class _Scheduler:
        async def run_task_now(self, task_id, trigger=None):
            started.append(task_id)
            return True

    async def _said(*args, **kwargs):
        return None

    monkeypatch.setattr(event_bus, "_task_scheduler", _Scheduler())
    monkeypatch.setattr(event_bus, "_count_event", lambda *a, **k: [("t1", "Digest", 1)])
    monkeypatch.setattr(event_bus, "_resolve_event_owner", lambda owner: owner)
    monkeypatch.setattr(event_bus, "_say_what_the_event_did", _said)
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    asyncio.run(event_bus._handle_event("document_updated", "alice", {}))
    assert started == []
    monkeypatch.setattr(leader, "is_leader", lambda: True)
    asyncio.run(event_bus._handle_event("document_updated", "alice", {}))
    assert started == ["t1"]
