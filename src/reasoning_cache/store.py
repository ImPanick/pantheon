# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reasoning cache entries, per person and per scope (`ReasoningCacheEntry`).

Every read names both the owner and the scope, so no query here can return one
person's entry to another or one space's entry to the next (Apollo's airgaps:
a space's scope is its own, and nothing is shared in or out). Lookup is a
cosine match over the person's entries in that scope, held in the row as
JSON: a person has tens of entries, not millions, so an index would cost more
than it saves.
"""
from __future__ import annotations

import json
import math
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core.database import ReasoningCacheEntry, ReasoningCacheSeen, utcnow_naive

SHADOW, LIVE, RETIRED = "shadow", "live", "retired"
#: A disagreement resets the run of agreements; this many retire the entry.
DISAGREEMENTS_TO_RETIRE = 2
#: `B2242`. Chat requests seen once and waiting for a repeat, per person and
#: scope; the oldest go first past this.
SEEN_LIMIT = 200


def scope_for(*, space_id: Optional[str] = None, task_id: Optional[str] = None,
              agent_id: Optional[str] = None, apollo: bool = False) -> str:
    """The one scope a run's entries live in: its Apollo space, else its hired
    or summoned agent, else its scheduled task, else the person's ordinary
    chats. Apollo's top layer is a scope of its own. The most specific wins, so an entry built in a space is never
    consulted outside it, and nothing from outside is consulted in it."""
    if space_id:
        return f"space:{space_id}"
    if apollo:
        return "apollo"
    if agent_id:
        return f"agent:{agent_id}"
    if task_id:
        return f"task:{task_id}"
    return "chat"


def _vec(text: str) -> List[float]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return [float(x) for x in value] if isinstance(value, list) else []


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def as_dict(row: ReasoningCacheEntry) -> Dict[str, Any]:
    return {
        "id": row.id, "owner": row.owner, "scope": row.scope,
        "applies_when": row.applies_when, "request": row.request,
        "answer": row.answer,
        "parameters": json.loads(row.parameters or "[]"),
        "code": row.code, "root": row.root,
        "tools": json.loads(row.tools or "[]"),
        "status": row.status, "agreements": row.agreements,
        "disagreements": row.disagreements, "served": row.served,
        "tokens_saved": row.tokens_saved, "source_tokens": row.source_tokens,
        "builder_model": row.builder_model, "embedder": row.embedder,
        "target_model": row.target_model, "retired_why": row.retired_why,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
    }


def add_entry(db, owner: str, scope: str, *, applies_when: str, request: str,
              answer: str, embedding: Sequence[float], parameters: List[Dict[str, Any]],
              code: str, root: str, tools: Sequence[str], source_tokens: int = 0,
              builder_model: Optional[str] = None, embedder: Optional[str] = None,
              target_model: Optional[str] = None) -> str:
    row = ReasoningCacheEntry(
        id=str(uuid.uuid4()), owner=owner, scope=scope,
        applies_when=applies_when[:2000], request=request[:20000], answer=answer[:20000],
        embedding=json.dumps([float(x) for x in embedding]),
        parameters=json.dumps(parameters), code=code, root=root,
        tools=json.dumps(sorted(set(tools))), status=SHADOW,
        source_tokens=int(source_tokens or 0), builder_model=builder_model,
        embedder=embedder, target_model=target_model)
    db.add(row)
    db.commit()
    return row.id


def _owned(db, owner: str, entry_id: str) -> Optional[ReasoningCacheEntry]:
    return (db.query(ReasoningCacheEntry)
            .filter(ReasoningCacheEntry.id == str(entry_id or ""),
                    ReasoningCacheEntry.owner == owner)
            .first())


def best_match(db, owner: str, scope: str, vector: Sequence[float],
               threshold: float, *, embedder: Optional[str] = None,
               reembed: Optional[Callable[[str], Optional[List[float]]]] = None,
               ) -> Optional[Tuple[Dict[str, Any], float]]:
    """The closest entry of this person's in this scope at or above
    `threshold`, with its score, or None. Retired entries are never matched.

    `embedder` names where `vector` came from. An entry embedded by another
    one is re-embedded from its own request with `reembed` and kept that way,
    so swapping the embedding model costs one embedding per entry, once; an
    entry that cannot be re-embedded is skipped rather than compared across
    two vector spaces."""
    rows = (db.query(ReasoningCacheEntry)
            .filter(ReasoningCacheEntry.owner == owner,
                    ReasoningCacheEntry.scope == scope,
                    ReasoningCacheEntry.status != RETIRED)
            .all())
    best: Optional[Tuple[ReasoningCacheEntry, float]] = None
    moved = False
    for row in rows:
        if embedder and row.embedder != embedder:
            fresh = reembed(row.request) if reembed and row.request else None
            if not fresh:
                continue
            row.embedding = json.dumps([float(x) for x in fresh])
            row.embedder = embedder
            moved = True
        score = cosine(vector, _vec(row.embedding))
        if score >= threshold and (best is None or score > best[1]):
            best = (row, score)
    if moved:
        db.commit()
    return (as_dict(best[0]), best[1]) if best else None


def retarget(db, owner: str, entry_id: str, target_model: str) -> Optional[str]:
    """The target model changed since this entry earned its agreements: a Live
    entry goes back to Shadow and counts its agreements again from none, under
    the new model. Returns the entry's status after it."""
    row = _owned(db, owner, entry_id)
    if row is None or row.status == RETIRED:
        return None
    if row.target_model != target_model:
        row.target_model = target_model
        row.agreements = 0
        if row.status == LIVE:
            row.status = SHADOW
        db.commit()
    return row.status


def record_shadow(db, owner: str, entry_id: str, agreed: bool,
                  agreements_to_go_live: int) -> Optional[str]:
    """One shadow comparison. Returns the entry's status after it."""
    row = _owned(db, owner, entry_id)
    if row is None or row.status == RETIRED:
        return None
    if agreed:
        row.agreements = int(row.agreements or 0) + 1
        if row.status == SHADOW and row.agreements >= max(1, int(agreements_to_go_live)):
            row.status = LIVE
    else:
        row.agreements = 0
        row.disagreements = int(row.disagreements or 0) + 1
        if row.status == LIVE:
            row.status = SHADOW
        if row.disagreements >= DISAGREEMENTS_TO_RETIRE:
            row.status = RETIRED
            row.retired_why = "Its answers disagreed with the model's."
    row.last_used_at = utcnow_naive()
    db.commit()
    return row.status


def record_served(db, owner: str, entry_id: str, tokens_saved: int) -> None:
    row = _owned(db, owner, entry_id)
    if row is None:
        return
    row.served = int(row.served or 0) + 1
    row.tokens_saved = int(row.tokens_saved or 0) + max(0, int(tokens_saved or 0))
    row.last_used_at = utcnow_naive()
    db.commit()


def retire(db, owner: str, entry_id: str, why: str) -> bool:
    row = _owned(db, owner, entry_id)
    if row is None:
        return False
    row.status = RETIRED
    row.retired_why = why[:500]
    db.commit()
    return True



def note_request(db, owner: str, scope: str, request: str, vector: Sequence[float],
                 embedder: Optional[str], threshold: float) -> bool:
    """`B2242`. Whether this chat request repeats one seen before in this
    scope, which makes it worth building from. A repeat takes its earlier
    sighting off the list; a first sighting goes on it. A request close to an
    entry the cache retired is neither: that kind of request has already
    shown the cache cannot answer it, so it is not learned again.

    Sightings from another embedder are dropped rather than compared, the way
    `best_match` never compares across two vector spaces."""
    retired = (db.query(ReasoningCacheEntry)
               .filter(ReasoningCacheEntry.owner == owner,
                       ReasoningCacheEntry.scope == scope,
                       ReasoningCacheEntry.status == RETIRED)
               .all())
    for row in retired:
        if row.embedder == embedder and cosine(vector, _vec(row.embedding)) >= threshold:
            return False
    seen = (db.query(ReasoningCacheSeen)
            .filter(ReasoningCacheSeen.owner == owner, ReasoningCacheSeen.scope == scope)
            .order_by(ReasoningCacheSeen.created_at.desc())
            .all())
    for row in seen:
        if row.embedder != embedder:
            db.delete(row)
            continue
        if cosine(vector, _vec(row.embedding)) >= threshold:
            db.delete(row)
            db.commit()
            return True
    kept = [row for row in seen if row.embedder == embedder]
    for row in kept[SEEN_LIMIT - 1:]:
        db.delete(row)
    db.add(ReasoningCacheSeen(id=str(uuid.uuid4()), owner=owner, scope=scope,
                              request=request[:4000],
                              embedding=json.dumps([float(x) for x in vector]),
                              embedder=embedder, created_at=utcnow_naive()))
    db.commit()
    return False


def scope_label(scope: str) -> str:
    """What a scope is, in words, for the Cache page."""
    kind, _, ident = (scope or "").partition(":")
    return {"space": "An Apollo space", "apollo": "Apollo",
            "agent": "An agent's runs", "task": "A scheduled task",
            "chat": "Your chats"}.get(kind, scope or "Your chats")


def entries_for(db, owner: str) -> List[Dict[str, Any]]:
    """`B2242`. Every entry of this person's, newest first, for the Cache
    page: what each answers and how it has done, never its code or its
    vectors."""
    rows = (db.query(ReasoningCacheEntry)
            .filter(ReasoningCacheEntry.owner == owner)
            .order_by(ReasoningCacheEntry.created_at.desc())
            .all())
    keep = ("id", "scope", "applies_when", "request", "status", "agreements",
            "disagreements", "served", "tokens_saved", "target_model",
            "retired_why", "created_at", "last_used_at")
    out = []
    for row in rows:
        item = {k: v for k, v in as_dict(row).items() if k in keep}
        item["scope_label"] = scope_label(row.scope)
        item["parameters"] = [str(p.get("name") or "") for p in
                              json.loads(row.parameters or "[]") if isinstance(p, dict)]
        out.append(item)
    return out


def forget(db, owner: str, entry_id: str) -> bool:
    """`B2242`. Delete one of this person's entries outright (the Cache
    page's Forget). Someone else's entry, or none, is False."""
    row = _owned(db, owner, entry_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True
