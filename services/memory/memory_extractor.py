# SPDX-License-Identifier: AGPL-3.0-or-later
"""
memory_extractor.py

Background auto-extraction of facts from chat conversations.
After each LLM response, this module sends the last few messages to the LLM
asking it to extract memorable facts, then stores them in both memory.json
and the FAISS vector index.

Periodically audits all memories via LLM to consolidate duplicates,
rewrite vague entries, and remove junk.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from typing import Optional

from src.memory import (
    ARCHIVE_AFTER_DAYS,
    MemoryManager,
    MemoryStoreUnreadable,
    due_for_archive,
    new_provenance,
    normalise_confidence,
)
from src.memory_edges import (
    EDGE_CONTRADICTS,
    EDGE_SUPERSEDES,
    STATUS_COMMITTED,
    STATUS_PROPOSED,
    attach as attach_edge,
    is_committed,
    live as live_memories,
)
# `P13-01`. The floor is **imported, not copied.** `skill_extractor` has scored
# every extracted skill 0..1 and dropped anything under this number since long
# before the Brain had a confidence concept at all, and the row asks for "the
# same shape, the same tuning surface, one fewer concept to learn". A second
# constant here would be a second tuning surface that drifts from the first the
# day somebody moves one of them (`Law 14`), so moving the skill floor moves
# the memory floor, on purpose.
from services.memory.skill_extractor import MIN_CONFIDENCE

logger = logging.getLogger(__name__)

# What the extractor assumes when the model returns no `confidence` at all.
# `skill_extractor` uses the same number for the same reason: a model that did
# not answer the question has not expressed doubt, and defaulting below the
# floor would silently discard every fact from a model too small to follow the
# schema.
DEFAULT_CONFIDENCE = 0.7

# `_fallback_memory_candidates` is not a model. It is a handful of regexes over
# the user's own sentence — "my name is X" — so the floor, which exists to drop
# a *model's* uncertainty, has nothing to act on. Recorded high and explicitly
# rather than left unset, because "a pattern matched your own words" is a
# stronger provenance than anything the LLM path can offer, and a blank here
# would read as "not recorded" when the truth is "recorded, and by the most
# reliable producer in this module".
FALLBACK_CONFIDENCE = 0.9

# `P13-03`. The two producers in this module, named so a record can say which
# of them wrote it. `source` already says "auto" for both, which is exactly the
# distinction the row is about.
PRODUCER_LLM = "memory_extractor.llm"
PRODUCER_FALLBACK = "memory_extractor.pattern"
PRODUCER_AUDIT = "memory_extractor.audit"


def _tidy_state_path(memory_manager) -> str:
    """Sidecar JSON next to memory.json that remembers the fingerprint of
    the last successfully-audited state per owner. Lets the audit short-
    circuit when nothing has changed since the previous tidy — running
    the LLM again on an already-clean list was wasting 30-120s per call
    and occasionally timing out on the second pass."""
    return os.path.join(os.path.dirname(memory_manager.memory_file), "memory_tidy_state.json")


def _chat_id_of(session):
    """`B2408`. The id of the chat a memory came from: ``session_id`` where a
    caller's object has one, else the chat's ``id``. The chat's name is the
    last resort, for an object with neither, as before."""
    return (getattr(session, "session_id", None) or getattr(session, "id", None)
            or getattr(session, "name", None))


def _chat_tag_slugs(session, owner) -> list:
    """`B2408`. The tag slugs of the chat a memory is extracted from, or
    ``[]`` when it has none or they cannot be read (a memory without tags is
    what every memory was before tags; failing to read them must not cost the
    person the fact)."""
    sid = getattr(session, "id", None) or getattr(session, "session_id", None)
    if not sid:
        return []
    try:
        from core.database import SessionLocal
        from src.chat_tags import slugs_for
        db = SessionLocal()
        try:
            return slugs_for(db, owner, sid)
        finally:
            db.close()
    except Exception:
        logger.warning("Could not read the tags of chat %s for its memories", sid, exc_info=True)
        return []


def _fingerprint_entries(entries) -> str:
    """Stable hash of an owner's memories — order-independent, depends
    only on id+text+category. Any add/edit/delete invalidates it."""
    items = sorted(
        (str(e.get("id", "")), e.get("text", ""), e.get("category", ""))
        for e in _memory_dicts(entries)
    )
    h = hashlib.sha256()
    for triple in items:
        h.update(("\x1f".join(triple) + "\x1e").encode("utf-8"))
    return h.hexdigest()


def _memory_dicts(entries):
    for entry in entries or []:
        if isinstance(entry, dict):
            yield entry


def _load_tidy_state(memory_manager) -> dict:
    path = _tidy_state_path(memory_manager)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_tidy_state(memory_manager, owner: Optional[str], fingerprint: str) -> None:
    path = _tidy_state_path(memory_manager)
    state = _load_tidy_state(memory_manager)
    state[owner or ""] = {"fingerprint": fingerprint}
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except OSError as e:
        logger.warning(f"Could not persist tidy fingerprint: {e}")

EXTRACT_SYSTEM_PROMPT = (
    "You are a memory extraction assistant. Analyze the conversation and extract ONLY "
    "durable personal facts about the user that would be useful across many future conversations.\n\n"
    "Good examples: name, job title, city, family members, long-term projects, strong preferences.\n"
    "Bad examples: what they asked about today, temporary moods, generic statements, "
    "things the assistant said, one-off tasks, opinions on the current topic.\n\n"
    "Rules:\n"
    "- MAX 2 facts per conversation — only the most important\n"
    "- Only extract facts the USER stated or clearly implied\n"
    "- Each fact must be a single short sentence (under 15 words)\n"
    "- If a fact is similar to something likely already known, skip it\n"
    "- If nothing durable was revealed, return []\n\n"
    "Return a JSON array of objects with 'text', 'category', 'confidence', "
    "'quote' and 'project' fields.\n"
    "Categories: 'identity', 'preference', 'fact', 'contact', 'project', 'goal'\n"
    # `P13-01`. The same question the skill extractor has always asked, asked
    # of a fact instead of a procedure.
    "- 'confidence': 0.0-1.0, how sure you are the user actually stated or "
    "clearly implied this. Be honest; a low number is better than a wrong fact.\n"
    # `P13-03`. A citation, checked against the transcript before it is stored
    # — see `_verified_quote`. Asking for it costs nothing when the model
    # cannot supply one, and an unverifiable quote is discarded rather than
    # believed.
    # `P13-00b`. What the fact is ABOUT, so long-term knowledge attaches to the
    # thing rather than to the session that happened to reveal it. Omitting it
    # is the right answer most of the time and the prompt says so: a project
    # invented for a general preference is worse than no project, because it
    # makes a filter that hides the preference from every other project.
    "- 'project': the name of the project, repository or piece of work this "
    "fact is about, if the user named one. Use their own name for it, and the "
    "SAME name every time. Omit the field entirely for anything general — a "
    "preference, a contact, a fact about the person. Most facts have no "
    "project.\n"
    "- 'quote': the user's own words this came from, copied EXACTLY from the "
    "transcript above. Do not paraphrase and do not invent one.\n\n"
    "Return ONLY valid JSON, no markdown fences."
)

# How many recent messages to include for extraction
CONTEXT_WINDOW = 6

AUDIT_SYSTEM_PROMPT = (
    "You are a memory database curator. Be CONSERVATIVE: remove only TRUE "
    "duplicates and clearly useless entries. Every distinct fact must survive. "
    "When in doubt, KEEP the entry. Return the cleaned list.\n\n"
    "Rules:\n"
    "1. MERGE only entries that state the SAME fact in different words. If you "
    "are not sure two entries are the same fact, KEEP BOTH.\n"
    "   Merge: 'User's name is Sam' + 'The user is called Sam' -> one.\n"
    "   Do NOT merge related-but-distinct facts: 'Likes Python' and 'Uses "
    "Python at work' are DIFFERENT — keep both.\n"
    "2. REMOVE only entries that are genuinely worthless: about what the AI did "
    "(not the user), empty, or meaningless. Do NOT drop a real fact just "
    "because it seems minor or niche.\n"
    "3. Keep the original wording. Only lightly trim obvious redundancy — do "
    "NOT aggressively rewrite or shorten.\n"
    "4. Preserve the 'id' of the entry you keep when merging.\n"
    "5. Never invent facts. When unsure, KEEP.\n"
    # `P13-09`. The pass could merge and remove but had no way to SAY what it
    # had done, so consolidation was a winner picked quietly. These two fields
    # are how it says so, and both are validated against the ids that were sent
    # before anything is written.
    "6. When you merge entries, list the ids you merged INTO the survivor in "
    "its 'merged_from' array. Do not drop an id silently.\n"
    "7. When two entries you KEPT state incompatible facts, list each other's "
    "id in their 'contradicts' array. Recording a conflict is not resolving "
    "it — keep both entries and do not choose between them.\n\n"
    "Return a JSON array of objects with fields: id, text, category, "
    "merged_from (array of ids, may be empty), contradicts (array of ids, may "
    "be empty).\n"
    "Return ONLY valid JSON, no markdown fences."
)

AUDIT_INTERVAL = 5  # audit every N new memories added
_extractions_since_audit = 0


def _message_text(message) -> str:
    content = getattr(message, "content", None)
    if content is None and isinstance(message, dict):
        content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
            else:
                parts.append(str(item))
        return " ".join(p for p in parts if p).strip()
    return ""


def _message_role(message) -> str:
    role = getattr(message, "role", None)
    if role is None and isinstance(message, dict):
        role = message.get("role")
    return str(role or "").lower()


def _clean_memory_value(value: str, max_len: int = 80) -> str:
    value = re.sub(r"\s+", " ", value or "").strip(" .,!?:;\"'`“”‘’")
    value = re.sub(r"^(?:the|a|an)\s+", "", value, flags=re.I)
    if not value or len(value) > max_len:
        return ""
    if re.search(r"https?://|@|[{}<>]", value):
        return ""
    return value


# `B1933`. A fallback name ends where the name does: where the clause goes on
# (*and*, *but*, *please*), at punctuation or a symbol, or at the end of the
# line. A period after a title or an initial stays in it ("Dr. Smith", "J. R.
# Smith", "A.J. Smith"). The greedy capture before ran on through the rest of
# the sentence ("Felix and I work at Acme. Can you help me plan a"), and an
# identity fact is pinned and core, so the run-on reached every later prompt.
_NAME_END = (r"(?=\s+(?:and|but|please)\b"   # the clause goes on
             r"|[ \t]*(?:\n|$)"               # the end of the line
             r"|\s*[^\w\s'’‘\-]"              # punctuation or a symbol
             r"|\s+-)")                       # a spaced dash
_NAME_TOKEN = r"(?:(?:dr|mr|mrs|ms|mx|prof|st)\.|(?:[a-z]\.){1,4}|[a-z][a-z0-9'\-]*)"
_NAME_CAPTURE = r"(" + _NAME_TOKEN + r"(?:[ \t]+" + _NAME_TOKEN + r"){0,4}?)" + _NAME_END
# More words than this is a sentence with nothing to stop it, not a name.
_MAX_NAME_WORDS = 4


def _fallback_name(pattern: str, text: str) -> str:
    """`B1933`. The name after ``pattern`` in ``text``, or "" for none."""
    m = re.search(pattern + _NAME_CAPTURE, text, re.I)
    name = _clean_memory_value(m.group(1), 50) if m else ""
    return name if len(name.split()) <= _MAX_NAME_WORDS else ""


def _fallback_memory_candidates(messages) -> list[dict]:
    """Extract obvious durable facts without relying on the LLM.

    This is deliberately narrow. The LLM remains the main extractor, but
    simple identity/preference/goal statements should not silently vanish just
    because the background model judged them too conversational.
    """
    candidates = []
    seen = set()
    # `P13-01` / `P13-03`. This path knows exactly which message it matched and
    # matched it on the user's own words, so it records both — and it is the
    # only producer in this module that can name a message index without asking
    # a model to cite itself.
    cursor = {"index": None, "text": ""}

    def add(text: str, category: str):
        text = _clean_memory_value(text, 120)
        if not text:
            return
        key = text.lower()
        if key in seen:
            return
        seen.add(key)
        candidates.append({
            "text": text,
            "category": category,
            "confidence": FALLBACK_CONFIDENCE,
            "producer": PRODUCER_FALLBACK,
            "message_index": cursor["index"],
            "quote": cursor["text"],
        })

    for _index, msg in enumerate(messages):
        if _message_role(msg) != "user":
            continue
        text = _message_text(msg)
        if not text:
            continue
        cursor["index"], cursor["text"] = _index, text

        name = _fallback_name(r"\bmy name is\s+", text)
        if name:
            add(f"User's name is {name}.", "identity")

        name = _fallback_name(r"\bcall me\s+", text)
        if name:
            add(f"User wants to be called {name}.", "identity")

        m = re.search(r"\bi (?:live in|am from|'m from)\s+([^.!?\n]{2,80})", text, re.I)
        if m:
            place = _clean_memory_value(m.group(1), 80)
            if place:
                add(f"User lives in {place}.", "identity")

        m = re.search(r"\bi (prefer|like|love|hate|do not like|don't like)\s+([^.!?\n]{4,100})", text, re.I)
        if m:
            preference = _clean_memory_value(m.group(2), 100)
            if preference:
                # The same pattern catches likes and dislikes; keep the stored
                # sentiment faithful instead of recording every match as a
                # preference ("I hate cilantro" must not become "User prefers
                # cilantro").
                verb = m.group(1).lower()
                if verb in ("hate", "do not like", "don't like"):
                    add(f"User dislikes {preference}.", "preference")
                else:
                    add(f"User prefers {preference}.", "preference")

        m = re.search(
            r"\bi (?:(?:want|would like|plan|hope) to|wanna) "
            r"(?:go|travel|move|visit) to\s+([^.!?\n]{2,80})",
            text,
            re.I,
        )
        if m:
            destination = _clean_memory_value(m.group(1), 80)
            if destination:
                add(f"User wants to visit {destination}.", "goal")

    return candidates[:2]


# A citation shorter than this matches by accident. "Sam" appears in any
# message containing the word and proves nothing about where a fact came from,
# so a quote that short is treated as absent rather than as evidence.
_MIN_QUOTE_CHARS = 8

_WHITESPACE = re.compile(r"\s+")


def _normalised(text: str) -> str:
    return _WHITESPACE.sub(" ", (text or "")).strip().lower()


def _verified_quote(quote, messages):
    """`(message_index, quote)` when the model's citation is really in the
    transcript, `(None, None)` when it is not. `P13-03`.

    **The model is not trusted for this.** Asked to cite its source, a model
    will produce a plausible sentence the user never typed, and a fabricated
    citation is worse than no citation: `quote` is the one field a person would
    read to decide whether to believe a memory, so it has to be checked against
    the thing it claims to quote.

    Only user messages are searched. The prompt asks for "the user's own
    words", and a fact sourced from something the assistant said is exactly
    what `EXTRACT_SYSTEM_PROMPT` lists under "Bad examples".
    """
    needle = _normalised(quote)
    if len(needle) < _MIN_QUOTE_CHARS:
        return None, None
    for index, message in enumerate(messages or []):
        if _message_role(message) != "user":
            continue
        if needle in _normalised(_message_text(message)):
            return index, (quote or "").strip()
    return None, None


def _text_duplicate_of(new_text: str, existing: list, threshold: float = 0.6):
    """The memory `new_text` restates, or None. Jaccard similarity.

    `P13-15` changed this from a predicate to a lookup, and that is the whole
    shape of the row: it always knew *which* memory the new fact duplicated and
    threw the answer away on the return statement. Every caller was about to
    `continue`, so nobody noticed the information leaving.
    """
    new_tokens = set(new_text.lower().split())
    if not new_tokens:
        return None
    for entry in _memory_dicts(existing):
        old_tokens = set(entry.get("text", "").lower().split())
        if not old_tokens:
            continue
        if len(new_tokens & old_tokens) / len(new_tokens | old_tokens) >= threshold:
            return entry
    return None


def _is_text_duplicate(new_text: str, existing: list, threshold: float = 0.6) -> bool:
    """Whether `new_text` restates something already stored.

    Kept because callers outside this module ask the yes/no question (`Law 1`),
    and it is one line over the lookup rather than a second implementation of
    the comparison (`Law 14`).
    """
    return _text_duplicate_of(new_text, existing, threshold) is not None


def _note_restatement(memory_manager, entry, session, fact_text: str) -> None:
    """The person said a thing they have said before. `P13-15`.

    All three dedupe paths land here. Before this row each of them located the
    matching memory and then `continue`d, so **the moment a fact was confirmed
    for the eleventh time was the moment the observation was discarded** — the
    strongest signal available for what belongs in a Brain, computed exactly and
    dropped. Same defect class as the thirteen `P4` rows, reached from the other
    side: a value computed, used for one branch, and never recorded.

    Guarded, because a counter must never cost a user their extracted facts.
    """
    if not isinstance(entry, dict) or not entry.get("id"):
        return
    session_id = _chat_id_of(session)   # `B2408`: its id, not its name
    try:
        memory_manager.record_mention(entry["id"], session_id)
    except Exception as e:  # pragma: no cover - a counter is never worth a failure
        logger.warning("Could not record a mention for %s: %s", entry["id"], e)
    else:
        logger.debug("Memory mention: '%s' restates %s", fact_text[:50], entry["id"])


# `P13-05`. The two answers a commitment can have, as an enum and never as a
# boolean. `Law 10`: `ok: false` beside a `reason` is read both as *the commit
# failed* and as *the memory was not acceptable*, and the reviewer incident that
# law is built on is eight good findings discarded over exactly that ambiguity.
COMMIT_COMMITTED = "committed"
COMMIT_REFUSED = "refused"

# What the gate will not promote, phrased for a person rather than for a log.
# Each one is a refusal that changes nothing on the record.
_REFUSE_UNREADABLE = "the memory store could not be read, so nothing was changed"
_REFUSE_UNKNOWN = "no memory with that id"
_REFUSE_ALREADY = "this memory is already committed"
_REFUSE_EMPTY = "there is nothing here to commit"

# Shorter than this is not a fact, it is a fragment. `extract_and_store` has
# dropped candidates on this number since before the gate existed, as a bare
# `5` on its own line; naming it and using it in both places is `Law 14` at its
# smallest scale — the alternative is one length rule with two values the day
# somebody tunes either.
MIN_TEXT_CHARS = 5


# ── provider import, `P13-06` ─────────────────────────────────────────────────

PRODUCER_IMPORT = "provider_import"

# **The ceiling, and its value is a relation rather than a number.** The row
# says an imported memory *"enters at a lower confidence than something learned
# first-hand, because it was"*, and what makes that true is that this sits
# strictly between the floor and the first-hand default:
#
#   MIN_CONFIDENCE (0.6) < IMPORT_CONFIDENCE_CEILING < DEFAULT_CONFIDENCE (0.7)
#
# Below the floor and every import would be silently discarded; at or above the
# default and "lower than first-hand" would be false. A test asserts both
# inequalities rather than the literal, so moving either end of the range
# breaks loudly instead of quietly inverting the row (`Law 6`: the relation is
# the fact, the number is a copy of it).
#
# It is a **ceiling** and not a fixed value: a model that volunteers a lower
# number is believed, because the only thing this row claims is that an import
# cannot be trusted *more* than first-hand.
IMPORT_CONFIDENCE_CEILING = 0.65


def store_imported(memory_manager, facts, provider: str, *, owner: str = None,
                   filename: str = None) -> dict:
    """Write extracted facts from a provider export. `P13-06`.

    Returns `{"stored": [entry, …], "duplicates": int, "below_floor": int}`.

    **They are stored, and they are stored as proposals.** `P13-05` named the
    defect this closes in its own premise re-measure: *"`POST /memory/extract`
    and `POST /memory/import` return `suggestions` that are persisted nowhere,
    so a suggestion nobody clicked in that browser session is gone."* An export
    is thousands of messages nobody has read, so it is the clearest case the
    proposal state was ever built for — on the record, visible, gathering
    mentions, and reaching no model until a person says so. Nothing here binds
    anything, which is why it does not need the `auto_approve_memories` gate
    that the live extractor reads: that preference decides whether *listening
    to you* binds, and an import is not that.

    **The origin is written here rather than carried through the browser**, and
    that is the reason this function exists at all instead of the route
    returning richer suggestions. A field the client has to forward is a field
    the client can drop, and the row's word is *every*.

    Both dedupe gates the extractor already uses are applied (`Law 14`) — exact
    text and `_text_duplicate_of` — and a duplicate is **recorded as a
    restatement rather than dropped**, because somebody who said a thing in
    ChatGPT last year and says it here is the same evidence `P13-15` exists to
    stop discarding.
    """
    try:
        entries = memory_manager.load_all_for_update()
    except MemoryStoreUnreadable as e:
        # The same strictness `commit_memory` uses, for the same reason: a
        # read-modify-write that degrades to `[]` writes the import over
        # everything the person had, atomically and durably.
        logger.error("Refusing to store an import, memory store unreadable: %s", e)
        return {"stored": [], "duplicates": 0, "below_floor": 0,
                "error": "store_unreadable"}

    mine = [e for e in entries
            if owner is None or e.get("owner") == owner or e.get("owner") is None]
    stored, duplicates, below_floor = [], 0, 0
    producer = f"{PRODUCER_IMPORT}:{provider}"
    for fact in facts or []:
        if isinstance(fact, dict):
            text = str(fact.get("text") or "").strip()
            category = fact.get("category") or "fact"
            raw_confidence = fact.get("confidence")
            project = fact.get("project")
        else:
            text = str(fact or "").strip()
            category, raw_confidence, project = "fact", None, None
        if len(text) < MIN_TEXT_CHARS:
            continue

        confidence = min(
            normalise_confidence(raw_confidence, DEFAULT_CONFIDENCE),
            IMPORT_CONFIDENCE_CEILING)
        if confidence < MIN_CONFIDENCE:
            # The same floor, imported from the same place as everywhere else
            # (`P13-01`), and counted rather than swallowed: zero-added-after-
            # twelve-extracted and zero-added-after-nothing-extracted are
            # opposite problems that look identical in a log that only reports
            # the total.
            below_floor += 1
            continue

        match = next(iter(memory_manager.find_duplicates(text, mine)), None)             or _text_duplicate_of(text, mine)
        if match is not None:
            _note_restatement(memory_manager, match, None, text)
            duplicates += 1
            continue

        entry = memory_manager.add_entry(
            text, source="import", category=category, owner=owner,
            confidence=confidence,
            provenance=new_provenance(producer, quote=None),
            status=STATUS_PROPOSED,
            project=project,
        )
        # `quote` is left unrecorded on purpose. `P13-03` verifies a citation
        # against the transcript before storing it because a model asked to
        # cite its source will produce a plausible sentence the person never
        # typed — and the import prompt does not ask for one, so there is
        # nothing to verify. An unverified quote on the one field somebody
        # would read to decide whether to believe a memory is worse than no
        # quote, and `producer` already says which export this came out of.
        if filename:
            entry["import_file"] = str(filename)[:200]
        entries.append(entry)
        mine.append(entry)
        stored.append(entry)

    if stored:
        memory_manager.save(entries)
        logger.info("Provider import: %d proposals stored from a %s export "
                    "(%d already known, %d under the confidence floor)",
                    len(stored), provider, duplicates, below_floor)
    return {"stored": stored, "duplicates": duplicates, "below_floor": below_floor}


def commit_memory(memory_manager, memory_id: str, *, by: str = None,
                  owner: str = None, memory_vector=None) -> dict:
    """Bind a proposed memory. The explicit act `P13-05` is about.

    Until this, extraction and commitment were one event: the background
    extractor wrote straight into the store, and the only thing between a
    sentence somebody typed in frustration and a fact the assistant treats as
    true was a confidence number the extractor gave itself. The phase preamble
    names where that ends — a competitor's behavioural policy list holding raw
    venting *"promoted to a rule at 95%"*.

    **The gate refuses four things, and what it does NOT refuse is the
    interesting half.** It does not re-apply the confidence floor. That floor
    belongs at extraction, where nobody has looked at the candidate yet; a
    person who has read a proposal and decided to keep it has performed the
    strongest signal this system can receive, and `setting_is_explicit` —
    `H06`, `H08`, `D-2026-09-08-02`, `D-2026-09-09-01` — says a thing a person
    typed beats a thing the system inferred. A gate that could veto them would
    make this an approval queue with a second opinion, which is not a quality
    gate, it is a disagreement.

    **A refused restatement is recorded rather than dropped.** `P13-15`'s whole
    finding was that the moment a fact is confirmed is the moment the
    observation gets discarded; somebody proposing a thing the Brain already
    knows is a mention of the memory that knows it, and `record_mention` is
    where that goes. The duplicate check is `_text_duplicate_of`, which already
    answers *"which memory does this restate"* — Jaccard at 0.6, so it catches a
    restatement and not a rewording, and that limit is stated here rather than
    left for somebody to discover.

    Returns `{"verdict": ..., "reason": ..., "memory_id": ...}` and, on a
    refused duplicate, `"duplicate_of"`. Never raises: a commitment that throws
    is a button that does nothing.
    """
    def _refuse(reason, **extra):
        row = {"verdict": COMMIT_REFUSED, "reason": reason, "memory_id": memory_id}
        row.update(extra)
        _record_commit(row, by)
        return row

    if not memory_id:
        return _refuse(_REFUSE_UNKNOWN)
    try:
        entries = memory_manager.load_all_for_update()
    except MemoryStoreUnreadable as e:
        # Strict, for the reason `#5673` exists: a read-modify-write that
        # degrades to `[]` saves one memory over everything a person had, and
        # the writes are atomic so the loss is durable.
        logger.error("Refusing to commit, memory store unreadable: %s", e)
        return _refuse(_REFUSE_UNREADABLE)

    entry = next((e for e in entries if e.get("id") == memory_id), None)
    if entry is None:
        return _refuse(_REFUSE_UNKNOWN)
    if is_committed(entry):
        return _refuse(_REFUSE_ALREADY)

    text = (entry.get("text") or "").strip()
    if len(text) < MIN_TEXT_CHARS:
        return _refuse(_REFUSE_EMPTY)

    # Scoped to this memory's own owner and to what is already COMMITTED. A
    # proposal does not make another proposal a duplicate: neither is binding
    # yet, and refusing the second would let whichever arrived first win an
    # argument nobody had.
    mine = [e for e in entries
            if e is not entry and is_committed(e)
            and (owner is None or e.get("owner") == owner or e.get("owner") is None)]
    match = next(iter(memory_manager.find_duplicates(text, mine)), None) \
        or _text_duplicate_of(text, mine)
    if match is not None:
        _note_restatement(memory_manager, match, None, text)
        return _refuse(
            f'the Brain already knows this — "{(match.get("text") or "")[:60]}"',
            duplicate_of=match.get("id"))

    entry["status"] = STATUS_COMMITTED
    entry["committed_at"] = int(time.time())
    entry["committed_by"] = by
    memory_manager.save(entries)

    # Only now does it reach the index. A proposal is deliberately never
    # embedded: `live()` excludes it from the boot-time rebuild, so an index
    # that held one would have different contents before and after a restart,
    # and an index whose contents depend on when you last rebooted is the class
    # of bug `P0-05` shipped. The cost is stated rather than hidden — a
    # restatement of a PROPOSAL is caught by text dedupe alone, so a reworded
    # one starts a second proposal.
    if memory_vector is not None and getattr(memory_vector, "healthy", False):
        try:
            memory_vector.add(entry["id"], text)
        except Exception as e:
            logger.warning("Memory vector add failed for %s: %s", entry["id"], e)

    row = {"verdict": COMMIT_COMMITTED, "reason": "committed", "memory_id": memory_id}
    _record_commit(row, by)
    return row


def _record_commit(row: dict, by: str = None) -> None:
    """The audit trail, in the table `P14-01` already built for this.

    *"Can be audited afterwards"* is the row's own wording, and it needs no
    store of its own: `events` already answers "what happened at 14:02" for
    tool calls, retrievals and approvals, and a commitment is the same kind of
    thing. `outcome` carries the verdict, so a refusal is as visible as a
    promotion — a log that only records successes cannot answer the question
    anybody actually asks it.
    """
    try:
        from src.events import record_event
        record_event("memory", name="commit", owner=by,
                     outcome=row["verdict"],
                     detail={"memory_id": row.get("memory_id"),
                             "reason": row.get("reason"),
                             "duplicate_of": row.get("duplicate_of")})
    except Exception:
        logger.debug("commit event not recorded", exc_info=True)


def _parse_extraction_json(raw: str) -> list:
    """Parse the extraction LLM's reply into a list of facts, tolerating
    reasoning-model noise.

    The model emits <think>…</think> (and sometimes a prose preamble or a
    ```json fence) AROUND the JSON array; without stripping it, json.loads
    bombs and the run silently yields "0 candidates". Pure str -> list (no
    LLM/network); returns [] on any parse failure instead of raising.
    """
    text = (raw or "").strip()
    try:
        from src.text_helpers import strip_think as _strip_think
        text = _strip_think(text, prose=True, prompt_echo=True).strip()
    except Exception:
        pass
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    # JSON may still be embedded in surrounding commentary (leading prose or
    # trailing remarks like "[...] Done!") — slice from the first '[' to the
    # last ']' whenever both exist. Slice unconditionally: a reply that starts
    # with '[' can still carry trailing commentary that breaks json.loads.
    _start = text.find("[")
    _end = text.rfind("]")
    if 0 <= _start < _end:
        text = text[_start : _end + 1]

    try:
        facts = json.loads(text)
    except json.JSONDecodeError:
        logger.debug("Memory extraction returned non-JSON: %r", (raw or "")[:120])
        return []
    except Exception:
        logger.debug("Memory extraction returned non-JSON: %r", (raw or "")[:120])
        return []
    return facts if isinstance(facts, list) else []


# `B1107`. The reply length the extraction asks for. A reasoning model spends
# most of it on <think> before the JSON (the old 500 truncated every answer);
# the facts list itself is short.
EXTRACT_MAX_TOKENS = 4096

# What a cut leaves where it cut, in the transcript the model reads (`B1107`).
TRANSCRIPT_CUT_NOTICE = (
    "\n\n[Part of this message was left out here to fit the model's context window.]"
)

# The least a cut message keeps, in estimated tokens: the chat path's own floor
# for a message it shrinks (`context_compactor.trim_for_context`, `max(64, …)`).
_MIN_CUT_TOKENS = 64


def _transcript_line(m) -> str:
    """One message as the transcript shows it: `role: text`, a multimodal
    message's text parts joined."""
    c = m.get("content", "")
    if isinstance(c, list):
        c = " ".join(
            b.get("text", "") for b in c
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return f"{m.get('role', '?')}: {c}"


def _extraction_messages(transcript: str) -> list:
    return [
        {"role": "system", "content": EXTRACT_SYSTEM_PROMPT},
        {"role": "user", "content": (
            "Conversation to analyze:\n\n" + transcript
            + "\n\nReturn the JSON array of durable facts now (or [] if none)."
        )},
    ]


def _water_level(sizes: list, room: int) -> int:
    """The largest share `c` with `sum(min(size, c)) <= room`: every message at
    or under it is kept whole, every one over it is cut to it."""
    remaining = max(int(room), 0)
    ordered = sorted(sizes)
    for k, size in enumerate(ordered):
        share = remaining // (len(ordered) - k)
        if size > share:
            return share
        remaining -= size
    return ordered[-1] if ordered else 0


def _fit_transcript(messages: list, endpoint_url: str, model: str) -> list:
    """`B1107`. The messages, held to the room the endpoint's window leaves once
    the reply's share and the extraction's own words are set aside.

    The window is the one the endpoint PROVED (`budget_context_for_model`, the
    agent path's reading — 0 when it is only a default, and then nothing is
    cut). The reply's share is `EXTRACT_MAX_TOKENS`, or half the window when the
    window is smaller than twice that. Every message stays; when they do not fit, the longest are
    cut in the middle to one share (`_water_level`) by the chat path's own cut
    (`context_compactor._truncate_text_to_token_budget`), so the person's own
    short words survive a long reply — dropping the oldest turns, as the chat
    path's trim does for a conversation it continues, would drop exactly the
    words this pass reads for. Measured on `7a7f9b2`: a 72,548-character reply
    on a 20,000 window was refused (`4096 > 20000 - 18537`) and the pass fell
    back to its heuristics."""
    from src.context_compactor import _message_text_token_estimate, _truncate_text_to_token_budget
    from src.model_context import budget_context_for_model, estimate_tokens

    window = budget_context_for_model(endpoint_url, model)
    if window <= 0 or not messages:
        return messages
    room = (window - min(EXTRACT_MAX_TOKENS, window // 2)
            - estimate_tokens(_extraction_messages("")))
    sizes = [_message_text_token_estimate(_transcript_line(m)) for m in messages]
    if sum(sizes) <= room:
        return messages
    cap = max(_water_level(sizes, room), _MIN_CUT_TOKENS)
    fitted = []
    for m, size in zip(messages, sizes):
        if size > cap:
            role = m.get("role", "?")
            text = _transcript_line(m)[len(f"{role}: "):]
            m = {"role": role, "content": _truncate_text_to_token_budget(
                text, cap, notice=TRANSCRIPT_CUT_NOTICE)}
        fitted.append(m)
    return fitted


async def extract_facts(session, endpoint_url: str, model: str,
                        headers: Optional[dict] = None):
    """The facts the model finds in *session*'s recent turns, with the plain
    sentences the person wrote that the fallback keeps: ``(facts,
    stripped_recent)``, or None when there is not enough to read. Raises
    nothing the model call raises: a failed call leaves the fallback's facts.
    `extract_and_store` files them in shared memory; a labeled chat's
    label-private memory (`src/label_memory.py`, `B2428`) files them sealed.
    Call it under the chat's route guard, as the turn's own jobs run."""
    from src.llm_core import llm_call_async

    # Get last N messages from session
    messages = session.get_context_messages()
    recent = messages[-CONTEXT_WINDOW:] if len(messages) > CONTEXT_WINDOW else messages

    if len(recent) < 2:
        return None  # Need at least a user message and assistant response

    # Strip media (images/audio) from messages — background memory extraction
    # only needs the text. The VL-generated descriptions are already in the
    # text content of the messages. This avoids sending image tokens to
    # non-vision models and prevents accidental "vision grounding" triggers.
    stripped_recent = []
    for msg in recent:
        role = msg.get("role")
        content = msg.get("content", "")
        if isinstance(content, list):
            # Filter out multimodal blocks that aren't text
            text_only = [b for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if not text_only and content:
                continue
            content = text_only
        stripped_recent.append({"role": role, "content": content})

    if not stripped_recent:
        return None

    fallback_facts = _fallback_memory_candidates(stripped_recent)

    # Flatten the window into a SINGLE user message instead of appending the
    # raw alternating role messages. Passed as raw chat messages, the model
    # treats the window as a conversation to CONTINUE rather than a transcript
    # to ANALYZE, so it reliably extracts nothing — typically returning `[]`
    # (and, depending on the input, sometimes an empty or <think>-only
    # completion when the window ends on an assistant turn). This was the real
    # cause of auto-memory logging "0 candidates" on every run. Reframing it as
    # one "analyze this transcript, return the JSON array" user message makes
    # the model actually extract. Controlled repro on this model: 0/6 trials
    # with the old structure vs 6/6 with this one. The skill extractor flattens
    # for the same reason.
    # `B1107`: held to the room the endpoint's window leaves (`_fit_transcript`).
    transcript = "\n\n".join(
        _transcript_line(m)
        for m in _fit_transcript(stripped_recent, endpoint_url, model))
    extraction_messages = _extraction_messages(transcript)

    facts = []
    try:
        raw = await llm_call_async(
            endpoint_url,
            model,
            extraction_messages,
            temperature=0.1,
            # A reasoning model spends most of its budget on <think> tokens
            # BEFORE emitting the JSON, so the old 500 truncated the response
            # before any JSON appeared → every run logged "0 candidates". The
            # audit path hit the same wall and raised to 16384; extraction's
            # output (a short facts list) is small, so an ample ceiling is
            # enough once thinking has room.
            max_tokens=EXTRACT_MAX_TOKENS,
            # `B1107`. `B1029`'s resend: a server with room for the
            # transcript but not for this reply says what it can serve and
            # is asked for that (`D-2026-10-02-01` §2), rather than the
            # refusal ending the pass on its heuristics.
            max_tokens_floor=EXTRACT_MAX_TOKENS,
            headers=headers,
        )

        # Parse JSON, tolerating reasoning-model noise (<think> blocks, a
        # ```json fence, and leading/trailing commentary). See
        # _parse_extraction_json — returns [] rather than raising.
        facts = _parse_extraction_json(raw)
    except Exception as e:
        logger.warning(f"LLM memory extraction failed; using fallback candidates if available: {e}")

    if not isinstance(facts, list):
        facts = []
    if fallback_facts:
        facts = list(facts) + fallback_facts
    return facts, stripped_recent


