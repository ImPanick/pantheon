# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2402`. `/api/chat` keeps nothing for a Nobody turn, as `/api/chat_stream` does.

**Measured on the tree before this row:** `ChatRequest` had no `incognito`
field and the route never asked. A Nobody turn sent to the non-streaming door
(a script, the API with a token) built its context with memory recalled, wrote
the person's message and the reply into the chat's saved history, and handed
both to the post-reply jobs that learn memories and fire webhooks. And the
server took the client's word for it: a chat named for Nobody was kept
whenever the request left the flag off.

Now the route decides the turn's policy from the chat (`session_policy`) and
the request can only make it stricter. A Nobody turn's context is built as
one, its reply joins the request-local transcript and nothing is saved, its
post-reply jobs are told, and the whole turn runs inside the policy's scope.
The Apollo space pin holds this door too.

Driven (`Law 20`): the real `/api/chat` endpoint from `setup_chat_routes`.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import routes.chat_routes as chat_routes
from src import nobody_mode
from src.request_models import ChatRequest
from test_foreground_model_routing import _NonStreamChatHandler, _RouteRequest


def _endpoint(monkeypatch, *, name="Trip plans", pin=None, url="http://127.0.0.1:1/v1"):
    import core.database as database
    import src.llm_core as llm_core

    saved, contexts, post, calls = [], [], [], []
    session = SimpleNamespace(name=name, endpoint_url=url, model="m",
                              headers={}, history=[], add_message=saved.append)
    context = SimpleNamespace(
        user="alice", messages=[{"role": "user", "content": "hello"}],
        route_messages=[{"role": "user", "content": "hello"}], context_length=1000,
        uprefs={}, preset=SimpleNamespace(temperature=0.2, max_tokens=64, character_name=None))

    async def fake_build_context(*args, **kwargs):
        contexts.append(kwargs.get("incognito", False))
        return context

    async def fake_call(url, model, messages, **kwargs):
        calls.append(nobody_mode.keeps_nothing())
        return "hi"

    async def fake_post(*args, **kwargs):
        post.append(kwargs.get("incognito", False))

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    monkeypatch.setattr(chat_routes, "_verify_session_owner", lambda *a, **k: None)
    monkeypatch.setattr(chat_routes, "effective_user", lambda request: "alice")
    monkeypatch.setattr(chat_routes, "_clear_orphaned_session_endpoint", lambda *a, **k: False)
    monkeypatch.setattr(chat_routes, "_recover_empty_session_model", lambda *a, **k: False)
    monkeypatch.setattr(chat_routes, "_require_usable_model", lambda *a, **k: None)
    monkeypatch.setattr(chat_routes, "_enforce_chat_privileges", lambda *a, **k: None)
    monkeypatch.setattr(chat_routes, "build_chat_context", fake_build_context)
    monkeypatch.setattr(chat_routes, "clean_thinking_for_save", lambda reply, md: (reply, md))
    monkeypatch.setattr(chat_routes, "run_post_response_tasks", fake_post)
    monkeypatch.setattr(chat_routes, "_apollo_space_pin", lambda owner, sid: (
        (pin, __import__("src.apollo.spaces", fromlist=["x"]).route_guard_for(pin)) if pin else (None, None)))
    monkeypatch.setattr(database, "update_session_last_accessed", lambda session_id: None)
    router = chat_routes.setup_chat_routes(
        SimpleNamespace(get_session=lambda sid: session, save_sessions=lambda: None),
        _NonStreamChatHandler(), SimpleNamespace(), SimpleNamespace(), SimpleNamespace(),
        SimpleNamespace())
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/chat")

    def send(**fields):
        return asyncio.run(endpoint(_RouteRequest("chat"),
                                    ChatRequest(message="hello", session="s1", **fields)))
    return send, SimpleNamespace(saved=saved, contexts=contexts, post=post, calls=calls)


def test_an_ordinary_turn_is_kept_as_before(monkeypatch):
    send, seen = _endpoint(monkeypatch)
    assert send()["response"] == "hi"
    assert len(seen.saved) == 1 and seen.contexts == [False] and seen.post == [False]
    assert seen.calls == [False]


@pytest.mark.parametrize(("name", "fields"), [
    ("Trip plans", {"incognito": True}),   # the request asks
    ("Nobody", {}),                         # the chat is Nobody's, whatever the request says
])
def test_a_nobody_turn_on_the_non_streaming_door_keeps_nothing(monkeypatch, name, fields):
    send, seen = _endpoint(monkeypatch, name=name)
    assert send(**fields)["response"] == "hi"
    assert seen.saved == [], "the reply was written to the chat's saved history"
    assert seen.contexts == [True], "the context was built as an ordinary turn's"
    assert seen.post == [True], "the post-reply jobs were not told"
    assert seen.calls == [True], "the model was called outside the Nobody scope"
    from routes.chat_helpers import _incognito_messages, forget_incognito_transcript
    assert [m["role"] for m in _incognito_messages("s1")][-1:] == ["assistant"]
    forget_incognito_transcript("s1")


def test_a_pinned_space_holds_a_nobody_turn_on_this_door_too(monkeypatch):
    from fastapi import HTTPException
    from src import model_context
    monkeypatch.setattr(model_context, "_configured_endpoint_kind", lambda url: None)
    send, seen = _endpoint(monkeypatch, pin="Clinic")
    assert send(incognito=True)["response"] == "hi", "control: a local model answers"
    send, seen = _endpoint(monkeypatch, pin="Clinic", url="https://api.example.com/v1")
    with pytest.raises(HTTPException) as caught:
        send(incognito=True)
    assert caught.value.status_code == 409 and "Clinic" in caught.value.detail
    assert seen.calls == [], "the cloud model was called"


@pytest.mark.parametrize("incognito", ["false", "true"])
def test_on_the_stream_door_a_nobody_turn_in_a_pinned_space_is_held_to_it(monkeypatch, incognito):
    """The stream door checked the pin only when the turn was not Nobody's, so
    a Nobody turn in a local-only space reached a cloud model."""
    from fastapi import HTTPException
    from src import model_context
    from src.apollo import spaces
    from test_foreground_model_routing import _chat_stream_endpoint

    monkeypatch.setattr(model_context, "_configured_endpoint_kind", lambda url: None)
    endpoint = _chat_stream_endpoint(monkeypatch, "chat", {}, endpoint_url="https://api.example.com/v1")
    monkeypatch.setattr(chat_routes, "_apollo_space_pin",
                        lambda owner, sid: ("Clinic", spaces.route_guard_for("Clinic")))
    request = _RouteRequest("chat")
    request._form["incognito"] = incognito
    request._form["compare_mode"] = "false"
    with pytest.raises(HTTPException) as caught:
        asyncio.run(endpoint(request))
    assert caught.value.status_code == 409 and "Clinic" in caught.value.detail
