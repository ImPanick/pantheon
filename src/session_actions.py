# SPDX-License-Identifier: AGPL-3.0-or-later
"""
session_actions.py

Reusable session actions that can be called from both REST routes
and the task scheduler / builtin actions system.
"""

from src.owner_ids import owned as _owned  # `B2551`: account id first
import json
import logging
import re
from datetime import timedelta, timezone
from src.utc_clock import utcnow_naive  # `B2173`: the one clock

logger = logging.getLogger(__name__)

# Names that indicate a throwaway/test session
_THROWAWAY_NAMES = {
    "test", "testing", "asdf", "asd", "hello", "hi", "hey",
    "yo", "sup", "hola", "hii", "hiii", "heyo",
    "foo", "bar", "baz", "tmp", "temp", "scratch", "untitled",
    "delete", "remove", "junk", "trash", "xxx",
    "abc", "qwerty", "blah", "stuff", "whatever", "idk",
    "ok", "lol", "bruh", "hmm", "hm", "meh",
}
_THROWAWAY_MAX_MESSAGES = 4
_FRESH_EMPTY_SESSION_GRACE = timedelta(minutes=10)
_FRESH_SESSION_GRACE = _FRESH_EMPTY_SESSION_GRACE


def _chats(n: int) -> str:
    """`P23-05`: the result line a person reads in Tasks › Activity says chats, counted right."""
    return f"{n} chat" if n == 1 else f"{n} chats"

def _as_naive_utc(value):
    if value is None:
        return None
    if getattr(value, "tzinfo", None) is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def is_session_recently_active(row, now=None, grace=_FRESH_SESSION_GRACE) -> bool:
    """Return True while a new or active session is too fresh to auto-delete."""
    now = _as_naive_utc(now) or utcnow_naive()
    for attr in ("last_message_at", "last_accessed", "updated_at", "created_at"):
        value = _as_naive_utc(getattr(row, attr, None))
        if not value:
            continue
        if value >= now:
            return True
        if now - value <= grace:
            return True
    return False