async def extract_and_store(
    session,
    memory_manager,
    memory_vector,
    endpoint_url: str,
    model: str,
    headers: Optional[dict] = None,
):
    """Extract facts from recent conversation and store them.

    Designed to run as a background task (asyncio.create_task).
    Errors are logged, never raised.
    """
    if not endpoint_url or not model:
        logger.debug("[memory-extract] No model or URL provided, skipping")
        return

    try:
        extracted = await extract_facts(session, endpoint_url, model, headers)
        if extracted is None:
            return
        facts, stripped_recent = extracted

        if not facts:
            logger.info("Auto memory extraction ran: 0 candidates")
            return

        # Get owner from session
        _owner = getattr(session, 'owner', None)
        # `B2408`. What this chat is tagged now: each memory it produces
        # carries those tags, so recall can rank or scope by them. Read off the
        # event loop, as the endpoint is (`B1598`).
        _chat_tags = await asyncio.to_thread(_chat_tag_slugs, session, _owner)

        # Strict load: this is a read-modify-write. Degrading to [] here would
        # save only the newly extracted facts and drop the entire store.
        try:
            existing = memory_manager.load_all_for_update()
        except MemoryStoreUnreadable as e:
            logger.error("Skipping auto memory extraction, store unreadable: %s", e)
            return
        added = 0
        added_entries = []

        # `P13-05`. Whether this run BINDS what it extracts or merely proposes
        # it. Read once per run rather than per fact, and shaped exactly like
        # `skill_extractor`'s auto-publish gate — same preference name pattern,
        # same default, same swallowed import — because this is that mechanism
        # lifted onto the other half of the feature and a second shape would be
        # a second thing to learn (`Law 14`).
        #
        # **Default ON, and it has to be.** Flipping it would mean every
        # existing install stops remembering anything new until somebody finds
        # a review queue that no surface draws yet (`B710`). A person who wants
        # extraction to propose turns it off; the mechanism is here, wired end
        # to end, for the moment the Brain page can show them the queue.
        _status = STATUS_COMMITTED
        try:
            from routes.prefs_routes import _load_for_user as _load_prefs
            if not (_load_prefs(_owner) or {}).get("auto_approve_memories", True):
                _status = STATUS_PROPOSED
        except Exception:
            pass

        dropped_low_confidence = 0
        for fact in facts:
            if isinstance(fact, str):
                fact_text = fact
                category = "fact"
                confidence = DEFAULT_CONFIDENCE
                producer = PRODUCER_LLM
                message_index, quote = None, None
                project = None
            elif isinstance(fact, dict):
                fact_text = fact.get("text", "").strip()
                category = fact.get("category", "fact")
                # `P13-00b`. Absent is the common and correct answer, and it is
                # stored as absent: `project_slug` refuses anything that is not
                # a usable name, so a model answering "n/a" or a whole sentence
                # files the memory under no project rather than under a project
                # of one.
                project = fact.get("project")
                # `P13-01`. A model that answered the question is believed; one
                # that did not is given the same benefit of the doubt the skill
                # extractor gives it, and one that answered with nonsense falls
                # back to the default rather than to zero — "unparseable" and
                # "not sure" are different claims and only the second should
                # cost a fact its place.
                confidence = normalise_confidence(
                    fact.get("confidence"), DEFAULT_CONFIDENCE)
                producer = fact.get("producer") or PRODUCER_LLM
                if producer == PRODUCER_FALLBACK:
                    # Already a verified match on the user's own sentence: this
                    # path found the message itself rather than asking for a
                    # citation, so there is nothing to check.
                    message_index = fact.get("message_index")
                    quote = fact.get("quote")
                else:
                    message_index, quote = _verified_quote(
                        fact.get("quote"), stripped_recent)
            else:
                continue

            if not fact_text or len(fact_text) < MIN_TEXT_CHARS:
                continue

            # `P13-01`. The skill extractor's floor, on the other half of the
            # feature. `MIN_CONFIDENCE` is imported rather than restated, so
            # this is the same number in the same place for both.
            if confidence is not None and confidence < MIN_CONFIDENCE:
                dropped_low_confidence += 1
                logger.debug(
                    "[memory-extract] '%s' below confidence floor (%.2f < %.2f) — dropped",
                    fact_text[:50], confidence, MIN_CONFIDENCE,
                )
                continue

            # Dedup: check vector similarity first (fast), then exact text match.
            # A runtime embedding/ChromaDB failure (backend OOM, model evicted,
            # remote endpoint down) must not abort the whole batch — fall through
            # to the text/fuzzy dedup below instead of losing every validated
            # fact extracted this session. (`.healthy` is only set at init, so
            # it does not catch failures that develop later.)
            if memory_vector and memory_vector.healthy:
                try:
                    existing_id = memory_vector.find_similar(fact_text, threshold=0.72)
                except Exception as e:
                    logger.warning(f"Memory dedup (vector) unavailable, using text fallback: {e}")
                    existing_id = None
                if existing_id:
                    # The vector store is a single shared collection with no
                    # owner metadata, so find_similar can return ANOTHER
                    # tenant's memory. Only treat it as a duplicate when the
                    # match is this user's own (or a legacy unowned) memory —
                    # otherwise the user's freshly-extracted fact would be
                    # silently dropped. Mirror the owner predicate used by the
                    # text dedup below; cross-tenant/stale matches fall through.
                    _match = next((e for e in existing if e.get("id") == existing_id), None)
                    if _match is not None and (_match.get("owner") == _owner or _match.get("owner") is None):
                        _note_restatement(memory_manager, _match, session, fact_text)
                        continue

            # Text dedup fallback: exact match + fuzzy similarity
            user_existing = [e for e in existing if e.get("owner") == _owner or e.get("owner") is None] if _owner else existing
            _exact = memory_manager.find_duplicates(fact_text, user_existing)
            if _exact:
                _note_restatement(memory_manager, _exact[0], session, fact_text)
                continue
            # Fuzzy text similarity check (catches rephrased duplicates when vector index is unavailable)
            _fuzzy = _text_duplicate_of(fact_text, user_existing)
            if _fuzzy is not None:
                _note_restatement(memory_manager, _fuzzy, session, fact_text)
                continue

            entry = memory_manager.add_entry(
                fact_text, source="auto", category=category, owner=_owner,
                confidence=confidence,
                # `P13-03`. `session_id` is set below and is not repeated in
                # here — one fact, one place (`Law 7`).
                provenance=new_provenance(producer, message_index, quote),
                status=_status,
                project=project,
            )
            # Auto-pin identity facts (name, job, location) — core context.
            # A proposal can carry `pinned` and still not surface: `live()`
            # excludes it before anything reads the flag, so the pin takes
            # effect at the moment of commitment rather than being lost.
            if category == "identity":
                entry["pinned"] = True
            # `B2408`. The chat's id. A chat (`core.models.Session`) has no
            # `session_id` attribute, so this wrote the chat's *name* (often
            # "New chat"), and nothing could find a memory's chat from it.
            _sid = _chat_id_of(session)
            if _sid:
                entry["session_id"] = _sid
            entry["tags"] = list(_chat_tags)

            existing.append(entry)

            # Add to vector index. The JSON store (saved below) is the source of
            # truth and the keyword path can still retrieve this entry, so a vector
            # write failure must not drop the fact or abort the remaining batch.
            #
            # `P13-05`: not for a proposal. `live()` excludes proposals from the
            # boot-time rebuild, so indexing one would give the index different
            # contents before and after a restart. `commit_memory` adds it at
            # the moment it starts binding.
            if _status == STATUS_COMMITTED and memory_vector and memory_vector.healthy:
                try:
                    memory_vector.add(entry["id"], fact_text)
                except Exception as e:
                    logger.warning(f"Memory vector add failed for {entry['id']}: {e}")

            added += 1
            # `P8-23`. The events fired below are one per memory, so they carry
            # one memory each. Collected rather than re-derived from `existing`,
            # which also holds everything that was already there.
            added_entries.append(entry)

        if added > 0:
            memory_manager.save(existing)
            try:
                from src.event_bus import fire_event
                for _entry in added_entries:
                    fire_event("memory_added", _owner,
                               {"memory_id": _entry.get("id"),
                                "text": _entry.get("text")})
            except Exception:
                logger.debug("memory_added event dispatch failed", exc_info=True)
            logger.info(f"Auto-extracted {added} memories from session")

            global _extractions_since_audit
            _extractions_since_audit += added
            if _extractions_since_audit >= AUDIT_INTERVAL:
                _extractions_since_audit = 0
                logger.info("Audit threshold reached, running memory audit")
                await audit_memories(
                    memory_manager, memory_vector, endpoint_url, model, headers, owner=_owner
                )
        elif dropped_low_confidence:
            # Said out loud rather than logged as a plain zero. "0 added"
            # after a run that extracted three facts and dropped all three
            # under the floor looks identical to a model that returned
            # nothing, and they are opposite problems.
            logger.info(
                "Auto memory extraction ran: 0 added (%d below the %.2f "
                "confidence floor)", dropped_low_confidence, MIN_CONFIDENCE)
        else:
            logger.info("Auto memory extraction ran: 0 added")

    except Exception as e:
        logger.error(f"Memory extraction failed: {e}")


