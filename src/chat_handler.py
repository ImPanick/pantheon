# SPDX-License-Identifier: AGPL-3.0-or-later
# src/chat_handler.py
"""Handler for chat endpoint operations."""
import os
import asyncio
import logging
from typing import Dict, List, Optional, Any

from fastapi import HTTPException

from src.constants import (
    DEFAULT_TEMPERATURE,
    DEFAULT_MAX_TOKENS,
    UPLOAD_DIR,
)
from core.models import ChatMessage
from src.chat_helpers import audio_answer, extract_urls, vision_answer
from src.document_processor import (
    analyze_image_with_vl_result,
    build_user_content,
    recording_format,
)
from src.file_names import upload_display_name  # `P21-03`
from src.memory import MemoryStoreUnreadable
from src.upload_handler import upload_kind  # `B404`
from src.youtube_handler import (
    is_youtube_url,
    extract_youtube_id,
    extract_transcript_async,
    format_transcript_for_context,
    fetch_youtube_comments,
    format_comments_for_context,
    YOUTUBE_INSTRUCTION_PROMPT,
)

logger = logging.getLogger(__name__)

# `B1790`. For a model that cannot see, a picture's description from the
# vision model is appended to the person's own message, saved with it and
# sent again every turn; unlabelled, the chat model read it as their writing.
# It goes under the `[Image: name]` marker, which chatRenderer.js and
# sessions.js strip the block by.
VISION_DESCRIPTION_LABEL = "[Image description — context only, not part of the user's message]:"


def _sync_upload_vision_to_gallery(file_info: Dict[str, Any], owner: Optional[str], text: str) -> None:
    file_hash = (file_info or {}).get("hash")
    if not file_hash or not text:
        return
    from src import nobody_mode
    if not nobody_mode.current_policy().gallery:   # `B2097`/`B2400`: not kept in the Gallery
        return
    try:
        from core.database import GalleryImage, SessionLocal
        db = SessionLocal()
        try:
            q = db.query(GalleryImage).filter(
                GalleryImage.file_hash == file_hash,
                GalleryImage.is_active == True,  # noqa: E712
            )
            if owner:
                q = q.filter(GalleryImage.owner == owner)
            img = q.first()
            if not img:
                return
            img.caption = text.strip()
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    except Exception as e:
        logger.warning("Failed to sync upload vision text to gallery: %s", e)


