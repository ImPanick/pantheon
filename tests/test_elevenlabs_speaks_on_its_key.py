# SPDX-License-Identifier: AGPL-3.0-or-later
r"""`B2636`, `B2638` — ElevenLabs speaks on the operator's API key, and this
server's own voice speaks when it cannot.

The owner, 2026-12-21: *"Add ElevenLabs"*. What a person would notice:

- the key is kept sealed, said back only as "a key is saved", and a key
  ElevenLabs refuses is not kept;
- a sentence is spoken by ElevenLabs in the voice and model chosen, at a
  speed it accepts;
- no key, a key it refuses or a month's characters spent: Kokoro speaks
  instead, and Settings says why;
- a voice chat's sentence plays while it is still arriving, once, for the
  person who asked, and a Nobody sentence is not kept.

ElevenLabs is answered by an `httpx.MockTransport` standing in for
`api.elevenlabs.io`: no key is needed and nothing leaves the machine.
"""
from __future__ import annotations

import json
import types

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

VOICE = "21m00Tcm4TlvDq8ikWAM"
MINE = "AbCdEfGhIjKlMnOpQrSt"
KEY = "sk_live_test_0123456789abcdef"
MP3 = [b"ID3\x04\x00first-piece", b"second-piece", b"third-piece"]


class _ElevenLabs:
    """`api.elevenlabs.io`, as much of it as Pantheon asks."""

    def __init__(self):
        self.asked = []
        self.refuse = None          # (status, body) every request answers
        self.voices = [
            {"voice_id": VOICE, "name": "Rachel", "category": "premade",
             "labels": {"gender": "female", "accent": "american"}, "preview_url": "https://x/p.mp3"},
            {"voice_id": MINE, "name": "Panick's clone", "category": "cloned", "labels": {}},
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        assert request.url.host == "api.elevenlabs.io"
        if self.refuse:
            status, body = self.refuse
            return httpx.Response(status, json=body)
        if request.headers.get("xi-api-key") != KEY:
            return httpx.Response(401, json={"detail": {"status": "invalid_api_key",
                                                        "message": "Invalid API key"}})
        path = request.url.path
        if path == "/v2/voices":
            return httpx.Response(200, json={"voices": self.voices, "has_more": False,
                                              "next_page_token": None})
        if path == "/v1/models":
            return httpx.Response(200, json=[
                {"model_id": "eleven_v4", "name": "Eleven v4", "can_do_text_to_speech": True},
                {"model_id": "eleven_flash_v2_5", "name": "Eleven Flash v2.5", "can_do_text_to_speech": True},
                {"model_id": "eleven_english_sts_v2", "name": "STS", "can_do_text_to_speech": False},
            ])
        if path.startswith("/v1/text-to-speech/") and path.endswith("/stream"):
            return httpx.Response(200, headers={"content-type": "audio/mpeg"},
                                  stream=httpx.ByteStream(b"".join(MP3)))
        return httpx.Response(404, json={"detail": {"status": "not_found", "message": path}})

    def spoken(self):
        return [r for r in self.asked if r.url.path.endswith("/stream")]


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import src.secret_storage as secret_storage
    import src.settings as S
    from services.tts import elevenlabs
    from src.rate_limiter import outbound

    api = _ElevenLabs()
    transport = httpx.MockTransport(api)
    real = httpx.Client

    class Client(real):
        def __init__(self, *a, **kw):
            kw.pop("mounts", None)
            kw["transport"] = transport
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(outbound, "acquire", lambda host, **k: 0.0)
    import routes.tts_routes as tts_routes
    monkeypatch.setattr(tts_routes, "require_admin", lambda request: None)   # an admin's page
    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    secret_storage.reset_cache()
    monkeypatch.delenv(elevenlabs.KEY_ENV, raising=False)
    stored = {"tts_enabled": True, "tts_provider": "elevenlabs", "tts_voice": "alloy",
              "tts_model": "tts-1", "tts_speed": "1"}
    monkeypatch.setattr(S, "load_settings", lambda *a, **k: dict(S.DEFAULT_SETTINGS, **stored))
    monkeypatch.setattr(S, "save_settings", lambda s: stored.update(s))
    elevenlabs.forget_lists()
    yield types.SimpleNamespace(api=api, settings=stored, tmp=tmp_path)
    elevenlabs.forget_lists()
    secret_storage.reset_cache()


def _service(world, kokoro=True):
    from services.tts.tts_service import TTSService
    service = TTSService(cache_dir=str(world.tmp / "tts-cache"))
    service._chatterbox.available = lambda: False
    service._chatterbox.health = lambda: {"ok": False, "reason": "Chatterbox is not running."}
    if kokoro:
        service._kokoro_blocker = lambda: None
        service._kokoro_cpu.synthesize = lambda text, voice, speed: b"RIFF....WAVEkokoro:" + text.encode()
    else:
        service._kokoro_blocker = lambda: "Kokoro is not installed on this server."
        service._piper_blocker = lambda settings: "Piper is not installed on this server."
    return service


def _client(service):
    from routes.tts_routes import setup_tts_routes
    from tests.helpers.signed_in import as_person
    app = as_person(FastAPI(), "alice")
    app.include_router(setup_tts_routes(service))
    class PreviewClient(TestClient):
        # These provider-contract tests exercise the Settings voice preview.
        # Chat provenance and label policy are exercised by the speech-policy suite.
        def post(self, url, **kwargs):
            if url in ("/api/tts/synthesize", "/api/tts/stream"):
                kwargs["json"] = {**kwargs.get("json", {}), "preview": True}
            return super().post(url, **kwargs)
    return PreviewClient(app)


def _save_key(world):
    from services.tts import elevenlabs
    elevenlabs.save_key(KEY)


# ── The key ──

def test_a_saved_key_is_sealed_and_only_said_to_be_there(world):
    from services.tts import elevenlabs
    client = _client(_service(world))
    r = client.post("/api/tts/elevenlabs/key", json={"api_key": f"  {KEY}  "})
    assert r.status_code == 200, r.text
    assert r.json()["key"] == {"saved": True, "from_env": False, "present": True}
    sealed = world.settings["elevenlabs_api_key"]
    assert sealed.startswith("enc:") and KEY not in sealed, "kept sealed, never in the clear"
    assert elevenlabs.api_key() == KEY
    shown = client.get("/api/tts/elevenlabs").json()
    assert KEY not in json.dumps(shown) and shown["key"]["saved"] is True
    assert client.delete("/api/tts/elevenlabs/key").json()["key"]["present"] is False
    assert world.settings["elevenlabs_api_key"] == ""


def test_only_an_admin_reaches_the_key_and_the_lists(world, monkeypatch):
    import routes.tts_routes as tts_routes
    from core.middleware import require_admin
    monkeypatch.setattr(tts_routes, "require_admin", require_admin)
    client = _client(_service(world))
    assert client.post("/api/tts/elevenlabs/key", json={"api_key": KEY}).status_code == 403
    assert client.get("/api/tts/elevenlabs/voices").status_code == 403
    assert client.delete("/api/tts/elevenlabs/key").status_code == 403
    assert not world.settings.get("elevenlabs_api_key")


def test_a_key_elevenlabs_refuses_is_not_kept(world):
    client = _client(_service(world))
    r = client.post("/api/tts/elevenlabs/key", json={"api_key": "sk_wrong"})
    assert r.status_code == 400
    assert "did not accept the API key" in r.json()["detail"]["message"]
    assert not world.settings.get("elevenlabs_api_key")


def test_a_key_that_may_not_list_voices_is_kept_and_says_so(world):
    world.api.refuse = (401, {"detail": {"status": "missing_permissions",
                                         "message": "The API key is missing voices_read"}})
    client = _client(_service(world))
    r = client.post("/api/tts/elevenlabs/key", json={"api_key": KEY})
    assert r.status_code == 200
    assert "Voices permissions" in r.json()["warning"]
    assert world.settings["elevenlabs_api_key"].startswith("enc:")


def test_the_environments_key_is_used_when_none_is_saved(world, monkeypatch):
    from services.tts import elevenlabs
    monkeypatch.setenv(elevenlabs.KEY_ENV, KEY)
    assert elevenlabs.key_state() == {"saved": False, "from_env": True, "present": True}
    assert elevenlabs.api_key() == KEY


# ── Lists ──

def test_voices_list_the_accounts_own_first_and_models_only_those_that_speak(world):
    _save_key(world)
    client = _client(_service(world))
    voices = client.get("/api/tts/elevenlabs/voices").json()["voices"]
    assert [v["id"] for v in voices] == [MINE, VOICE], "the cloned voice first"
    assert voices[1]["description"] == "female, american"
    models = client.get("/api/tts/elevenlabs/models").json()["models"]
    assert [m["id"] for m in models] == ["eleven_flash_v2_5", "eleven_v4"]
    assert all(r.headers["xi-api-key"] == KEY for r in world.api.asked)


def test_without_a_key_the_lists_say_where_to_put_one(world):
    client = _client(_service(world))
    r = client.get("/api/tts/elevenlabs/voices")
    assert r.status_code == 400 and r.json()["detail"]["kind"] == "no_key"


# ── Speaking ──

def test_a_sentence_is_said_in_the_chosen_voice_model_and_a_speed_it_accepts(world):
    _save_key(world)
    world.settings.update(tts_voice=MINE, tts_model="eleven_v4", tts_speed="2")
    service = _service(world)
    audio = service.synthesize("Hello from Pantheon.")
    assert audio == b"".join(MP3)
    (asked,) = world.api.spoken()
    assert asked.url.path == f"/v1/text-to-speech/{MINE}/stream"
    assert asked.url.params["output_format"] == "mp3_44100_128"
    body = json.loads(asked.content)
    assert body == {"text": "Hello from Pantheon.", "model_id": "eleven_v4",
                    "voice_settings": {"speed": 1.2}}, "2x is said at ElevenLabs' fastest"
    assert service.fallback_reason() is None
    assert service.synthesize("Hello from Pantheon.") == audio
    assert len(world.api.spoken()) == 1, "said again from the cache"


def test_another_engines_voice_and_model_mean_the_accounts_first_voice_and_flash(world):
    _save_key(world)          # tts_voice "alloy", tts_model "tts-1": the endpoint's
    _service(world).synthesize("Hi.")
    (asked,) = world.api.spoken()
    assert asked.url.path == f"/v1/text-to-speech/{MINE}/stream"
    assert json.loads(asked.content)["model_id"] == "eleven_flash_v2_5"


@pytest.mark.parametrize("refusal, said", [
    ((401, {"detail": {"status": "quota_exceeded", "message": "This request exceeds your quota."}}),
     "no characters left this month"),
    ((401, {"detail": {"status": "invalid_api_key", "message": "Invalid API key"}}),
     "did not accept the API key"),
    ((429, {"detail": {"status": "too_many_concurrent_requests", "message": "Too many"}}),
     "busy for this account"),
    ((503, {}), "could not be reached"),
])
def test_when_elevenlabs_cannot_speak_kokoro_does_and_says_why(world, refusal, said):
    _save_key(world)
    world.settings["tts_voice"] = VOICE
    world.api.refuse = refusal
    service = _service(world)
    audio = service.synthesize("The plan is ready.")
    assert audio.startswith(b"RIFF") and b"kokoro:The plan is ready." in audio
    assert said in service.fallback_reason() and service.fallback_reason().endswith("Kokoro spoke instead.")
    stats = service.get_stats()
    assert stats["provider"] == "elevenlabs" and said in stats["fallback_reason"]


def test_without_a_key_kokoro_speaks_and_settings_says_so(world):
    service = _service(world)
    assert service.can_speak() is True
    assert service.synthesize("No key yet.").startswith(b"RIFF")
    assert world.api.asked == [], "nothing is sent without a key"
    stats = service.get_stats()
    assert stats["key"]["present"] is False and stats["streams"] is False
    assert "no API key is saved" in stats["fallback_reason"]


def test_with_no_key_and_no_voice_of_its_own_the_server_says_why(world):
    service = _service(world, kokoro=False)
    assert service.can_speak() is False
    reason = service.unavailable_reason()
    assert "no API key is saved" in reason and "No voice on this server can speak instead" in reason
    r = _client(service).post("/api/tts/synthesize", json={"text": "Hi.", "format": "audio"})
    assert r.status_code == 503 and "no API key is saved" in r.json()["detail"]["message"]


# ── A voice chat's sentence, played as it arrives (`B2638`) ──

def test_a_streamed_sentence_plays_once_for_its_person_and_is_kept(world):
    _save_key(world)
    world.settings["tts_voice"] = VOICE
    service = _service(world)
    client = _client(service)
    r = client.post("/api/tts/stream", json={"text": "Streaming now."})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"].startswith("/api/tts/stream/") and body["media_type"] == "audio/mpeg"
    played = client.get(body["url"])
    assert played.status_code == 200 and played.content == b"".join(MP3)
    assert played.headers["content-type"].startswith("audio/mpeg")
    assert client.get(body["url"]).status_code == 404, "read once"
    assert client.get("/api/tts/stream/not-a-ticket").status_code == 404
    assert service.synthesize("Streaming now.") == b"".join(MP3)
    assert len(world.api.spoken()) == 1, "the whole sound went into the speech cache"


def test_a_nobody_sentence_is_streamed_and_not_kept(world):
    _save_key(world)
    world.settings["tts_voice"] = VOICE
    service = _service(world)
    client = _client(service)
    body = client.post("/api/tts/stream", json={"text": "Off the record.", "incognito": True}).json()
    assert client.get(body["url"]).content == b"".join(MP3)
    assert list((world.tmp / "tts-cache").glob("*")) == []


def test_a_sentence_elevenlabs_refuses_is_streamed_in_kokoros_voice(world):
    _save_key(world)
    world.api.refuse = (401, {"detail": {"status": "quota_exceeded", "message": "quota"}})
    client = _client(_service(world))
    body = client.post("/api/tts/stream", json={"text": "Fallback."}).json()
    assert body["media_type"] == "audio/wav" and "Kokoro spoke instead" in body["fallback_reason"]
    assert client.get(body["url"]).content.startswith(b"RIFF")


def test_another_voice_streams_whole(world):
    world.settings["tts_provider"] = "kokoro"
    client = _client(_service(world))
    body = client.post("/api/tts/stream", json={"text": "Kokoro here."}).json()
    assert client.get(body["url"]).content == b"RIFF....WAVEkokoro:Kokoro here."
    assert world.api.asked == []


def test_someone_elses_ticket_is_not_theirs(world, monkeypatch):
    from services.tts import speech_stream
    _save_key(world)
    world.settings["tts_voice"] = VOICE
    opened = speech_stream.open_stream(_service(world), "Mine.", None, "alice")
    assert speech_stream.take(opened["ticket"], "bob") is None
    ticket = speech_stream.take(opened["ticket"], "alice")
    assert b"".join(speech_stream.read(ticket, opened["ticket"])) == b"".join(MP3)


def test_the_key_is_never_in_a_sentence(world):
    from services.tts import elevenlabs
    for status, body in [(401, {"detail": {"status": "invalid_api_key", "message": "bad"}}),
                         (402, {}), (422, {"detail": [{"msg": "text too long"}]}), (500, None)]:
        assert KEY not in elevenlabs.error_from(status, body).reason
    assert elevenlabs.error_from(422, {"detail": [{"msg": "text too long"}]}).reason.endswith("“text too long”")
