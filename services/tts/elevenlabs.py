# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2636`. ElevenLabs: a hosted voice, spoken on the operator's own API key.

The owner, 2026-12-21: *"Add ElevenLabs"*, after asking how to use it for its
realistic voices. Everything else in `services/tts` speaks on this server;
this one sends a reply's words to ElevenLabs (`api.elevenlabs.io`) and gets
the sound back, so Settings → Voice says so where it is chosen. Pantheon stays
free: the person whose key it is pays ElevenLabs per character.

- The key is the operator's, saved in `elevenlabs_api_key` sealed with the
  install's key (`src/secret_storage`, the store every other saved secret
  uses, so it moves to AES-256-GCM with them when that store does). It is
  write-only from a page: `key_state` says whether one is saved, never what
  it is. `ELEVENLABS_API_KEY` in the environment is used when none is saved.
- `POST /v1/text-to-speech/{voice_id}/stream` speaks: MP3 at 44.1 kHz,
  128 kbps (`mp3_44100_128`, the format every plan has), read as it arrives
  so a voice chat can play the first of it while the rest is made
  (`services/tts/speech_stream.py`).
- `GET /v2/voices` and `GET /v1/models` fill the voice and model pickers, the
  person's cloned voices included.
- Every refusal is an `ElevenLabsError` with a sentence a person can act on
  and a `kind` (`no_key`, `bad_key`, `permission`, `quota`, `busy`,
  `refused`, `unreachable`); `TTSService` speaks with the server's own voice instead and
  says which (`B2636` in `services/tts/tts_service.py`). The key is never in
  a sentence or a log line.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

API_BASE = "https://api.elevenlabs.io"
KEY_SETTING = "elevenlabs_api_key"
KEY_ENV = "ELEVENLABS_API_KEY"
# Flash v2.5: about 100 ms to its first sound, 32 languages, on every plan,
# and half the price per character of the most expressive models. The model
# picker offers the rest, as the key's account lists them.
DEFAULT_MODEL = "eleven_flash_v2_5"
OUTPUT_FORMAT = "mp3_44100_128"
# ElevenLabs reads `voice_settings.speed` between these and refuses the rest;
# Settings' speeds run 0.5× to 2×, so a speed outside is said at the nearest.
SPEED_MIN, SPEED_MAX = 0.7, 1.2
# A voice id is ElevenLabs' own: twenty letters and digits as issued. Any
# other stored `tts_voice` (`alloy`, `af_heart`) is another engine's, and the
# first voice on the account speaks instead.
_VOICE_ID = re.compile(r"^[A-Za-z0-9]{16,40}$")
_MODEL_ID = re.compile(r"^eleven_[a-z0-9_]{1,60}$")
_LIST_TTL = 300.0
_PAGES_MAX = 10            # 100 voices a page: a thousand voices is plenty to pick from
_KEY_MAX = 200


class ElevenLabsError(RuntimeError):
    """ElevenLabs did not speak. `reason` is the sentence for a person;
    `kind` what the service does about it."""

    def __init__(self, reason: str, kind: str = "refused", status: Optional[int] = None):
        super().__init__(reason)
        self.reason = reason
        self.kind = kind
        self.status = status


def is_voice_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_VOICE_ID.match(value.strip()))


def model_id(value: Any) -> str:
    """The model to speak with: the stored one when it is an ElevenLabs
    model (`tts_model` is shared with the endpoint provider's `tts-1`), else
    `DEFAULT_MODEL`."""
    value = str(value or "").strip()
    return value if _MODEL_ID.match(value) else DEFAULT_MODEL


def speed_for(speed: Any) -> float:
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        return 1.0
    if speed <= 0:
        return 1.0
    return round(min(SPEED_MAX, max(SPEED_MIN, speed)), 2)


# ── The key ──────────────────────────────────────────────────────────────────

def _saved_key() -> str:
    from src.settings import load_settings
    from src.secret_storage import decrypt
    stored = load_settings().get(KEY_SETTING) or ""
    if not isinstance(stored, str):
        return ""
    return (decrypt(stored) or "").strip()


def api_key() -> str:
    """The key to speak with: the saved one, else the environment's, else ""."""
    return _saved_key() or (os.getenv(KEY_ENV) or "").strip()


def key_state() -> Dict[str, Any]:
    """Whether a key is there and where from, for the Voice card. Never the
    key, nor any part of it."""
    saved = bool(_saved_key())
    from_env = bool((os.getenv(KEY_ENV) or "").strip())
    return {"saved": saved, "from_env": from_env and not saved, "present": saved or from_env}


def checked_key(value: Any) -> str:
    """The key as typed, held to the shape of one, or `ValueError`."""
    if not isinstance(value, str):
        raise ValueError("The API key is text, as ElevenLabs shows it.")
    value = value.strip()
    if not value:
        raise ValueError("Paste the API key from ElevenLabs (Developers → API Keys).")
    if len(value) > _KEY_MAX or not all(33 <= ord(c) < 127 for c in value):
        raise ValueError("That is not an ElevenLabs API key: it is one line of letters and digits.")
    return value