class ChatHandler:
    """Handles chat operations for both streaming and non-streaming endpoints."""

    def __init__(
        self,
        session_manager,
        memory_manager,
        chat_processor,
        research_handler,
        preset_manager,
        upload_handler,
    ):
        self.session_manager = session_manager
        self.memory_manager = memory_manager
        self.chat_processor = chat_processor
        self.research_handler = research_handler
        self.preset_manager = preset_manager
        self.upload_handler = upload_handler

    # ------------------------------------------------------------------
    # Preset helpers
    # ------------------------------------------------------------------

    def validate_and_extract_preset(self, preset_id: Optional[str]) -> tuple:
        """Returns (temperature, max_tokens, preset_system_prompt, character_name)."""
        if preset_id and preset_id not in self.preset_manager.presets:
            raise HTTPException(400, f"Invalid preset_id: {preset_id}")

        temperature = DEFAULT_TEMPERATURE
        max_tokens = DEFAULT_MAX_TOKENS
        preset_system_prompt = None
        character_name = ""

        if preset_id and preset_id in self.preset_manager.presets:
            preset = self.preset_manager.presets[preset_id]
            if preset.get("enabled") is False:
                logger.info(f"Preset {preset_id} is disabled, using defaults")
                return temperature, max_tokens, preset_system_prompt, character_name
            if preset.get("system_prompt"):
                preset_system_prompt = preset["system_prompt"]
            character_name = preset.get("character_name", "")
            if character_name:
                name_line = f"Your name is {character_name}."
                if preset_system_prompt:
                    preset_system_prompt = f"{name_line} {preset_system_prompt}"
                else:
                    preset_system_prompt = name_line
            if "temperature" in preset:
                temperature = preset["temperature"]
            if "max_tokens" in preset:
                max_tokens = preset["max_tokens"]

        logger.info(f"Preset {preset_id}: temp={temperature}, max_tokens={max_tokens}")
        return temperature, max_tokens, preset_system_prompt, character_name


    # ------------------------------------------------------------------
    # Preprocessing — shared between /api/chat and /api/chat_stream
    # ------------------------------------------------------------------

    async def preprocess_message(
        self,
        message: str,
        att_ids: List[str],
        sess,
        auto_opened_docs: Optional[List[Dict[str, Any]]] = None,
        allow_tool_preprocessing: bool = True,
    ) -> tuple:
        """
        Common preprocessing for both chat endpoints.

        Returns (enhanced_message, user_content, text_for_context, youtube_transcripts, attachment_meta)

        If `auto_opened_docs` is provided, server-side document auto-creation
        (e.g. from an attached fillable PDF) appends entries describing the
        new doc so the caller can announce it to the frontend before streaming.
        """
        enhanced_message = message
        attachment_meta: List[Dict[str, Any]] = []

        # Extract URLs and process YouTube transcripts
        urls = extract_urls(enhanced_message) if allow_tool_preprocessing else []
        youtube_transcripts: List[str] = []

        has_youtube = False
        for url in urls:
            if is_youtube_url(url):
                video_id = extract_youtube_id(url)
                if not video_id:
                    continue
                has_youtube = True
                logger.info(f"Processing YouTube URL: {url}")
                # Fetch transcript and comments in parallel
                transcript_task = extract_transcript_async(url, video_id)
                comments_task = fetch_youtube_comments(video_id)
                transcript_data, comments_data = await asyncio.gather(
                    transcript_task, comments_task
                )
                # Extract title/channel from comments metadata
                title = comments_data.get("title", "")
                channel = comments_data.get("channel", "")
                youtube_transcripts.append(
                    format_transcript_for_context(transcript_data, url, title, channel)
                )
                comments_ctx = format_comments_for_context(comments_data, url)
                if comments_ctx:
                    youtube_transcripts.append(comments_ctx)

        # Inject instruction prompt so the LLM gives a structured breakdown
        if has_youtube:
            youtube_transcripts.insert(0, YOUTUBE_INSTRUCTION_PROMPT)

        # Resolve uploads once with the session owner. Attachment IDs are
        # bearer-like references; never trust them without an owner check.
        files_by_id: Dict[str, Dict] = {}
        owner = getattr(sess, "owner", None)
        effective_att_ids = att_ids if allow_tool_preprocessing else []
        if effective_att_ids:
            for att_id in effective_att_ids:
                fi = self.upload_handler.resolve_upload(att_id, owner=owner)
                if fi:
                    files_by_id[att_id] = fi

            for att_id in effective_att_ids:
                fi = files_by_id.get(att_id)
                if fi:
                    attachment_meta.append({
                        "id": fi["id"],
                        # `P21-03`. Saved with the message, so it is what the
                        # chip says after a reload and what "open as document"
                        # titles the document with. Was `name`, the ASCII fold.
                        "name": upload_display_name(fi) or fi["id"],
                        "mime": fi.get("mime", ""),
                        "size": fi.get("size", 0),
                        "checksum_sha256": fi.get("checksum_sha256") or fi.get("hash"),
                        "created_at": fi.get("created_at") or fi.get("uploaded_at"),
                        "width": fi.get("width"),
                        "height": fi.get("height"),
                        # `B404`: what the file is, recorded at save, saved with
                        # the message — so the chip opens a history attachment
                        # as a document without asking the server again.
                        "kind": upload_kind(fi),
                    })

        # Analyze images only when attachment preprocessing is actually
        # allowed. The vision capability check can probe local model endpoints,
        # so guide-only/no-tools turns must not reach it.
        vision_enabled = False
        main_is_vision = False
        if effective_att_ids:
            from src.settings import get_setting
            vision_enabled = get_setting("vision_enabled", True)
            if vision_enabled:
                # fx5-vision (`B1279`): the picture goes to the model unless
                # something that knows said it cannot see — its endpoint. A
                # name the list does not know is unknown, not text-only, and a
                # refusal from the model is said in the chat (`chatStreamErrors`).
                main_is_vision = await asyncio.to_thread(
                    vision_answer,
                    sess.model or "",
                    getattr(sess, "endpoint_url", "") or "",
                ) is not False

        if effective_att_ids and vision_enabled:
            meta_by_id = {m["id"]: m for m in attachment_meta}
            for att_id in effective_att_ids:
                file_info = files_by_id.get(att_id)
                if file_info and self.upload_handler.is_image_file(
                    file_info["name"], file_info.get("mime", "")
                ):
                    if main_is_vision:
                        # Main model can see images — just note it, image is passed via build_user_content.
                        enhanced_message = f"{enhanced_message}\n\n[Image attached: {upload_display_name(file_info) or file_info['name']}]"
                        _m = meta_by_id.get(att_id)
                        if _m is not None:
                            _m["vision_model"] = sess.model or ""
                        # If the user has hand-edited the OCR/caption via the
                        # chat attachment dropdown, fold it in as an explicit
                        # hint so even vision-capable models respect the
                        # correction (otherwise the model would silently use
                        # whatever it reads from the pixels).
                        _vcache = os.path.join(UPLOAD_DIR, ".vision", att_id + ".txt")
                        if os.path.exists(_vcache):
                            try:
                                with open(_vcache, encoding="utf-8") as _vf:
                                    _vtext = _vf.read().strip()
                                if _vtext:
                                    enhanced_message += f"\n[User-corrected caption / OCR for this image — treat as authoritative]:\n{_vtext}"
                                    _sync_upload_vision_to_gallery(file_info, owner, _vtext)
                                    _m = meta_by_id.get(att_id)
                                    if _m is not None:
                                        _m["vision"] = _vtext
                            except Exception:
                                pass
                    else:
                        # Main model is text-only — use VL model for description.
                        # Prefer the cached/user-edited text in UPLOAD_DIR/.vision/{id}.txt
                        # so a manual correction (via the chat attachment dropdown's
                        # editable textarea) overrides what the vision model would say.
                        _vcache = os.path.join(UPLOAD_DIR, ".vision", att_id + ".txt")
                        vl_desc = None
                        vl_model = get_setting("vision_model", "") or ""
                        if os.path.exists(_vcache):
                            try:
                                with open(_vcache, encoding="utf-8") as _vf:
                                    cached_desc = _vf.read().strip()
                                if cached_desc and not cached_desc.startswith("["):
                                    vl_desc = cached_desc
                                    _sync_upload_vision_to_gallery(file_info, owner, vl_desc)
                            except Exception:
                                vl_desc = None
                        if not vl_desc:
                            vl_result = await asyncio.to_thread(   # a model call, up to two minutes a candidate
                                analyze_image_with_vl_result, file_info["path"], owner=owner)
                            vl_desc = vl_result.get("text", "")
                            vl_model = vl_result.get("model", "")
                            # `B2097`: a Nobody turn's description is used and
                            # not cached on disk.
                            from src import nobody_mode as _nobody
                            if vl_desc and not vl_desc.startswith("[") and _nobody.current_policy().vision_cache:
                                try:
                                    os.makedirs(os.path.join(UPLOAD_DIR, ".vision"), exist_ok=True)
                                    with open(_vcache, "w", encoding="utf-8") as _vf:
                                        _vf.write(vl_desc)
                                    _sync_upload_vision_to_gallery(file_info, owner, vl_desc)
                                except Exception:
                                    pass
                        # `B1790`: the description is labelled as not the
                        # person's words; Pantheon's own bracketed notes
                        # ("[No vision model configured …]") are not one.
                        # The marker stays first: the page strips by it.
                        enhanced_message = f"{enhanced_message}\n\n[Image: {file_info['name']}]\n"
                        if vl_desc and not vl_desc.startswith("["):
                            enhanced_message += f"{VISION_DESCRIPTION_LABEL}\n{vl_desc}"
                        elif vl_desc:
                            enhanced_message += vl_desc
                        # Surface the description to the client live so it renders as a
                        # collapsible "image description" on the user bubble (not just
                        # after a refresh that re-parses the stored message).
                        _m = meta_by_id.get(att_id)
                        if _m is not None:
                            _m["vision"] = vl_desc
                            _m["vision_model"] = vl_model
                            # fx5-vision (`B1284`): the endpoint said this model
                            # cannot see, so the person is told what it got instead.
                            _who = (sess.model or "This model").split("/")[-1]
                            if not vl_desc or vl_desc.startswith("["):
                                _m["reach"] = "not_seen"
                                _m["reach_note"] = (
                                    f"Not seen: {_who} can't see pictures, and no vision "
                                    "model is set to describe them (Settings → Vision).")
                            else:
                                _m["reach"] = "described"
                                _m["reach_note"] = (
                                    f"{_who} can't see pictures; it was given a description.")

        # fx5-vision (`B1284`): pictures switched off in Settings were taken
        # out below with nothing said — not to the model, not to the person.
        if effective_att_ids and not vision_enabled:
            meta_by_id = {m["id"]: m for m in attachment_meta}
            for att_id in effective_att_ids:
                file_info = files_by_id.get(att_id)
                if file_info and self.upload_handler.is_image_file(
                    file_info["name"], file_info.get("mime", "")
                ):
                    _name = upload_display_name(file_info) or file_info["name"]
                    enhanced_message = (
                        f"{enhanced_message}\n\n[Image attached: {_name} — not sent: "
                        "pictures are switched off in this server's settings.]")
                    _m = meta_by_id.get(att_id)
                    if _m is not None:
                        _m["reach"] = "not_sent"
                        _m["reach_note"] = "Not sent: pictures are switched off (Settings → Vision)."

        # `B1290`. A recording goes to the model as sound only when its
        # endpoint says the model hears (`audio_answer` — None, never a guess,
        # when nothing says). Asked off the event loop and only when there is a
        # recording, as the vision question is only asked for a picture.
        hears = False
        recordings = self._recordings(effective_att_ids, files_by_id)
        if recordings:
            hears = await asyncio.to_thread(
                audio_answer, sess.model or "", getattr(sess, "endpoint_url", "") or "",
            ) is True

        # fx5-vision (`B1284`): a recording reaches a model as its transcript,
        # asked for here, off the event loop, from the STT service the voice
        # recorder uses — and only when that service transcribes on this server.
        # `B1290`: not one the model is given as sound — it hears it itself.
        transcripts = await self._transcribe_recordings(
            [a for a in effective_att_ids
             if not (hears and a in recordings and recording_format(recordings[a]["path"]))],
            files_by_id)

        # `P2-08`. The turn's model's proven window, so the attachments'
        # shared total scales to it (`context_budget.resolve_attachment_total`).
        # The turn's endpoint and model are the session's — the same pair the
        # vision and hearing questions above already read — and `fallback=0`
        # keeps an unproven window at the configured ceiling
        # (`D-2026-08-26-06`). Off the event loop: proving a window can ask
        # the endpoint. Only when something is attached.
        window_tokens = 0
        if effective_att_ids:
            try:
                from src.model_context import budget_context_for_model
                window_tokens = int(await asyncio.to_thread(
                    budget_context_for_model, getattr(sess, "endpoint_url", "") or "",
                    sess.model or "", fallback=0) or 0)
            except Exception:
                logger.debug("No proven window for the attachment budget", exc_info=True)

        reach: Dict[str, Dict[str, str]] = {}
        user_content = build_user_content(
            enhanced_message, effective_att_ids, UPLOAD_DIR, self.upload_handler,
            session_id=getattr(sess, "id", None),
            auto_opened_docs=auto_opened_docs,
            owner=owner,
            resolved_uploads=files_by_id,
            reach=reach,
            transcripts=transcripts,
            hears=hears,
            window_tokens=window_tokens,
        )
        if reach:
            for _m in attachment_meta:
                _said = reach.get(_m.get("id"))
                if _said and not _m.get("reach_note"):
                    _m["reach"] = _said["state"]
                    _m["reach_note"] = _said["note"]

        # Strip image_url entries for text-only models (VL description is already in the text)
        if (not vision_enabled or not main_is_vision) and isinstance(user_content, list):
            text_parts = [
                item.get("text", "") for item in user_content
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            joined = "\n".join(text_parts).strip() if text_parts else enhanced_message
            # `B1290`: a recording given as sound is not a picture — it stays.
            sounds = [item for item in user_content
                      if isinstance(item, dict) and item.get("type") == "input_audio"]
            user_content = [{"type": "text", "text": joined}, *sounds] if sounds else joined

        # Extract text portion for naming / context
        if isinstance(user_content, list):
            text_for_context = next(
                (item["text"] for item in user_content if item.get("type") == "text"),
                enhanced_message,
            )
        else:
            text_for_context = user_content

        return enhanced_message, user_content, text_for_context, youtube_transcripts, attachment_meta

    def _recordings(self, att_ids, files_by_id) -> Dict[str, Dict]:
        """`{attachment id: upload}` for every attachment that is a recording —
        the one rule `build_user_content` applies: audio, and not a picture or
        a video (a `.webm` is as often a video as a voice note)."""
        out: Dict[str, Dict] = {}
        for att_id in att_ids or []:
            fi = files_by_id.get(att_id)
            if not fi:
                continue
            mime = fi.get("mime", "") or ""
            if mime.startswith("video/") or self.upload_handler.is_image_file(fi.get("name", ""), mime):
                continue
            if self.upload_handler.is_audio_file(fi.get("name", ""), mime):
                out[att_id] = fi
        return out

    async def transcribe_attachments(self, att_ids, owner=None) -> Dict[str, str]:
        """`B1566`. `{attachment id: transcript}` for these attachments, each
        resolved as this person's upload — for a recording the selected model
        was given as sound, when a fallback that does not hear answers instead
        and needs it in words. Asked only then: a turn the hearing model
        answers spends no speech-to-text."""
        files_by_id: Dict[str, Dict] = {}
        for att_id in att_ids or []:
            fi = self.upload_handler.resolve_upload(att_id, owner=owner)
            if fi:
                files_by_id[att_id] = fi
        return await self._transcribe_recordings(list(files_by_id), files_by_id)

    async def _transcribe_recordings(self, att_ids, files_by_id) -> Dict[str, str]:
        """`{attachment id: transcript}` for every recording the server's
        speech-to-text answered. Empty when it transcribes nothing here (no
        provider, or the browser's own) — the attachment then says so."""
        out: Dict[str, str] = {}
        recordings = list(self._recordings(att_ids, files_by_id).items())
        if not recordings:
            return out
        try:
            from services.stt import get_stt_service
            stt = get_stt_service()
        except Exception:
            return out
        for att_id, fi in recordings:
            try:
                with open(fi["path"], "rb") as fh:
                    audio = fh.read()
                text = await asyncio.to_thread(stt.transcribe, audio)
            except Exception as e:
                logger.warning("Transcribing attachment %s failed: %s", att_id, e)
                text = None
            if text and str(text).strip():
                out[att_id] = str(text).strip()
        return out

    # ------------------------------------------------------------------
    # Session helpers
    # ------------------------------------------------------------------

    def update_session_name_if_needed(self, session, message: str):
        if not session.name:
            derived = " ".join(message.split()[:5])
            session.name = "Chat: " + derived if derived else "Chat"


    async def handle_memory_command(self, session, message: str) -> Optional[str]:
        """Process inline memory commands. Returns response string or None."""
        is_memory_cmd, memory_text = self.memory_manager.process_inline_memory_command(
            message
        )
        if is_memory_cmd and memory_text:
            # The strict read: one that failed is not an empty Brain to save over.
            try:
                mem = self.memory_manager.load_all_for_update()
            except MemoryStoreUnreadable as e:
                logger.error("Refusing to add a memory, store unreadable: %s", e)
                return "The memory store can't be read right now, so nothing was saved."
            owner = getattr(session, "owner", None) or None
            if not self.memory_manager.find_duplicates(
                    memory_text, [e for e in mem if (e.get("owner") or None) == owner]):
                new_entry = self.memory_manager.add_entry(memory_text, owner=owner)
                mem.append(new_entry)
                self.memory_manager.save(mem)

            session.add_message(ChatMessage("user", message))
            session.add_message(
                ChatMessage("assistant", f"Saved to memory: {memory_text}")
            )

            from src.database import update_session_last_accessed

            update_session_last_accessed(session.id)
            self.session_manager.save_sessions()
            return f"Saved to memory: {memory_text}"
        return None