def _absorb(survivor: dict, merged: dict) -> None:
    """Fold what a merged-away memory knew into the one that outlived it. `P13-09`.

    **Confidence is raised to `max`, never incremented.** `P13-01` fixes
    confidence as the extractor's self-report at the moment of extraction — the
    number that must not move on its own — and two independent extractions
    agreeing is the one event that is genuinely evidence about it. `max` says
    "the best-evidenced of these" and cannot invent a growth curve; an
    increment would, and after enough tidies everything would read 1.0.

    **`mentions` is summed and `mention_sessions` is not.** Every mention was a
    real statement by the person, so the sum is exact. Sessions are not: the
    same conversation can have produced a mention of both records, and counts
    alone cannot tell. The distinct-session ids are unioned where both records
    kept them (`P13-15` bounds that list at 32) and the count is the larger of
    that union and either original — which can under-count and cannot
    over-count. Over-counting durability is the failure that matters: it makes
    a guess look like a pattern.
    """
    survivor_conf = normalise_confidence(survivor.get("confidence"))
    merged_conf = normalise_confidence(merged.get("confidence"))
    if merged_conf is not None:
        survivor["confidence"] = merged_conf if survivor_conf is None \
            else max(survivor_conf, merged_conf)

    survivor["mentions"] = (int(survivor.get("mentions", 0) or 0)
                            + int(merged.get("mentions", 0) or 0))

    ids = [i for i in (survivor.get("mention_session_ids") or []) if i]
    for sid in (merged.get("mention_session_ids") or []):
        if sid and sid not in ids:
            ids.append(sid)
    if ids:
        # `P13-15` owns this bound and states why (beyond it the count is kept
        # and the ids are forgotten, because the oldest session id has already
        # done its work). Read from there rather than restated as a literal:
        # two copies of one number is one of them going stale (`Law 7`).
        survivor["mention_session_ids"] = ids[-MemoryManager.MENTION_SESSION_MEMORY:]
    survivor["mention_sessions"] = max(
        len(ids),
        int(survivor.get("mention_sessions", 0) or 0),
        int(merged.get("mention_sessions", 0) or 0),
    )

    first = [t for t in (survivor.get("first_mentioned"), merged.get("first_mentioned"),
                         survivor.get("timestamp"), merged.get("timestamp")) if t]
    if first:
        # The older of the two: the fact has been known since whichever record
        # heard it first, and the merge is not the moment it was learned.
        survivor["first_mentioned"] = min(int(t) for t in first)