def save_key(value: str) -> None:
    """Seal and keep the key (`src/secret_storage`). The lists made with the
    key before it are forgotten."""
    from src.secret_storage import encrypt
    from src.settings import load_settings, save_settings
    settings = load_settings()
    settings[KEY_SETTING] = encrypt(checked_key(value))
    save_settings(settings)
    forget_lists()


def clear_key() -> None:
    from src.settings import load_settings, save_settings
    settings = load_settings()
    settings[KEY_SETTING] = ""
    save_settings(settings)
    forget_lists()


# ── Calls ────────────────────────────────────────────────────────────────────

def _headers(key: str, accept: str = "application/json") -> Dict[str, str]:
    return {"xi-api-key": key, "Accept": accept}


def error_from(status: int, body: Any) -> ElevenLabsError:
    """ElevenLabs' refusal in a person's words. Its body is
    `{"detail": {"status" | "code" | "type": ..., "message": ...}}`, or a
    validation list for a 422; anything else is said by its status."""
    detail = body.get("detail") if isinstance(body, dict) else None
    code, message = "", ""
    if isinstance(detail, dict):
        code = str(detail.get("status") or detail.get("code") or detail.get("type") or "")
        message = str(detail.get("message") or "")
    elif isinstance(detail, str):
        message = detail
    elif isinstance(detail, list) and detail and isinstance(detail[0], dict):
        message = str(detail[0].get("msg") or "")
    code = code.lower()
    said = f" ElevenLabs said: “{message.strip()[:200]}”" if message.strip() else ""
    if "quota" in code or status == 402 or "credit" in code:
        return ElevenLabsError(
            "The ElevenLabs account has no characters left this month." + said
            + " Add characters at elevenlabs.io, or choose another voice in Settings → Voice.",
            "quota", status)
    if status == 401 and ("permission" in code or "missing" in code):
        return ElevenLabsError(
            "The ElevenLabs API key is not allowed to do this: give it the Text to Speech and "
            "Voices permissions in ElevenLabs (Developers → API Keys)." + said, "permission", status)
    if status in (401, 403):
        return ElevenLabsError(
            "ElevenLabs did not accept the API key saved in Settings → Voice. Paste a current "
            "one from ElevenLabs (Developers → API Keys)." + said, "bad_key", status)
    if status == 429 or "busy" in code or "concurrent" in code:
        return ElevenLabsError(
            "ElevenLabs is busy for this account right now (too many requests at once)." + said,
            "busy", status)
    if status == 404 and ("voice" in code or "voice" in message.lower()):
        return ElevenLabsError(
            "The ElevenLabs voice chosen in Settings → Voice is not on this account any more. "
            "Choose another." + said, "refused", status)
    if 400 <= status < 500:
        return ElevenLabsError(f"ElevenLabs refused it ({status})." + said, "refused", status)
    return ElevenLabsError(f"ElevenLabs could not be reached (it answered {status}).", "unreachable",
                           status)


def _body_of(response) -> Any:
    try:
        return response.json()
    except Exception:
        return None


def _get(path: str, key: str, params: Optional[Dict[str, Any]] = None) -> Any:
    from src import paced_http
    try:
        r = paced_http.get_sync(API_BASE + path, params=params or {}, headers=_headers(key),
                                timeout=20, authenticated=True)
    except ElevenLabsError:
        raise
    except Exception as e:
        raise ElevenLabsError(f"ElevenLabs could not be reached ({type(e).__name__}).",
                              "unreachable") from e
    if r.status_code >= 400:
        raise error_from(r.status_code, _body_of(r))
    body = _body_of(r)
    if body is None:
        raise ElevenLabsError("ElevenLabs answered with something that is not JSON.", "unreachable")
    return body


_lists: Dict[str, Any] = {}
_lists_lock = threading.Lock()


def forget_lists() -> None:
    with _lists_lock:
        _lists.clear()


def _kept(name: str, key: str, make):
    """A list made with `key`, kept five minutes: a voice chat asks for the
    first voice on every sentence that has none chosen."""
    marker = (name, hash(key))
    now = time.monotonic()
    with _lists_lock:
        hit = _lists.get(marker)
        if hit and now - hit[0] < _LIST_TTL:
            return hit[1]
    made = make()
    with _lists_lock:
        _lists[marker] = (now, made)
    return made


def _needs_key(key: Optional[str]) -> str:
    key = key if key is not None else api_key()
    if not key:
        raise ElevenLabsError(
            "ElevenLabs is chosen in Settings → Voice, and no API key is saved for it. Paste one "
            "there (ElevenLabs → Developers → API Keys).", "no_key")
    return key


