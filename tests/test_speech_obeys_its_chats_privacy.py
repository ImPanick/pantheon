# SPDX-License-Identifier: AGPL-3.0-or-later
"""B3301/B3302: real speech routes, fixture accounts, and no external transport."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite
from tests.test_elevenlabs_speaks_on_its_key import (
    _service, _save_key, world as voice_world,  # noqa: F401
)


@pytest.fixture
def speech(voice_world, monkeypatch, tmp_path):
    import core.database as db
    from routes.tts_routes import setup_tts_routes
    factory, engine, handle = make_temp_sqlite(db.Base.metadata)
    monkeypatch.setattr(db, "SessionLocal", factory)
    auth = signed_in(monkeypatch, tmp_path / "accounts", admin="alice", members=("bob",))
    session = factory()
    session.add_all([
        db.SensitivityLabel(key="private", name="Private", cloud_policy="local_only"),
        db.SensitivityLabel(key="baa", name="BAA", cloud_policy="baa_only"),
        db.SensitivityLabel(key="locked", name="Locked", cloud_policy="local_only", key_mode="strict",
                            kek_ref="env:FIXTURE_MISSING_LABEL_KEY", key_locked_at=db.utcnow_naive()),
        db.Session(id="plain", name="Fixture", owner="alice", endpoint_url="http://127.0.0.1:9/v1", model="fixture"),
        db.Session(id="private", name="Fixture", owner="alice", label_set="private", endpoint_url="http://127.0.0.1:9/v1", model="fixture"),
        db.Session(id="baa", name="Fixture", owner="alice", label_set="baa", endpoint_url="http://127.0.0.1:9/v1", model="fixture"),
        db.Session(id="unknown-label", name="Fixture", owner="alice", label_set="gone", endpoint_url="http://127.0.0.1:9/v1", model="fixture"),
        db.Session(id="locked", name="Fixture", owner="alice", label_set="locked", endpoint_url="http://127.0.0.1:9/v1", model="fixture"),
    ])
    session.commit()
    session.close()
    _save_key(voice_world)
    service = _service(voice_world)
    app = as_person(FastAPI(), "alice", auth_manager=auth)
    app.include_router(setup_tts_routes(service))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, service=service, world=voice_world, db=factory)
    engine.dispose()
    handle.close()


@pytest.mark.parametrize("path", ["/api/tts/synthesize", "/api/tts/stream"])
@pytest.mark.parametrize("origin", [None, "private", "unknown-label"])
def test_restricted_or_missing_provenance_sends_no_words_to_a_provider(speech, path, origin):
    body = {"text": "Ordinary fixture words."}
    if origin:
        body["session_id"] = origin
    response = speech.client.post(path, json=body)
    assert response.status_code == 403, response.text
    assert speech.world.api.spoken() == []


def test_an_unlabeled_chat_keeps_its_configured_voice(speech):
    response = speech.client.post("/api/tts/synthesize", json={"text": "Fixture words.", "session_id": "plain"})
    assert response.status_code == 200, response.text
    assert len(speech.world.api.spoken()) == 1
    assert response.headers["cache-control"] == "no-store"


def test_a_baa_restricted_chat_checks_the_actual_provider(speech, monkeypatch):
    from src import model_context
    monkeypatch.setattr(model_context, "endpoint_baa_on_file", lambda url: False)
    body = {"text": "Fixture words.", "session_id": "baa"}
    assert speech.client.post("/api/tts/synthesize", json=body).status_code == 403
    assert speech.world.api.spoken() == []
    monkeypatch.setattr(model_context, "endpoint_baa_on_file", lambda url: True)
    response = speech.client.post("/api/tts/synthesize", json=body)
    assert response.status_code == 200, response.text


def test_a_private_chat_uses_a_local_voice_without_a_disk_cache(speech):
    speech.world.settings["tts_provider"] = "kokoro"
    response = speech.client.post("/api/tts/synthesize", json={"text": "Fixture words.", "session_id": "private"})
    assert response.status_code == 200, response.text
    assert list(speech.service.cache_dir.iterdir()) == []
    assert speech.world.api.spoken() == []


def test_a_provider_cache_hit_does_not_skip_the_chat_policy(speech):
    body = {"text": "Identical fixture words.", "session_id": "plain"}
    assert speech.client.post("/api/tts/synthesize", json=body).status_code == 200
    speech.world.api.asked.clear()
    body["session_id"] = "private"
    assert speech.client.post("/api/tts/synthesize", json=body).status_code == 403
    assert speech.world.api.spoken() == []


def test_an_unknown_chat_is_not_treated_as_unlabeled(speech):
    response = speech.client.post("/api/tts/synthesize", json={"text": "Fixture.", "session_id": "not-found"})
    assert response.status_code == 404
    assert speech.world.api.spoken() == []


def test_a_person_can_still_preview_the_configured_voice(speech):
    response = speech.client.post("/api/tts/synthesize", json={"text": "Voice preview.", "preview": True})
    assert response.status_code == 200, response.text


def test_preview_does_not_override_an_explicit_private_origin(speech):
    response = speech.client.post("/api/tts/synthesize",
                                  json={"text": "Fixture.", "preview": True, "session_id": "private"})
    assert response.status_code == 403
    assert speech.world.api.spoken() == []


def test_a_delegated_request_cannot_claim_the_browser_preview_exception(speech):
    from core.middleware import INTERNAL_TOOL_HEADER
    response = speech.client.post("/api/tts/synthesize", headers={INTERNAL_TOOL_HEADER: "fixture"},
                                  json={"text": "Fixture.", "preview": True})
    assert response.status_code == 403
    assert speech.world.api.spoken() == []


def test_browser_speech_receives_the_source_policy(speech):
    assert speech.client.get("/api/tts/policy?session_id=private").json() == {"local_only": True}
    assert speech.client.get("/api/tts/policy?session_id=plain").json() == {"local_only": False}
    assert speech.client.get("/api/tts/policy").json() == {"local_only": True}


def test_a_locked_chat_is_not_spoken_even_by_a_local_voice(speech):
    speech.world.settings["tts_provider"] = "kokoro"
    response = speech.client.post("/api/tts/synthesize", json={"text": "Fixture.", "session_id": "locked"})
    assert response.status_code == 423, response.text
    assert list(speech.service.cache_dir.iterdir()) == []


def test_chatterbox_uses_only_the_checked_destination(monkeypatch):
    from services.tts.chatterbox_client import ChatterboxClient
    sent = []
    monkeypatch.setenv("PANTHEON_CHATTERBOX_URL", "http://127.0.0.1:9912")

    def post(url, **kwargs):
        sent.append((url, kwargs))
        return SimpleNamespace(status_code=200, content=b"fixture-not-real-audio")

    service = ChatterboxClient(get=lambda *a, **kw: None, post=post)
    monkeypatch.setattr(service, "health", lambda **kw: {"ok": True})
    assert service.synthesize("Fixture words.") == b"fixture-not-real-audio"
    assert sent[0][0] == "http://127.0.0.1:9912/v1/audio/speech"
    assert sent[0][1]["follow_redirects"] is False


@pytest.mark.parametrize("timer_fires", [False, True])
def test_unread_speech_expires_on_access_or_while_idle(monkeypatch, timer_fires):
    from services.tts import speech_stream as streams
    timers = []

    class Timer:
        def __init__(self, seconds, call, args):
            self.call, self.args, self.cancelled = call, args, False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    class Voice:
        def stream(self, text):
            yield b"fixture-not-real-audio"

    monkeypatch.setattr(streams.threading, "Timer", Timer)
    tid = streams.open_stream(Voice(), "fixture", None, "fixture-owner")["ticket"]
    ticket = streams._tickets[tid]
    try:
        ticket.made -= streams._TTL + 1
        if timer_fires:
            timers[-1].call(*timers[-1].args)
        assert streams.take(tid, "fixture-owner") is None
        assert tid not in streams._tickets and ticket.stopped
        assert timers[-1].cancelled
    finally:
        streams._forget(tid)