async def run_auto_sort(owner: str, skip_llm: bool = False, delete_throwaway: bool = True) -> str:
    """Run session cleanup + (optional) AI folder sort for the given owner.

    Args:
        owner: user whose sessions to process
        skip_llm: when True, do only Phase 1 (delete empty/throwaway sessions);
            skip Phase 2 (AI folder assignment). Used by the built-in daily
            background sweep so it never burns LLM tokens.
        delete_throwaway: when False, only empty/incognito sessions are deleted.

    Returns a human-readable summary of what was done.
    """
    from core.database import SessionLocal, Session as DbSession, ChatMessage as DbMsg
    from src import nobody_mode
    from src.llm_core import llm_call_async
    from src.task_endpoint import resolve_task_endpoint

    db = SessionLocal()
    try:
        # ── Phase 1: Delete empty/throwaway sessions ──
        deleted_empty = 0
        deleted_throwaway = 0

        rows = db.query(DbSession).filter(
            DbSession.archived == False,
            *([_owned(DbSession, owner)] if owner else []),
        ).all()

        cleanup_now = utcnow_naive()
        for row in rows:
            if getattr(row, 'is_important', False):
                continue
            created_at = _as_naive_utc(row.created_at or row.updated_at) or utcnow_naive()
            is_fresh = (utcnow_naive() - created_at) < _FRESH_EMPTY_SESSION_GRACE
            # `B2097`. A Nobody chat goes whole, by either of its names — the
            # browser has called it *Nobody* since the rename, and this read
            # only *Incognito*, so a Nobody chat waited for the empty-chat rule.
            # One still in use is left to its own end (the browser deletes it).
            if nobody_mode.is_nobody_session_name(row.name):
                if is_fresh or is_session_recently_active(row, now=cleanup_now):
                    continue
                deleted_throwaway += 1
                nobody_mode.forget_session(db, row.id)
                db.delete(row)
                continue
            if is_session_recently_active(row, now=cleanup_now):
                continue
            # `B2427`. An air-gapped chat's messages are in its compartment, out
            # of this count's reach: it is never taken for empty or trivial
            # here. Its labels' retention purge is what ends it.
            if getattr(row, "compartment", None):
                continue

            msg_count = db.query(DbMsg.id).filter(
                DbMsg.session_id == row.id
            ).limit(_THROWAWAY_MAX_MESSAGES + 1).count()
            should_delete = False

            if msg_count == 0:
                if is_fresh:
                    continue
                should_delete = True
                deleted_empty += 1
            elif delete_throwaway and msg_count <= _THROWAWAY_MAX_MESSAGES:
                # `B1781`: a chat the model answered is never a throwaway, so
                # the short-prompt and short-text rules below never reach one.
                assistant_count = db.query(DbMsg.id).filter(
                    DbMsg.session_id == row.id, DbMsg.role == "assistant"
                ).limit(1).count()
                if assistant_count > 0:
                    continue
                name = (row.name or "").strip().lower()
                first_msg = db.query(DbMsg.content).filter(
                    DbMsg.session_id == row.id, DbMsg.role == "user"
                ).order_by(DbMsg.timestamp).first()
                first_text = (first_msg[0] or "").strip().lower() if first_msg else ""

                if name in _THROWAWAY_NAMES or first_text in _THROWAWAY_NAMES:
                    should_delete = True
                    deleted_throwaway += 1
                elif msg_count == 1 and assistant_count == 0:
                    should_delete = True
                    deleted_throwaway += 1
                elif msg_count <= 4 and first_text and len(first_text.split()) <= 8 and len(first_text) <= 80:
                    # Short trivial chats — e.g. "write hi to a friend" → "Hi!"
                    should_delete = True
                    deleted_throwaway += 1
                else:
                    # Aggressive: total message text under 250 chars combined = trivial
                    msg_rows = db.query(DbMsg.content).filter(
                        DbMsg.session_id == row.id
                    ).all()
                    total_chars = sum(len(m[0] or "") for m in msg_rows)
                    if total_chars <= 250:
                        should_delete = True
                        deleted_throwaway += 1

            if should_delete:
                db.delete(row)

        if deleted_empty or deleted_throwaway:
            db.commit()
            logger.info(f"Auto-sort: deleted {deleted_empty} empty + {deleted_throwaway} throwaway sessions")

        # ── Phase 2: AI folder assignment ──
        remaining = db.query(DbSession).filter(
            DbSession.archived == False,
            *([_owned(DbSession, owner)] if owner else []),
        ).all()

        session_list = []
        for row in remaining:
            if nobody_mode.is_nobody_session_name(row.name):   # `B2097`
                continue
            session_list.append({
                "id": row.id,
                "name": row.name or "(unnamed)",
                "current_folder": row.folder,
            })

        if len(session_list) < 2:
            return f"Cleaned {_chats(deleted_empty + deleted_throwaway)}. Too few left to sort."

        # Background built-in sweep skips folder-sort to stay pure infra.
        if skip_llm:
            return f"Cleaned {_chats(deleted_empty + deleted_throwaway)}. Folders not sorted."

        url, model, headers = resolve_task_endpoint(owner=owner or None)
        if not url:
            return f"Cleaned {_chats(deleted_empty + deleted_throwaway)}. No model to sort them with."

        names_text = "\n".join(f'  "{s["id"][:8]}": "{s["name"]}"' for s in session_list)
        prompt = (
            "You are a session organizer. Group these chat sessions into folders by topic.\n\n"
            "Rules:\n"
            "- Be aggressive about grouping — put EVERY session in a folder\n"
            "- Use short folder names (2-4 words max)\n"
            "- Use the 8-char ID prefixes exactly as given\n"
            "- Output ONLY raw JSON, no markdown fences, no explanation\n\n"
            "Required JSON format:\n"
            '{"folders": {"Folder Name": ["id_prefix1", "id_prefix2"], "Other Folder": ["id_prefix3"]}}\n\n'
            f"Sessions (id_prefix: name):\n{{\n{names_text}\n}}"
        )

        try:
            # 16384 (was 4096): large folder JSON + reasoning-model thinking
            # overflowed 4096 and truncated the JSON, so it never parsed.
            raw = await llm_call_async(url, model, [{"role": "user", "content": prompt}],
                                       temperature=0.3, max_tokens=16384, headers=headers, timeout=120)
        except Exception as e:
            logger.warning(f"Auto-sort LLM call failed: {e}")
            return f"Cleaned {_chats(deleted_empty + deleted_throwaway)}. Folders not sorted: the model did not answer."

        # Parse JSON from response
        text = raw.strip()
        result = None
        try:
            result = json.loads(text)
        except json.JSONDecodeError:
            pass
        if result is None:
            # Possessive `\s*+` (`B1917`): an opening fence and a run of spaces
            # with no closing fence was read once per space.
            fence_match = re.search(r'```(?:json)?\s*+\n?([\s\S]*?)```', text)
            if fence_match:
                try:
                    result = json.loads(fence_match.group(1).strip())
                except json.JSONDecodeError:
                    pass
        if result is None:
            brace_start = text.find('{')
            brace_end = text.rfind('}')
            if brace_start >= 0 and brace_end > brace_start:
                try:
                    result = json.loads(text[brace_start:brace_end + 1])
                except json.JSONDecodeError:
                    pass
        if result is None:
            return f"Cleaned {_chats(deleted_empty + deleted_throwaway)}. Folders not sorted: the model's answer could not be read."

        folders = result.get("folders", {})
        if not folders:
            return f"Cleaned {_chats(deleted_empty + deleted_throwaway)}. The model suggested no folders."

        # Apply assignments
        id_prefix_map = {s["id"][:8]: s["id"] for s in session_list}
        updated = 0
        for folder_name, ids in folders.items():
            for sid_or_prefix in ids:
                full_id = None
                if sid_or_prefix in id_prefix_map.values():
                    full_id = sid_or_prefix
                else:
                    prefix = sid_or_prefix.rstrip(".").rstrip(" ")
                    if prefix in id_prefix_map:
                        full_id = id_prefix_map[prefix]
                    else:
                        for p, fid in id_prefix_map.items():
                            if fid.startswith(prefix) or prefix.startswith(p):
                                full_id = fid
                                break
                if full_id:
                    db_sess = db.query(DbSession).filter(DbSession.id == full_id).first()
                    if db_sess:
                        db_sess.folder = folder_name
                        db_sess.updated_at = utcnow_naive()
                        updated += 1
        db.commit()

        folder_summary = ", ".join(f"{k} ({len(v)})" for k, v in folders.items())
        return f"Deleted {deleted_empty} empty + {deleted_throwaway} throwaway. Sorted {_chats(updated)} into: {folder_summary}"

    finally:
        db.close()
