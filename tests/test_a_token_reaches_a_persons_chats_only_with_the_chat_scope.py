# SPDX-License-Identifier: AGPL-3.0-or-later
"""An API token reaches its owner's chats only when it was given the `chat` scope.

A token is minted for one job (`routes/api_token_routes.ALLOWED_SCOPES`): a
Prometheus scrape config holds `metrics:read`, which its own comment says grants
"no message content". The chat, session and history routers ask for the `chat`
scope. The surfaces added around a chat since (its participants, its read-only
copies, its labels), the composer's attachment budget and the character writer
answer a token with its owner too, so each asks for the scope as well. A browser
session and a `chat` token are answered as before.
"""
from __future__ import annotations

import textwrap

import pytest

from tests.helpers.gated_app import gated_app_probe

PROBE = textwrap.dedent('''
    from core.database import ChatMessage, Session as Chat, SessionLocal

    db = SessionLocal()
    db.add(Chat(id="chat-1", name="Private plan", owner=ADMIN, model="m",
                endpoint_url="http://127.0.0.1:9/v1"))
    db.add(ChatMessage(id="m-1", session_id="chat-1", role="user", content="the private words"))
    db.commit(); db.close()

    ada = client(ADMIN)
    snap = ada.post("/api/session/chat-1/snapshots").json()["id"]

    def bearer(scope):
        raw = ada.post("/api/tokens", data={"name": scope, "scopes": scope}).json()["token"]
        c = client(None)
        c.headers["Authorization"] = "Bearer " + raw
        return c

    ASKS = (
        ("GET", "/api/session/chat-1/participants", None),
        ("POST", "/api/session/chat-1/participants", {"name": MEMBER, "role": "viewer"}),
        ("GET", "/api/shared-chats", None),
        ("GET", "/api/shared-chats/chat-1", None),
        ("GET", "/api/shared-chats/chat-1/watch?after=0", None),
        ("GET", "/api/chat-snapshots", None),
        ("GET", "/api/chat-snapshots/" + snap, None),
        ("GET", "/api/chat-snapshots/" + snap + "/shares", None),
        ("POST", "/api/chat-snapshots/" + snap + "/shares", {"name": MEMBER, "role": "viewer"}),
        ("GET", "/api/session/chat-1/labels", None),
        ("GET", "/api/session/chat-1/labels/quarantine", None),
        ("DELETE", "/api/session/chat-1/labels/quarantine", None),
        ("GET", "/api/upload/context-budget?session=chat-1", None),
        ("POST", "/api/presets/expand", {}),
        ("POST", "/api/session/chat-1/snapshots", None),
        ("DELETE", "/api/chat-snapshots/" + snap, None),
    )

    def ask(c):
        out = {}
        for method, path, body in ASKS:
            r = c.request(method, path, **({} if body is None else {"json": body}))
            out[method + " " + path.replace(snap, "SNAP")] = [r.status_code, "private words" in r.text]
        return out

    RESULT["metrics"] = ask(bearer("metrics:read"))
    # Nothing the narrow token asked for happened.
    RESULT["bob_after"] = client(MEMBER).get("/api/shared-chats/chat-1").status_code
    RESULT["chat"] = ask(bearer("chat"))
    snap = ada.post("/api/session/chat-1/snapshots").json()["id"]
    ASKS = tuple((m, p.split("/api/chat-snapshots/")[0] + ("/api/chat-snapshots/" + snap + (
        "/shares" if p.endswith("/shares") else "") if "/api/chat-snapshots/" in p else ""), b)
        for m, p, b in ASKS)
    RESULT["browser"] = ask(ada)
''')


@pytest.fixture(scope="module")
def answers(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("token_chat"), PROBE)


def test_a_token_for_another_job_is_refused_at_every_chat_surface(answers):
    assert {k: v for k, v in answers["metrics"].items() if v != [403, False]} == {}
    assert answers["bob_after"] == 404


@pytest.mark.parametrize("who", ("chat", "browser"))
def test_a_chat_token_and_the_person_are_answered_as_before(answers, who):
    assert {k: v[0] for k, v in answers[who].items() if v[0] != 200} == {}
    assert answers[who]["GET /api/shared-chats/chat-1"] == [200, True]
