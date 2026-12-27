# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/tts_routes.py
"""
TTS API routes — multi-provider (Kokoro, Chatterbox, Piper, local Kokoro on a
GPU, ElevenLabs, API endpoint, browser), in the voice each person chose for
themselves.
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
import asyncio
import logging

from core.middleware import require_admin, require_operator
from src.auth_helpers import get_current_user
from src.env_flags import request_flag
from src.route_locality import RouteRefused

logger = logging.getLogger(__name__)

class TTSRequest(BaseModel):
    text: str
    format: str = "audio"  # "audio" or "base64"
    # `B1730`. A voice to hear instead of the person's own, for Settings →
    # Conversation's "Hear it" before they keep it. All three or none.
    engine: Optional[str] = None
    voice: Optional[str] = None
    speed: Optional[float] = None
    # `B2097`. Spoken for a Nobody chat: said, and not kept in the speech
    # cache (`TTSService._put_cache` asks `src/nobody_mode.keeps_nothing`).
    incognito: bool = False
    session_id: Optional[str] = None
    # Settings previews contain the person's deliberately chosen sample, not
    # an agent's reply. Only a browser session may request that exception.
    preview: bool = False


def _speech_guard(asked: TTSRequest, http: Request):
    """B3301: resolve speech provenance and policy on the server, before work."""
    from src.auth_helpers import request_is_a_person
    from src.route_locality import RouteGuard
    user = get_current_user(http)
    if asked.session_id:
        from core.database import SessionLocal
        from src.chat_participants import chat_access
        from src.chat_labels import guard_for_set
        from src.design_access import AccessRefused
        db = SessionLocal()
        try:
            chat, _role = chat_access(db, user, asked.session_id)
            guard = guard_for_set(db, chat.label_set, session_id=chat.id, owner=user)
            from src.apollo import spaces
            pin = spaces.route_guard_for(spaces.local_only_for_session(db, chat.owner, chat.id))
            if pin is not None:
                guard = pin.stricter(guard)
            if guard and guard.locked:
                raise HTTPException(423, detail={"message": guard.locked})
            return guard
        except AccessRefused as e:
            raise HTTPException(e.status, detail={"message": e.sentence}) from None
        finally:
            db.close()
    if asked.preview:
        if not user or not request_is_a_person(http):
            raise HTTPException(403, detail={"message": "Only a person can preview a voice."})
        return None
    return RouteGuard(sentence="Speech without an originating chat stays on this server. Choose a local voice.")

def setup_tts_routes(tts_service):
    """Setup TTS routes with the provided TTS service"""
    router = APIRouter(prefix="/api/tts", tags=["tts"])

    # `B1730`. A service that speaks in each person's own voice; a stand-in
    # without it (a test's) is asked as before.
    personal = callable(getattr(tts_service, "personal_voices", None))

    def _choice_of(request: Request, asked: Optional[TTSRequest] = None):
        """The voice this person hears: the one a preview asks for, else the
        one they chose (`services/tts/personal_voice.py`), else `None`, the
        server's."""
        from services.tts import personal_voice
        if asked is not None and (asked.engine is not None or asked.voice is not None
                                  or asked.speed is not None):
            return personal_voice.checked_voice(
                {"engine": asked.engine or "", "voice": asked.voice or "", "speed": asked.speed})
        return personal_voice.choice_for(get_current_user(request))

    @router.get("/policy")
    async def speech_policy(http: Request, session_id: Optional[str] = None):
        # A browser voice has no server-verified provider/BAA identity. For a
        # restricted chat it must therefore be a device-local voice.
        guard = await asyncio.to_thread(_speech_guard, TTSRequest(text="", session_id=session_id), http)
        return JSONResponse({"local_only": bool(guard and guard.reach != "allow")},
                            headers={"Cache-Control": "no-store"})

    @router.get("/stats")
    async def get_tts_stats(request: Request):
        """Get TTS service statistics: what this person will hear. `?for=server`
        is the server's own voice (Settings → Voice); `?warm=1` loads the
        voice now, for a page about to be spoken to (a voice call, or the
        Conversation switch turned on)."""
        try:
            # `B1717`. Off the event loop: asking about Kokoro builds its
            # pipeline, and asking about Piper reads the voice folders.
            if not personal:
                return await asyncio.to_thread(tts_service.get_stats)
            server = request.query_params.get("for") == "server"
            warm = request_flag(request.query_params.get("warm"))

            def _stats():
                from services.tts import personal_voice
                user = get_current_user(request)
                choice = None if server else personal_voice.choice_for(user)
                warmed = warm or (not server and personal_voice.conversation_on(user))
                return tts_service.get_stats(choice=choice, warm=warmed)

            return await asyncio.to_thread(_stats)
        except Exception as e:
            logger.error(f"Failed to get TTS stats: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.get("/voices")
    async def get_tts_voices():
        """`B1730`. The voices a person may choose for their own (Settings →
        Conversation): each engine on this server, whether it speaks here now
        and why not, and the server's voice they hear when they choose none."""
        if not personal:
            raise HTTPException(status_code=404, detail="This server has no voices to choose.")
        try:
            return await asyncio.to_thread(tts_service.personal_voices)
        except Exception as e:
            logger.error(f"Failed to list TTS voices: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.post("/synthesize")
    async def synthesize_speech(request: TTSRequest, http: Request):
        """Synthesize speech from text"""
        from src import nobody_mode
        from src.route_locality import guard_scope
        guard = await asyncio.to_thread(_speech_guard, request, http)
        # `B2097`: the worker threads below inherit the mark.
        with guard_scope(guard), nobody_mode.turn_scope(request.incognito or bool(guard)):
            return await _synthesize_speech(request, http)

    async def _synthesize_speech(request: TTSRequest, http: Request):
        # `B1717`. What this server says when it cannot speak: why, when it
        # knows (the voice call shows it rather than going quiet).
        def _said(default: str) -> str:
            ask = getattr(tts_service, "failure_reason", None)
            return (ask() if callable(ask) else None) or default

        try:
            choice = None
            if personal:
                choice = await asyncio.to_thread(_choice_of, http, request)
                if choice and choice.get("engine") == "browser" and request.engine:
                    raise HTTPException(status_code=400, detail={
                        "message": "The browser's own voices speak in the browser, not on this server."})
            # `B1717`. Asked, and spoken, in a worker thread: synthesis ran on
            # the server's event loop, so every sentence a voice call spoke
            # stopped every other request for as long as it took.
            speaks = ((lambda: tts_service.can_speak(choice)) if personal
                      else (lambda: tts_service.available))
            if not await asyncio.to_thread(speaks):
                ask = getattr(tts_service, "unavailable_reason", None)
                if callable(ask):
                    reason = await asyncio.to_thread(ask, choice) if personal else await asyncio.to_thread(ask)
                else:
                    reason = None
                raise HTTPException(
                    status_code=503,
                    detail={"message": reason or "TTS service not available"}
                )

            if request.format == "base64":
                audio_b64 = await asyncio.to_thread(
                    (lambda: tts_service.synthesize_to_base64(request.text, choice=choice)) if choice
                    else (lambda: tts_service.synthesize_to_base64(request.text)))
                if not audio_b64:
                    raise HTTPException(
                        status_code=500,
                        detail={"message": _said("Synthesis failed")}
                    )
                return JSONResponse({"audio": audio_b64}, headers={"Cache-Control": "no-store"})
            
            else:  # audio format
                audio_data = await asyncio.to_thread(
                    (lambda: tts_service.synthesize(request.text, choice=choice)) if choice
                    else (lambda: tts_service.synthesize(request.text)))
                if not audio_data:
                    raise HTTPException(
                        status_code=500,
                        detail={"message": _said("Synthesis failed")}
                    )
                
                # Detect format from magic bytes (MP3: ID3 tag or sync word ff e0+)
                is_mp3 = audio_data[:3] == b'ID3' or (len(audio_data) >= 2 and audio_data[0] == 0xff and (audio_data[1] & 0xe0) == 0xe0)
                mime = "audio/mpeg" if is_mp3 else "audio/wav"
                headers = {
                    "Cache-Control": "no-store",
                    "Content-Disposition": "inline; filename=speech.mp3" if "mpeg" in mime else "inline; filename=speech.wav"
                }
                spoke = getattr(tts_service, "voice_for", None)
                if callable(spoke):
                    # `B1730`. Which voice spoke (engine/voice), for the page
                    # and for anyone checking which one they hear.
                    try:
                        headers["X-Pantheon-Voice"] = (await asyncio.to_thread(spoke, choice)).encode(
                            "ascii", "replace").decode("ascii")
                    except Exception:
                        pass
                return Response(
                    content=audio_data,
                    media_type=mime,
                    headers=headers,
                )
        
        except HTTPException:
            raise
        except RouteRefused as e:
            raise HTTPException(403, detail={"message": f"{e} Choose a local voice in Settings → Conversation."}) from None
        except Exception as e:
            logger.error(f"Synthesis error: {e}", exc_info=True)
            raise HTTPException(
                status_code=500,
                detail={"message": f"Synthesis failed: {str(e)}"}
            )

    @router.post("/stream")
    async def open_speech_stream(request: TTSRequest, http: Request):
        """`B2638`. Start saying `text` and answer the address its sound plays
        from (`GET /api/tts/stream/<ticket>`) once the first of it is here:
        ElevenLabs a piece at a time, any other voice whole
        (`services/tts/speech_stream.py`)."""
        from src import nobody_mode
        from src.route_locality import guard_scope, RouteRefused
        from services.tts import speech_stream
        if not callable(getattr(tts_service, "stream", None)):
            raise HTTPException(status_code=404, detail={"message": "This server does not stream speech."})
        guard = await asyncio.to_thread(_speech_guard, request, http)
        with guard_scope(guard), nobody_mode.turn_scope(request.incognito or bool(guard)):
            choice = await asyncio.to_thread(_choice_of, http, request) if personal else None
            if choice and choice.get("engine") == "browser":
                raise HTTPException(status_code=400, detail={
                    "message": "The browser's own voices speak in the browser, not on this server."})
            if not await asyncio.to_thread(tts_service.can_speak, choice):
                reason = await asyncio.to_thread(tts_service.unavailable_reason, choice)
                raise HTTPException(status_code=503, detail={"message": reason or "TTS service not available"})
            owner = get_current_user(http)
            try:
                check = getattr(tts_service, "check_speech_route", None)
                if callable(check):
                    await asyncio.to_thread(check, choice)
                opened = await asyncio.to_thread(
                    speech_stream.open_stream, tts_service, request.text, choice, owner)
            except RouteRefused as e:
                raise HTTPException(403, detail={"message": f"{e} Choose a local voice in Settings → Conversation."}) from None
            except RuntimeError as e:
                raise HTTPException(status_code=500, detail={"message": str(e) or "Synthesis failed"})
        body = {"url": f"/api/tts/stream/{opened['ticket']}", "media_type": opened["media_type"]}
        fell_back = getattr(tts_service, "fallback_reason", None)
        if callable(fell_back) and fell_back():
            body["fallback_reason"] = fell_back()
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @router.get("/stream/{ticket}")
    async def read_speech_stream(ticket: str, http: Request):
        """`B2638`. The sound a `POST /api/tts/stream` started, for its own
        person, once, played as it arrives."""
        from services.tts import speech_stream
        held = speech_stream.take(ticket, get_current_user(http))
        if held is None:
            raise HTTPException(status_code=404, detail={"message": "That sound has been played or has expired."})
        return StreamingResponse(speech_stream.read(held, ticket), media_type=speech_stream.media_type(held),
                                 headers={"Cache-Control": "no-store"})

    # ── `B2636`. ElevenLabs: the key, and what it can speak with ──
    # An admin's, as the rest of Settings → Voice is (`POST /api/auth/settings`).
    # The key is written here and never read back: `key` says only whether
    # one is saved.

    class ElevenLabsKey(BaseModel):
        api_key: str

    def _elevenlabs_error(e) -> HTTPException:
        status = 400 if e.kind in ("bad_key", "no_key", "permission") else 502
        return HTTPException(status_code=status, detail={"message": e.reason, "kind": e.kind})

    @router.get("/elevenlabs")
    async def elevenlabs_state(request: Request):
        require_admin(request)
        from services.tts import elevenlabs
        return {"key": await asyncio.to_thread(elevenlabs.key_state)}

    @router.post("/elevenlabs/key")
    async def save_elevenlabs_key(body: ElevenLabsKey, request: Request):
        """Check the key with ElevenLabs, then keep it sealed. A key it does
        not accept is not kept; one it accepts but that may not list voices
        is kept, and the answer says what it may not do."""
        require_admin(request)
        from services.tts import elevenlabs
        try:
            key = elevenlabs.checked_key(body.api_key)
        except ValueError as e:
            raise HTTPException(status_code=400, detail={"message": str(e)})
        warning = None
        try:
            await asyncio.to_thread(elevenlabs.list_voices, key, True)
        except elevenlabs.ElevenLabsError as e:
            if e.kind == "bad_key":
                raise _elevenlabs_error(e)
            # Kept: a key allowed to speak but not to list voices, or a check
            # ElevenLabs did not answer, is still the key the person gave.
            warning = e.reason
        await asyncio.to_thread(elevenlabs.save_key, key)
        answer = {"key": await asyncio.to_thread(elevenlabs.key_state)}
        if warning:
            answer["warning"] = warning
        return answer

    @router.delete("/elevenlabs/key")
    async def clear_elevenlabs_key(request: Request):
        require_admin(request)
        from services.tts import elevenlabs
        await asyncio.to_thread(elevenlabs.clear_key)
        return {"key": await asyncio.to_thread(elevenlabs.key_state)}

    @router.get("/elevenlabs/voices")
    async def elevenlabs_voices(request: Request):
        """Every voice the key's account can speak with, its own first;
        `?fresh=1` asks ElevenLabs again (a voice cloned a minute ago)."""
        require_admin(request)
        from services.tts import elevenlabs
        try:
            voices = await asyncio.to_thread(
                elevenlabs.list_voices, None, request_flag(request.query_params.get("fresh")))
        except elevenlabs.ElevenLabsError as e:
            raise _elevenlabs_error(e)
        return {"voices": voices}

    @router.get("/elevenlabs/models")
    async def elevenlabs_models(request: Request):
        require_admin(request)
        from services.tts import elevenlabs
        try:
            models = await asyncio.to_thread(elevenlabs.list_models, None)
        except elevenlabs.ElevenLabsError as e:
            raise _elevenlabs_error(e)
        return {"models": models, "default_model": elevenlabs.DEFAULT_MODEL}

    @router.post("/clear-cache")
    async def clear_tts_cache(request: Request):
        """Clear TTS cache"""
        # `B540`. The cache is one directory for the whole instance — a clip
        # is keyed by text, provider, model, voice and speed
        # (`TTSService._cache_key`), never by person — so clearing it discards
        # every user's audio at once. Measured 2026-10-02 against the real app
        # with `AUTH_ENABLED=true`: a signed-in non-admin got 200 and the
        # cache was emptied, while the same act on uploads
        # (`POST /api/upload/cleanup`) is `require_admin`. An owner scope is
        # not available instead: nothing records whose clip is whose. The one
        # caller in the product clears it after a change of model, voice or
        # speed has made the old clips unreachable — `saveAndClearCache` in
        # `static/js/settings.js`, which first writes `POST /api/auth/settings`,
        # an admin write. So whoever may change the voice may throw away the
        # clips made with the old one, and nobody else. `B683`: the operator
        # tier's gate, `require_operator` — an admin, or a person an admin let
        # run the instance.
        require_operator(request)
        try:
            tts_service.clear_cache()
            return {"success": True, "message": "Cache cleared"}
        except Exception as e:
            logger.error(f"Failed to clear cache: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    return router