def _sweep_faded(memory_manager, owner: Optional[str] = None,
                 memory_vector=None) -> list:
    """Archive what has run out of window, and say so. `P13-04`.

    Returns the entries archived. Never raises: a tidy pass that dies because
    the decay half failed would take the consolidation half with it, and the
    consolidation half is the one that has shipped since before this row.

    **The vector index is the trap, and it is the third time this phase has met
    it.** `P13-09` found that a superseded memory left in the index is still
    returned by `MemoryVectorStore.find_similar`, which is the extractor's
    first dedupe gate and does not go through the scorer — so the next time the
    person stated the fact, the restatement would be credited to a copy nothing
    can retrieve. `P13-05` found the same hole in `app_initializer`'s boot-time
    rebuild. Here it is again with a twist: the audit *does* rebuild from
    `live_memories` at the end, but the **`already_tidy` short-circuit returns
    before it ever gets there** — and an untouched store is exactly the one
    this sweep fires on. So each faded id is removed from the index here, in
    the same call that archived it, rather than relying on a rebuild that the
    most common path skips.
    """
    try:
        due = due_for_archive(memory_manager.load(owner=owner))
        if not due:
            return []
        archived = memory_manager.archive(
            due, reason=f"nothing used or restated it for {ARCHIVE_AFTER_DAYS} days")
    except Exception as e:
        # The whole sweep, not just the read. The consolidation half of this
        # pass has shipped since long before this row, and a tidy that dies
        # because the arithmetic beside it threw is a regression in a feature
        # that was working — `Law 1`, enforced at the call rather than asserted
        # in a comment.
        logger.error("Memory decay sweep skipped: %s", e)
        return []
    for entry in archived:
        if memory_vector is not None and getattr(memory_vector, "healthy", False):
            try:
                memory_vector.remove(entry["id"])
            except Exception as e:
                logger.warning("Memory vector remove failed for %s: %s",
                               entry.get("id"), e)
        _record_archive(entry, owner)
    if archived:
        logger.info("Memory decay: %d entries archived rather than deleted, "
                    "each restorable", len(archived))
    return archived