def list_voices(key: Optional[str] = None, fresh: bool = False) -> List[Dict[str, Any]]:
    """Every voice the account can speak with, its own (cloned, designed)
    first: `{id, name, category, description, preview_url}`."""
    key = _needs_key(key)
    if fresh:
        forget_lists()

    def make():
        voices: List[Dict[str, Any]] = []
        token = None
        for _ in range(_PAGES_MAX):
            params: Dict[str, Any] = {"page_size": 100, "include_total_count": "false"}
            if token:
                params["next_page_token"] = token
            page = _get("/v2/voices", key, params)
            for v in (page.get("voices") or []) if isinstance(page, dict) else []:
                if not isinstance(v, dict) or not is_voice_id(v.get("voice_id")):
                    continue
                labels = v.get("labels") if isinstance(v.get("labels"), dict) else {}
                voices.append({
                    "id": v["voice_id"],
                    "name": str(v.get("name") or v["voice_id"])[:80],
                    "category": str(v.get("category") or ""),
                    "description": ", ".join(str(labels[k]) for k in ("gender", "age", "accent")
                                             if labels.get(k))[:120],
                    "preview_url": str(v.get("preview_url") or ""),
                })
            token = page.get("next_page_token") if isinstance(page, dict) else None
            if not (isinstance(page, dict) and page.get("has_more") and token):
                break
        own = ("cloned", "generated", "professional")
        voices.sort(key=lambda v: (v["category"] not in own, v["name"].lower()))
        return voices

    return _kept("voices", key, make)


def list_models(key: Optional[str] = None) -> List[Dict[str, Any]]:
    """The models the account can speak with: `{id, name, description}`,
    `DEFAULT_MODEL` first."""
    key = _needs_key(key)

    def make():
        body = _get("/v1/models", key)
        models = []
        for m in body if isinstance(body, list) else []:
            if not isinstance(m, dict) or not _MODEL_ID.match(str(m.get("model_id") or "")):
                continue
            if m.get("can_do_text_to_speech") is False:
                continue
            models.append({"id": m["model_id"], "name": str(m.get("name") or m["model_id"])[:80],
                           "description": str(m.get("description") or "")[:240]})
        models.sort(key=lambda m: m["id"] != DEFAULT_MODEL)
        return models

    return _kept("models", key, make)


def voice_for(voice: Any, key: Optional[str] = None) -> str:
    """The voice to speak with: the stored one when it is an ElevenLabs voice,
    else the account's first."""
    if is_voice_id(voice):
        return str(voice).strip()
    voices = list_voices(key)
    if not voices:
        raise ElevenLabsError("The ElevenLabs account has no voices to speak with. Add one at "
                              "elevenlabs.io.", "refused")
    return voices[0]["id"]


def stream(text: str, voice: str, model: str, speed: float = 1.0,
           key: Optional[str] = None, chunk_size: int = 8192) -> Iterator[bytes]:
    """The sound for `text`, MP3, a piece at a time as ElevenLabs makes it.

    Raises `ElevenLabsError` before the first piece when ElevenLabs refuses or
    cannot be reached; a failure after it ends the iteration with the error,
    which the caller that has played some of it cannot take back."""
    import httpx
    from src import paced_http
    from src.rate_limiter import host_of, outbound

    key = _needs_key(key)
    voice = voice_for(voice, key)
    url = f"{API_BASE}/v1/text-to-speech/{voice}/stream"
    payload = {"text": text, "model_id": model_id(model),
               "voice_settings": {"speed": speed_for(speed)}}
    host = host_of(url)
    try:
        outbound.acquire(host, authenticated=True)
    except Exception as e:
        raise ElevenLabsError("ElevenLabs is busy for this account right now (Pantheon is waiting "
                              "out its rate limit).", "busy") from e
    client = httpx.Client(timeout=httpx.Timeout(30.0, read=60.0), follow_redirects=False,
                          mounts=paced_http.direct_mounts(url) or None)
    try:
        with client.stream("POST", url, params={"output_format": OUTPUT_FORMAT},
                           headers=_headers(key, "audio/mpeg"), json=payload) as response:
            if response.status_code >= 400:
                try:
                    body = json.loads(response.read() or b"null")
                except Exception:
                    body = None
                paced_http._observe(host, response)
                raise error_from(response.status_code, body)
            paced_http._observe(host, response)
            for piece in response.iter_bytes(chunk_size):
                if piece:
                    yield piece
    except httpx.HTTPError as e:
        outbound.note_failure(host)
        raise ElevenLabsError(f"ElevenLabs could not be reached ({type(e).__name__}).",
                              "unreachable") from e
    finally:
        client.close()


def synthesize(text: str, voice: str, model: str, speed: float = 1.0,
               key: Optional[str] = None) -> bytes:
    """The whole sound for `text`, MP3 (`stream`, read to its end)."""
    audio = b"".join(stream(text, voice, model, speed, key))
    if not audio:
        raise ElevenLabsError("ElevenLabs answered with no sound.", "refused")
    return audio
