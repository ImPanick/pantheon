# SPDX-License-Identifier: AGPL-3.0-or-later
"""In a chat people share, the first to send gets their answer.

One answer runs at a time there (`B2562`), and the second sender is told so.
Between a message arriving and its answer starting the server reads the web,
files and memory, which takes seconds; a second message in that time was let
in, and its answer stopped the first one's. It is told to wait now, as it is
once the answer runs. A turn that ended before it began holds nobody up, and
a person's own chat takes their second message as it always has.
"""
import asyncio
import threading
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import routes.chat_routes as cr
from src import agent_runs

SID = "c-shared"


def _request(message):
    body = urlencode({"message": message, "session": SID, "mode": "chat"}).encode()
    sent = []

    async def receive():
        if sent:
            await asyncio.sleep(3600)
        sent.append(True)
        return {"type": "http.request", "body": body, "more_body": False}
    return Request({"type": "http", "method": "POST", "path": "/api/chat_stream", "query_string": b"",
                    "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                    "client": ("127.0.0.1", 1), "state": {}, "app": SimpleNamespace(state=SimpleNamespace())},
                   receive)


@pytest.fixture
def chat(monkeypatch):
    """The real route up to where it settles the model, which waits there."""
    sess = SimpleNamespace(id=SID, name="Friday", owner="bob", history=[], endpoint_url="http://m",
                           model="m", headers={}, message_count=0)
    manager = SimpleNamespace(get_session=lambda sid: sess, save_sessions=lambda: None, sessions={SID: sess})
    state = SimpleNamespace(shared=True, preparing=[], go_on=threading.Event())

    def settle(*a, **k):
        state.preparing.append(True)
        state.go_on.wait(10)
        raise HTTPException(400, "far enough")
    monkeypatch.setattr(cr, "_verify_sender", lambda request, sid: False)
    monkeypatch.setattr(cr, "effective_user", lambda request: "bob")
    monkeypatch.setattr(cr, "get_current_user", lambda request: "bob")
    monkeypatch.setattr(cr, "require_api_token_scope", lambda *a, **k: None)
    monkeypatch.setattr(cr._nobody, "session_policy", lambda s: cr._nobody.policy_of(False))
    monkeypatch.setattr(cr._participants, "shared_now", lambda sid: state.shared)
    monkeypatch.setattr(cr, "_reconcile_selected_route_from_request", settle)

    async def no_workspace(*a, **k):
        return None, None
    monkeypatch.setattr(cr, "_resolve_posted_workspace", no_workspace)
    router = cr.setup_chat_routes(manager, *(SimpleNamespace() for _ in range(5)))
    state.send = next(r.endpoint for r in router.routes if r.path == "/api/chat_stream")
    return state


async def _until(n, chat):
    for _ in range(2000):
        if len(chat.preparing) == n:
            return
        await asyncio.sleep(0.002)
    raise AssertionError(f"{len(chat.preparing)} turns reached the model, not {n}")


async def _ended(task):
    with pytest.raises(HTTPException) as e:
        await asyncio.wait_for(task, 5)
    return e.value.status_code


async def test_a_second_sender_waits_while_the_first_turn_is_being_prepared(chat):
    first = asyncio.create_task(chat.send(_request("What is the plan?")))
    await _until(1, chat)
    try:
        assert await _ended(asyncio.create_task(chat.send(_request("And on Saturday?")))) == 409
    finally:
        chat.go_on.set()
    assert await _ended(first) == 400
    # The first turn ended before its answer began: the next one goes ahead.
    assert await _ended(asyncio.create_task(chat.send(_request("Once more")))) == 400


async def test_a_persons_own_chat_takes_their_second_message(chat):
    chat.shared = False
    turns = [asyncio.create_task(chat.send(_request(m))) for m in ("one", "two")]
    await _until(2, chat)
    chat.go_on.set()
    assert [await _ended(t) for t in turns] == [400, 400]


async def test_a_turn_that_starts_its_run_hands_the_chat_to_the_run():
    async def words():
        yield "data: hi\n\n"
    assert agent_runs.claim_turn("c-x") is True
    assert await asyncio.create_task(_claim("c-x")) is False
    run = agent_runs.start("c-x", words())
    await run.task
    assert await asyncio.create_task(_claim("c-x")) is True


async def _claim(sid):
    return agent_runs.claim_turn(sid)