def _record_archive(entry: dict, owner: Optional[str] = None) -> None:
    """One archive, in the table `P14-01` already built. `P13-04`.

    *"Nothing is ever silently dropped"* is the row's own sentence, and a
    status change nobody can find afterwards is silent however reversible it
    is. `_record_commit` writes the other direction of the same lifecycle into
    the same table with the same `kind`, so *"what happened to this memory"* is
    one query rather than two (`Law 7`).
    """
    try:
        from src.events import record_event
        record_event("memory", name="archive", owner=owner,
                     outcome="archived",
                     detail={"memory_id": entry.get("id"),
                             "text": entry.get("text"),
                             "reason": entry.get("archived_reason"),
                             "uses": entry.get("uses"),
                             "mention_sessions": entry.get("mention_sessions")})
    except Exception:
        logger.debug("archive event not recorded", exc_info=True)


async def audit_memories(
    memory_manager,
    memory_vector,
    endpoint_url: str,
    model: str,
    headers: Optional[dict] = None,
    owner: Optional[str] = None,
):
    """Send all memories to the LLM for deduplication and consolidation.

    - Merges near-duplicate entries
    - Rewrites vague entries to be concise
    - Removes junk / non-personal entries
    - Rebuilds the vector index afterwards

    Safe to call manually or from the automatic trigger in extract_and_store.
    Errors are logged, never raised.
    """
    # `P13-04`. Bound before the `try`, and written on **every** return below,
    # for the reason `B61` gives about `engine`: a field present on some paths
    # and absent on others makes every reader invent a default, and the default
    # is the answer nobody measured. A run that faded nine memories and then
    # failed to parse the model's reply still faded nine memories.
    faded = []
    try:
        from src.llm_core import llm_call_async

        # `P13-04`. The decay sweep, first, and deliberately not in a pass of
        # its own. The audit is already the pass whose job is "keep the store
        # from becoming noise" — the phase preamble's own words for why `P13`
        # exists — it is already owner-scoped, it is already the button a
        # person presses, and a second maintenance sweep beside it would be
        # `Law 14` wearing a cron job. It runs BEFORE the tidy fingerprint
        # below, because a store that is "already tidy" is precisely the one
        # nothing has touched in months and it must still be able to fade.
        #
        # No LLM is involved: this is arithmetic over dates, so it still works
        # on the run where the model is down and the tidy half returns an
        # error.
        # `B1598`. In a worker thread: it rewrites the store and records each
        # archive as an event row, and `POST /api/memory/audit` awaits this on
        # the event loop.
        faded = await asyncio.to_thread(_sweep_faded, memory_manager, owner, memory_vector)

        owned = memory_manager.load(owner=owner)
        # `P13-09`. The audit reads the LIVE set only. What a previous pass
        # merged away is kept on the record (see below) and must not be sent
        # back to the model — re-auditing an archive would resurrect it as a
        # "duplicate" of the entry that replaced it, and it would also make the
        # tidy fingerprint below never match, so every call would spend a full
        # LLM round discovering nothing had changed.
        archived = [m for m in owned if m not in live_memories(owned)]
        existing = live_memories(owned)
        if not existing:
            logger.info("Memory audit: nothing to audit")
            return {"before": 0, "after": 0, "archived": len(faded)}

        before_count = len(existing)

        # Skip the LLM call entirely when this exact set of memories was
        # already audited — the previous tidy left them in a clean state
        # and nothing has changed since. Returns instantly so the UI shows
        # "Already clean" without spending 30-120s on a wasted LLM round.
        # The fingerprint includes id+text+category; any add/edit/delete
        # invalidates it and the audit runs normally.
        current_fp = _fingerprint_entries(existing)
        last_state = _load_tidy_state(memory_manager).get(owner or "") or {}
        if last_state.get("fingerprint") == current_fp:
            logger.info("Memory audit: state unchanged since last tidy — skipping LLM")
            return {
                "before": before_count,
                "after": before_count,
                "already_tidy": True,
                # `P13-04`. Reported on the short-circuit too. A pass that
                # faded nine memories and skipped the LLM did something, and
                # returning `already_tidy` alone would tell the person nothing
                # happened on the run where the most happened.
                "archived": len(faded),
            }

        # Build payload: list of {id, text, category} for the LLM
        memory_payload = [
            {"id": m["id"], "text": m["text"], "category": m.get("category", "fact")}
            for m in existing
        ]

        audit_messages = [
            {"role": "system", "content": AUDIT_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(memory_payload, ensure_ascii=False)},
        ]

        raw = await llm_call_async(
            endpoint_url,
            model,
            audit_messages,
            temperature=0.1,
            # 16384 (was 2000): the deduped list of all memories can be large,
            # and a reasoning model spends tokens thinking first — 2000 truncated
            # the JSON so it never parsed ("bad_json").
            max_tokens=16384,
            headers=headers,
            # Bound the call so the Tidy whirlpool can't spin indefinitely on a
            # slow/large generation.
            timeout=120,
        )

        # Parse the JSON list, tolerating reasoning-model noise: <think> blocks,
        # markdown fences, leading prose, and trailing commas.
        import re as _re
        from src.text_helpers import strip_closed_think_blocks
        text = (raw or "").strip()
        text = strip_closed_think_blocks(text).strip()

        def _loads_list(s):
            if not s:
                return None
            for cand in (s, _re.sub(r',(\s*[}\]])', r'\1', s)):
                try:
                    v = json.loads(cand)
                    if isinstance(v, list):
                        return v
                except Exception:
                    continue
            return None

        cleaned = _loads_list(text)
        if cleaned is None:
            # Possessive `\s*+` (`B1917`): handing the fence's whitespace back
            # to the body when no closing fence follows only rescanned the
            # same tail, once for every space it held.
            _m = _re.search(r'```(?:json)?\s*+\n?([\s\S]*?)```', text)
            if _m:
                cleaned = _loads_list(_m.group(1).strip())
        if cleaned is None:
            _a, _b = text.find('['), text.rfind(']')
            if _a >= 0 and _b > _a:
                cleaned = _loads_list(text[_a:_b + 1])
        if cleaned is None:
            logger.error(f"Memory audit returned non-JSON: {text[:300]}")
            return {"before": before_count, "after": before_count,
                    "archived": len(faded), "error": "bad_json"}

        # Build lookup of original entries by ID so we can preserve metadata
        originals = {m["id"]: m for m in existing}

        final_entries = []
        claimed_merges = {}      # survivor id -> ids the model says it absorbed
        claimed_conflicts = []   # (id, id) pairs the model says disagree
        for item in cleaned:
            if not isinstance(item, dict):
                continue
            mid = item.get("id", "")
            new_text = item.get("text", "").strip()
            if not new_text:
                continue

            if mid in originals:
                # Preserve original metadata, update text + category
                entry = originals[mid].copy()
                entry["text"] = new_text
                if item.get("category"):
                    entry["category"] = item["category"]
            else:
                # ID not found — skip to avoid inventing entries
                logger.debug(f"Audit returned unknown id {mid}, skipping")
                continue

            # `P13-09`. Both are claims about ids, and a model that answers
            # with an id it invented must be ignored rather than believed —
            # the same discipline `_verified_quote` applies to a citation.
            #
            # The check for that is NOT here, and that is deliberate. Every
            # claim below is resolved against `by_id` (the entries that
            # survived) or refused by `attach_edge`, so an `id in originals`
            # test at this point cannot change any answer — mutation testing
            # proved it: inverting it changed nothing. A branch that cannot
            # change an answer is deleted rather than tested around, which is
            # what `P13-14`'s `cutoff`, `P13-15`'s `sessions <= 1` guard and
            # `B62`'s seven stemmer rules each concluded. What survives is the
            # type test, which is load-bearing: a non-string id is unhashable
            # or unorderable and would raise rather than be ignored.
            for merged_id in (item.get("merged_from") or []):
                if isinstance(merged_id, str):
                    claimed_merges.setdefault(mid, []).append(merged_id)
            for other_id in (item.get("contradicts") or []):
                if isinstance(other_id, str):
                    claimed_conflicts.append((mid, other_id))

            final_entries.append(entry)

        after_count = len(final_entries)

        # Safety net against catastrophic over-deletion. A conservative tidy
        # should never wipe out half the store in one pass — if the model
        # returned far fewer entries than it was given (over-consolidation, a
        # dropped/truncated list, or it ignored ids), treat it as a misfire and
        # DON'T save. Better to no-op than to silently lose memories.
        #
        # `B640`, found while writing `P13-09`'s tests. The `>= 8` floor left
        # every small store unguarded, and "small" is a person's first weeks
        # with the product: a reply that parsed as a list but named no id the
        # store recognises produced `final_entries == []`, which sailed past
        # this check and saved an empty store over a real one. The write is
        # atomic, so the loss was durable. A tidy that would remove EVERYTHING
        # is a misfire at any size — there is no corpus for which "all of it
        # was junk" is the likely reading of a model's answer.
        if before_count > 0 and after_count == 0:
            logger.warning(
                "Memory audit returned nothing usable for %d entries — refusing "
                "as unsafe, keeping originals", before_count)
            return {"before": before_count, "after": before_count,
                    "archived": len(faded), "error": "unsafe_removal"}
        if before_count >= 8 and after_count < before_count * 0.5:
            logger.warning(
                f"Memory audit would cut {before_count} -> {after_count} "
                f"(>50% removed) — refusing as unsafe, keeping originals"
            )
            return {"before": before_count, "after": before_count,
                    "archived": len(faded), "error": "unsafe_removal"}

        # ── `P13-09`: record the consolidation instead of performing it quietly ──
        #
        # Everything above this point is unchanged: the model returned a list,
        # and whatever it did not return was deleted. That deletion is the
        # "picking a winner quietly" the row is about — the pass located a
        # duplicate precisely, chose which copy to keep, and left no trace of
        # either the choice or the corroboration it had just observed. Same
        # defect class as `P13-15`, where the moment a fact was confirmed was
        # the moment the observation was discarded.
        by_id = {e["id"]: e for e in final_entries}
        explicit_survivor = {}
        for survivor_id, merged_ids in claimed_merges.items():
            for merged_id in merged_ids:
                explicit_survivor.setdefault(merged_id, survivor_id)

        superseded = []
        for original in existing:
            if original["id"] in by_id:
                continue
            survivor = by_id.get(explicit_survivor.get(original["id"]))
            if survivor is None:
                # The model dropped this id without saying what absorbed it,
                # which is what a model too small to follow the extended schema
                # will always do. Look for the survivor the same way the
                # extractor's own dedupe does (`Law 14` — `_text_duplicate_of`
                # already answers "which memory does this restate", and it
                # answers it here too). No near-duplicate survives means this
                # was a removal rather than a merge, and removal is still
                # removal.
                survivor = _text_duplicate_of(original.get("text", ""), final_entries)
            if survivor is None:
                continue
            _absorb(survivor, original)
            attach_edge(survivor, EDGE_SUPERSEDES, original["id"], originals,
                        note="merged by the memory audit")
            # Kept, not deleted. `supersedes` already stops it surfacing in
            # every search (`P13-02`), so consolidation still consolidates —
            # what changes is that the copy the audit chose against is still
            # there to be read, corrected or restored, and the record says
            # which entry replaced it.
            archived_copy = dict(original)
            archived_copy["superseded_by"] = survivor["id"]
            superseded.append(archived_copy)

        conflicts = 0
        for left, right in claimed_conflicts:
            if left in by_id and right in by_id:
                if attach_edge(by_id[left], EDGE_CONTRADICTS, right, by_id,
                               note="flagged as incompatible by the memory audit"):
                    conflicts += 1

        if superseded or conflicts:
            logger.info(
                "Memory audit: %d entries superseded rather than deleted, "
                "%d contradictions recorded", len(superseded), conflicts)

        # Merge audited entries back with other users' entries
        if owner:
            # Strict load: the merge below reconstructs the whole file. If this
            # degraded to [] we would save only this owner's audited slice and
            # destroy every other tenant's memories.
            try:
                all_entries = memory_manager.load_all_for_update()
            except MemoryStoreUnreadable as e:
                logger.error("Aborting memory audit save, store unreadable: %s", e)
                return {
                    "before": before_count,
                    "after": before_count,
                    "archived": len(faded),
                    "error": "store_unreadable",
                }
            audited_ids = {e["id"] for e in final_entries}
            other_entries = [e for e in all_entries if e.get("owner") != owner and (e.get("owner") is not None)]
            # Also keep legacy entries that weren't part of this audit
            for e in all_entries:
                if e.get("owner") is None and e["id"] not in audited_ids and e["id"] not in {o["id"] for o in other_entries}:
                    other_entries.append(e)
            saved_entries = final_entries + superseded + archived + other_entries
        else:
            saved_entries = final_entries + superseded + archived
        memory_manager.save(saved_entries)
        logger.info(
            "Memory audit complete: %d -> %d entries (%d superseded and kept, "
            "%d removed)",
            before_count, after_count, len(superseded),
            before_count - after_count - len(superseded),
        )

        # Rebuild vector index from the full saved set, not just this owner's
        # slice — otherwise the shared collection is wiped of every other
        # owner's entries until they happen to run their own audit.
        #
        # `P13-09`: the LIVE set of that, though. A superseded memory that
        # stayed in the index would still be returned by
        # `MemoryVectorStore.find_similar`, which is what the extractor's first
        # dedupe gate calls — so the next time the person stated the fact, the
        # restatement would be credited to the archived copy and the live one
        # would never hear about it. The scorer filters them out anyway
        # (`P13-02`); this stops them being found by the path that does not go
        # through the scorer at all.
        if memory_vector and memory_vector.healthy:
            memory_vector.rebuild(live_memories(saved_entries))

        # Persist the post-tidy fingerprint so the next call short-circuits
        # if nothing has changed in the meantime.
        _save_tidy_state(memory_manager, owner, _fingerprint_entries(final_entries))

        return {
            "before": before_count,
            "after": after_count,
            # Additive. `before - after` has always meant "stopped surfacing";
            # what is new is that most of that is now recoverable rather than
            # gone, and a caller that reports "12 removed" when 11 of them are
            # one click from being restored is telling a person something
            # frightening and false.
            "superseded": len(superseded),
            "contradictions": conflicts,
            # `P13-04`. Its own number and never folded into `removed`, for the
            # reason `superseded` is its own number: `before - after` has one
            # meaning and "stopped surfacing because a person's attention moved
            # on" is a different event from "merged into another entry". The
            # fade happened before `before_count` was taken, so it is not in
            # that arithmetic at all — which is the honest place for it, since
            # an archived memory is one click from being back.
            "archived": len(faded),
        }

    except Exception as e:
        logger.error(f"Memory audit failed: {e}")
        return {"error": str(e), "archived": len(faded)}
