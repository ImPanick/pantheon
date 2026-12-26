# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2242`: the Cache page, a person's own reasoning cache.

    GET    /api/reasoning-cache                what the cache is doing for you,
                                               and every entry it keeps
    DELETE /api/reasoning-cache/entries/{id}   forget one entry

Entries are one person's (`src/reasoning_cache/store.py`): every read and the
delete name the person asking, so nobody sees or forgets anyone else's. The
page never shows an entry's code or vectors, only what it answers and how it
has done. A person's own cookie session reads it; an API token does not
(`require_user`). The mode itself is the `reasoning_cache` preference
(`PUT /api/prefs/reasoning_cache`).
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from core.database import SessionLocal
from src.auth_helpers import require_user
from src.reasoning_cache import roles, store


def summary(owner: str) -> Dict[str, Any]:
    """The page's whole read: the chosen mode, what it means right now, and
    the entries with their totals."""
    chosen = roles.mode_for(owner)
    acting = roles.effective_mode(owner)
    if chosen == "auto":
        why = ("Learning and checking by itself: every model the cache uses is local, so it "
               "costs nothing. The model answers every turn until you choose Live."
               if acting == "shadow" else
               "Waiting: a model the cache uses is billed, so it stays out of your runs "
               "until you choose Shadow or Live.")
    else:
        why = {"off": "Off: nothing is learned or answered.",
               "shadow": "Shadow: learning and checking, never answering.",
               "live": "Live: answering from entries that earned it."}.get(chosen, "")
    db = SessionLocal()
    try:
        entries = store.entries_for(db, owner)
    finally:
        db.close()
    return {
        "mode": chosen, "acting": acting, "why": why,
        "agreements_needed": roles.agreements_needed(),
        "entries": entries,
        "totals": {
            "entries": len(entries),
            "live": sum(1 for e in entries if e["status"] == store.LIVE),
            "served": sum(int(e.get("served") or 0) for e in entries),
            "tokens_saved": sum(int(e.get("tokens_saved") or 0) for e in entries),
        },
    }


def setup_reasoning_cache_routes() -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/reasoning-cache")
    async def read_cache(user: str = Depends(require_user)):
        return await asyncio.to_thread(summary, user)

    @router.delete("/reasoning-cache/entries/{entry_id}")
    async def forget_entry(entry_id: str, user: str = Depends(require_user)):
        def _forget() -> bool:
            db = SessionLocal()
            try:
                return store.forget(db, user, entry_id)
            finally:
                db.close()
        if not await asyncio.to_thread(_forget):
            raise HTTPException(404, "No such entry of yours.")
        return {"ok": True}

    return router
