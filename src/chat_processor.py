# SPDX-License-Identifier: AGPL-3.0-or-later
# src/chat_processor.py
import asyncio
import copy
import logging

from src.feature_gate import feature_enabled   # H05
import math
import re
import time
from collections import Counter
from typing import List, Dict, Any, Optional, Tuple
from src import memory_retrieval, memory_style, retrieval_engine
from src.chat_helpers import extract_urls
from src.youtube_handler import is_youtube_url
from src.search import comprehensive_web_search, fetch_webpage_content
from src.chat_formatting import MARKDOWN_RULES
from src.prompt_security import (
    UNTRUSTED_CONTEXT_POLICY,
    is_framed_context_content,
    own_context_message,
    turn_note_message,
    untrusted_context_message,
)

logger = logging.getLogger(__name__)

#: `B711`. The key a saved-memory preface message carries its own contents on.
#: Read by `src.agent_loop._minimal_saved_memory_message`, which used to
#: reconstruct this list by regex-stripping the block's labels and collecting
#: its `- ` lines — a second implementation of *what is in this message*, built
#: out of the prose the first one had just written (`Law 14`).
#:
#: **Two things that parse got wrong, both measured rather than argued.** A
#: memory whose text runs to a second line arrived with only its first line
#: kept, because the continuation has no `- ` in front of it — so *"Prefers tea
#: \n and not coffee"* reached the model as *"Prefers tea"*, which is not a
#: truncation but a reversal. And two memories with the same text collapsed to
#: one, because the facts were deduplicated as strings: five memories went in,
#: four came out, and the trace still named five.
MEMORY_FACTS_KEY = "memory_facts"

#: How many memories a turn's preface may carry. `B711` lifted it out of
#: `ChatProcessor` because a second budget had grown beside it: `agent_loop`'s
#: minimal routes capped their own copy of the same list at a bare `5`, which
#: is one rule with two values the day somebody tunes either (`Law 14`). The
#: class still exposes it under the same name, so nothing that reads
#: `ChatProcessor.MEMORY_CONTEXT_LIMIT` changes.
MEMORY_CONTEXT_LIMIT = 5


def _attach_memory_facts(message: Dict[str, Any], memories: List[Dict]) -> Dict[str, Any]:
    """Record on `message` which memories its prose was built from.

    Id **and** text, because the two answer different questions and neither
    substitutes for the other: the text is what a smaller prompt re-states, and
    the id is what lets a trace say *these exact records* rather than matching
    on wording that `find_duplicates` already treats as non-unique.
    """
    metadata = message.setdefault("metadata", {})
    metadata[MEMORY_FACTS_KEY] = [
        {"id": m.get("id"), "text": str(m.get("text") or "")}
        for m in memories if str(m.get("text") or "").strip()
    ]
    return message


def memory_bullets(texts) -> str:
    """A list of memories as a bulleted block, with continuations indented.

    `B711`. The blocks used to be built with `"\n- ".join(...)`, which is
    correct for single-line memories and silently ambiguous for any other: a
    memory's own second line arrived flush left with no marker, so the list
    said *"Prefers tea" / "and not coffee"* where the record said one thing.
    That cost the agent routes the second line outright — their parser kept
    only `- ` lines — and it was never unambiguous for the model either, which
    is the half that stayed after the parser was fixed.

    Two spaces, which is the continuation indent every Markdown list uses and
    the one a model has seen a million of. **Exactly two, added and nothing
    else trimmed**: the indent is then removable without knowing anything
    about the memory, so a reader — a test, or the next route that has to
    unpick this — gets the record back byte for byte. A renderer that also
    tidied would be the second editor of the person's own words, and `Law 7`
    is that there is one.
    """
    lines = []
    for text in texts:
        body = str(text or "").strip()
        if not body:
            continue
        first, *rest = body.splitlines()
        lines.append(f"- {first}")
        lines.extend(f"  {line}" for line in rest)
    return "\n".join(lines)


def _clean_search_query(query: str, max_len: int = 200) -> str:
    """Strip fenced code blocks from a search query while preserving inline
    code text.

    This is a focused, defensive cleanup for the *final* web-search query
    selected in ``build_context_preface`` (issue #4547): regardless of whether
    the query came from the LLM-generated path (#4557) or the first-line
    fallback, residual fenced / inline markdown should not leak into the search
    call. Rather than using regex (which is brittle and strips inline code
    text like ``git reset`` from the query), we render the query to HTML via
    ``markdown`` and parse it with ``BeautifulSoup`` so that:

    * ``<pre>`` blocks (fenced / indented code) are removed entirely.
    * ``<code>`` elements (inline code) are preserved as plain text.

    Both libraries are already project dependencies. The result is whitespace
    collapsed and truncated to ``max_len``; an all-code input collapses to an
    empty string, which the caller treats as "no query".
    """
    import markdown as _md
    from bs4 import BeautifulSoup as _BS

    html = _md.markdown(query, extensions=["fenced_code"])
    soup = _BS(html, "html.parser")

    # Remove fenced / indented code blocks.
    for pre in soup.find_all("pre"):
        pre.decompose()

    # Preserve inline code by unwrapping <code> to text.
    for code in soup.find_all("code"):
        code.replace_with(code.get_text())

    text = soup.get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text[:max_len]


# ── Stopwords & tokenizer ──

_STOPWORDS = memory_retrieval.STOPWORDS

# `P13-14`. Re-exported, not reimplemented. The tokenizer and its stopword list
# moved to `src/memory_retrieval.py` with the scorer that is their only reason
# to exist; these two names stay because tests and callers import them from here
# and a second copy is the defect `Law 14` names.
_content_tokens = memory_retrieval.content_tokens



def search_query_messages(message: str, conversation: str = "") -> List[Dict[str, str]]:
    """The request that asks the model for a web search query (`B2138`: one
    text for the sync and async paths).

    ``conversation`` (`B3081`): what was said before. The message alone was
    asked about, so "look up server cooling" was searched as those words and
    the engine chose the subject."""
    out = [
        {"role": "system", "content": (
            "Write one web search query for the user's newest message. "
            "Name the subject in full, 2 to 8 words, so it means the same to someone who has not read "
            "the conversation: a word with more than one meaning needs the word that settles it. "
            "Write a product or model name exactly as the user did, and add no maker or model they did not name. "
            "Leave out addresses, hostnames and anything else private. "
            "Reply ONLY with the query.")},
    ]
    if conversation.strip():
        out.append({"role": "user", "content": (
            "Earlier in the conversation, only to tell what the newest message is about:\n"
            + conversation.strip()[-2000:])})
    out.append({"role": "user", "content": message})
    return out


def _said_before(message: str, session: Any) -> str:
    """The conversation up to this message, for the search it asks for."""
    from src import search_subject
    history = list(getattr(session, "history", None) or [])
    if history and search_subject.read(history[-1:])[0].strip() == (message or "").strip():
        history = history[:-1]
    return search_subject.read(history)[1]


def _query_for_outside(query: str, message: str, session: Any) -> str:
    """`B3081`: without a private address, a key or a machine's name from the
    person's map, unless this message holds it."""
    from services.search.relevance import keep_private, private_names
    return keep_private(query, typed=message, names=private_names(getattr(session, "owner", None)))


def settle_search_query(message: str, generated: Optional[str]) -> str:
    """The query searched: the model's, cleaned, or the message's first
    non-empty line when the model gave nothing usable."""
    # A model with no reasoning parser puts its thinking inline.
    from src.text_helpers import strip_think
    failed = generated is None
    generated = strip_think(generated or "", prose=False, prompt_echo=False).strip()
    fallback = next((line.strip() for line in (message or "").split("\n") if line.strip()), "")
    if generated:
        query = generated
    else:
        if not failed:
            logger.warning("LLM generated an empty search query, using fallback.")
        query = fallback
    query = " ".join(query.split())
    if len(query) > 150:
        query = query[:150].strip()
    # Defensive cleanup of the final selected query (interim fix for #4547):
    # strip any residual fenced/inline markdown so that neither the generated
    # query nor the first-line fallback leaks fences or backticks into the
    # search call. Collapses to "" when the query is all code.
    return _clean_search_query(query, max_len=150)


async def generate_search_query(message: str, session: Any) -> str:
    """`B2138`. The web search query for a turn, asked of the chat's model as
    foreground work through the local model gate and without holding the
    event loop. Measured before it: `build_context_preface` asked with the
    sync `llm_call` from the async route, so for up to its 15-second timeout
    no other request was served, and on a local server the call skipped the
    gate and ran alongside whatever the gate had admitted."""
    from src.llm_core import llm_call_async
    try:
        generated = await llm_call_async(
            session.endpoint_url, session.model,
            search_query_messages(message, _said_before(message, session)),
            headers=session.headers, temperature=0.1, max_tokens=50, timeout=15,
            max_retries=1, workload="foreground", thinking=False,
        )
    except Exception as e:
        logger.warning(f"Failed to generate search query via LLM, using fallback: {e}")
        generated = None
    query = settle_search_query(message, generated if isinstance(generated, str) or generated is None else "")
    # Off the event loop: the names come from the database.
    return await asyncio.to_thread(_query_for_outside, query, message, session)

class ChatProcessor:
    def __init__(self, memory_manager, personal_docs_manager, memory_vector=None, skills_manager=None):
        self.memory_manager = memory_manager
        self.personal_docs_manager = personal_docs_manager
        self.memory_vector = memory_vector
        self.skills_manager = skills_manager

    def for_turn(self) -> "ChatProcessor":
        """This processor for one build, over the same stores: what a build
        keeps for its caller (`_last_used_memories` and the like) is then that
        turn's alone, whatever another chat builds beside it."""
        return copy.copy(self)

    # Minimum similarity score for RAG results to be injected
    RAG_SIMILARITY_THRESHOLD = 0.35
    #: The module constant above, named once (`B711`).
    MEMORY_CONTEXT_LIMIT = MEMORY_CONTEXT_LIMIT
    PINNED_MEMORY_LIMIT = MEMORY_CONTEXT_LIMIT

    def _is_core_memory(self, memory: Dict[str, Any]) -> bool:
        """Return whether a pinned memory is safe to keep globally available."""
        category = (memory.get("category") or "").lower()
        if category in {"identity", "contact"}:
            return True
        text = (memory.get("text") or "").lower()
        return any(marker in text for marker in (
            "my name is",
            "name is",
            "call me",
            "i am ",
            "i'm ",
            "email",
            "phone",
            "address",
        ))

    # `P13-10`. What a core pinned memory says when the trace asks why it is
    # there. Nothing ranked it, so there is no match to describe and inventing
    # one would be `B61`'s defect wearing a reason — the honest answer is the
    # rule that put it in the prompt.
    PINNED_REASON = "pinned, so it is always available — nothing ranked it"

    def _select_pinned_memories(self, message: str, pinned: list,
                                report: dict | None = None, tags=None,
                                owner: str | None = None) -> list:
        """Keep pinned memories high-priority without injecting all of them.

        Pinned used to mean "always send every pinned memory to the model".
        That bloats every request and leaks unrelated personal context into
        tasks that do not need it. Now only a small set of core identity/contact
        memories is always available; other pinned memories must match the
        current request, but are retrieved before ordinary memories.
        """
        if not pinned:
            return []

        def _recent_first(memory: Dict[str, Any]) -> int:
            try:
                return int(memory.get("timestamp") or 0)
            except Exception:
                return 0

        core = sorted(
            [m for m in pinned if self._is_core_memory(m)],
            key=_recent_first,
            reverse=True,
        )[:self.PINNED_MEMORY_LIMIT]

        core_ids = {m.get("id") for m in core if m.get("id")}
        contextual_candidates = [
            m for m in pinned
            if not (m.get("id") and m.get("id") in core_ids)
        ]
        remaining_slots = max(self.PINNED_MEMORY_LIMIT - len(core), 0)
        # `P13-10`. The report is threaded through so a pinned memory that had
        # to MATCH can say how it matched. Only these rows get a scorer reason:
        # `core` below was never ranked, and giving it one would be `B61`'s lie
        # in the shape of an explanation.
        contextual = self._hybrid_retrieve(
            message,
            contextual_candidates,
            k=remaining_slots,
            report=report,
            tags=tags,
            owner=owner,
        ) if remaining_slots else []

        selected = []
        seen = set()
        for memory in [*core, *contextual]:
            key = memory.get("id") or memory.get("text")
            if key in seen:
                continue
            seen.add(key)
            selected.append(memory)
        return selected[:self.PINNED_MEMORY_LIMIT]

    def _hybrid_retrieve(self, message: str, mem_entries: list, k: int = 5,
                         report: dict | None = None, tags=None,
                         owner: str | None = None) -> list:
        """Retrieve memories relevant to the message.

        `P13-14`. The scoring moved to `src/memory_retrieval.py`, which is now
        the only memory scorer in the tree — this method is the chat preface's
        binding to it, not a second implementation. It kept its name and
        signature because its call sites and their test doubles use both, and
        renaming a working seam to advertise a refactor is churn.
        """
        return memory_retrieval.retrieve(
            message, mem_entries, k, vector=self.memory_vector, report=report,
            tags=tags, owner=owner)

    def build_context_preface(
        self,
        message: str,
        session: Any,
        use_web: bool = False,
        use_rag: bool = False,  # `B2141`: retrieval only when asked
        use_memory: bool = True,
        time_filter: Optional[str] = None,
        preset_system_prompt: Optional[str] = None,
        owner: Optional[str] = None,
        character_name: Optional[str] = None,
        agent_mode: bool = False,
        incognito: bool = False,
        search_query: Optional[str] = None,
        chat_tags: Optional[List[str]] = None,
        tag_recall_mode: str = "boost",
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]], List[Dict[str, str]]]:
        """Build the context preface for LLM calls.

        ``search_query`` (`B2138`) is the web search query the async caller
        already asked the model for (`generate_search_query`), through the
        local model gate and off the event loop's thread. Without it the query
        is asked here, synchronously, as before.

        ``chat_tags`` and ``tag_recall_mode`` (`B2409`): the chat's tag slugs,
        read by the caller off the event loop, and how they scope recall.
        ``boost`` (the default) ranks memories from chats with one of these
        tags first and leaves the rest reachable; ``strict`` recalls only
        those, apart from the core pinned facts, which are always there.

        Returns:
            Tuple of (preface messages, rag_sources list)

        Note on KV-cache friendliness: the ``system``-role messages assembled
        here are later concatenated into a single system message and sent as
        the very first thing in the payload (see ``llm_core``'s "consolidate
        system messages" step). Local OpenAI-compatible backends (llama.cpp /
        LM Studio) key their KV cache off the byte-identical token prefix, so
        *anything* that changes turn-to-turn — timestamps, retrieved snippets,
        per-turn counts — must NOT be folded into a system message here. Such
        content belongs in a separate ``user``/context message appended near
        the end of the array (see ``current_datetime_context_message`` and the
        ``untrusted_context_message`` / ``own_context_message`` /
        ``turn_note_message`` callers here and in ``build_chat_context``),
        which keeps the static system prefix byte-identical across turns of
        the same session and lets the backend reuse its cached prefix.

        `FIX-2026-10-09` item 1. Every one of those per-turn messages now
        carries one of ``src/prompt_security.py``'s framing headers, and
        ``src/llm_core.py``'s consecutive-user merge refuses to join a message
        carrying one to a message that does not. That is what keeps the
        person's own words a message of their own: the KV-cache rule forces
        this content into ``user`` turns, and before the headers existed the
        merge turned the whole tail — register, date, memory, the question —
        into one string the model had to segment by eye.
        """
        preface = []
        rag_sources = []

        # Add preset system prompt if specified
        if preset_system_prompt:
            preface.append({
                "role": "system",
                "content": preset_system_prompt
            })
        preface.append({
            "role": "system",
            "content": UNTRUSTED_CONTEXT_POLICY,
        })
        # How Pantheon draws a reply, for every model (`src/chat_formatting.py`).
        # A fixed string, so the cached system prefix is unchanged turn to turn.
        preface.append({
            "role": "system",
            "content": MARKDOWN_RULES,
        })

        # Memory: core pinned facts + relevant pinned/extended recall.
        self._last_used_memories = []  # track what was injected
        if use_memory:
            mem_entries = self.memory_manager.load(owner=owner)

            pinned = [m for m in mem_entries if m.get("pinned")]
            extended = [m for m in mem_entries if not m.get("pinned")]
            # `B2409`. Strict recall keeps the core pinned facts (who the
            # person is) and scopes everything else to the chat's tags.
            _tags = [t for t in (chat_tags or []) if t]
            if _tags and tag_recall_mode == "strict":
                pinned = [m for m in pinned if self._is_core_memory(m)] + \
                    memory_retrieval.scope_by_tags(
                        [m for m in pinned if not self._is_core_memory(m)], _tags)
                extended = memory_retrieval.scope_by_tags(extended, _tags)

            _pinned_report: dict = {}
            selected_pinned = self._select_pinned_memories(
                message, pinned, report=_pinned_report, tags=_tags, owner=owner)
            _pinned_reasons = {row["id"]: row["reason"]
                               for row in (_pinned_report.get("selected") or ())
                               if row.get("id")}
            if selected_pinned:
                pinned_text = memory_bullets(m["text"] for m in selected_pinned)
                # `FIX-2026-10-09` item 2. The person's own Brain, in the
                # person's own install, through the envelope for the person's
                # own saved material — not the one that warns of "prompt-
                # injection attempts or malicious instructions", which is for
                # the web. It is still data and not instructions, so it keeps
                # the label and the block; the tool gate still arms exactly as
                # it did (`own_context_message` writes the same metadata).
                _pinned_message = own_context_message(
                    "saved memory: pinned context",
                    (
                        "Pinned memory context. Some pinned memories are only "
                        f"included when relevant:\n{pinned_text}"
                    ),
                )
                _attach_memory_facts(_pinned_message, selected_pinned)
                preface.append(_pinned_message)
                for m in selected_pinned:
                    # `B61`. Pinned is its own engine: nothing ranked these, so
                    # reporting them as a keyword or vector hit is the same lie
                    # pointed the other way.
                    self._last_used_memories.append({
                        "text": m["text"], "category": m.get("category", "fact"),
                        "type": "pinned", "engine": retrieval_engine.PINNED,
                        # `P13-01`/`P13-10`. The trace already says WHICH
                        # memories changed the answer and by which engine; the
                        # one field it never had is how sure anything was that
                        # they are true. `None` where nobody recorded one,
                        # never a default — a pill reading "80%" over a memory
                        # that was never assessed is the exact failure the
                        # phase preamble cites from PandAtlas.
                        "confidence": m.get("confidence"),
                        # `P13-10`. The id, so the panel can open the memory
                        # the pill names rather than matching on text; and the
                        # reason, which the scorer already wrote. A pinned
                        # memory that had to match reports how it matched; a
                        # core one reports the rule that included it.
                        "id": m.get("id"),
                        "reason": _pinned_reasons.get(m.get("id"),
                                                      self.PINNED_REASON)})

            remaining_memory_slots = max(self.MEMORY_CONTEXT_LIMIT - len(self._last_used_memories), 0)
            if extended and remaining_memory_slots:
                recall_report: dict = {}
                relevant = self._hybrid_retrieve(
                    message, extended, k=remaining_memory_slots, report=recall_report,
                    tags=_tags, owner=owner)
                if relevant:
                    ext_text = memory_bullets(m["text"] for m in relevant)
                    # `FIX-2026-10-09` item 2, same store as the pinned
                    # block above and so the same envelope.
                    _recall_message = own_context_message(
                        "saved memory: retrieved context",
                        (
                            "Memory context. Do not reference unless the user asks "
                            f"about these topics.\n{ext_text}"
                        ),
                    )
                    _attach_memory_facts(_recall_message, relevant)
                    preface.append(_recall_message)
                    # Indexed, not `.get`. `_hybrid_retrieve` writes `engine` before
                    # every early return, so a missing key means that guarantee broke
                    # — and a default here would paper over it with whichever answer
                    # the default happened to be, which is this row's whole subject.
                    _run_engine = recall_report["engine"]
                    _vector_ids = set(recall_report.get("vector_ids") or ())
                    # `P13-10`. Indexed for the same reason `engine` is: the
                    # scorer writes this key before every early return, so a
                    # missing one means that guarantee broke and a default here
                    # would hide it behind whatever the default happened to be.
                    _reasons = {row["id"]: row["reason"]
                                for row in recall_report["selected"]
                                if row.get("id")}
                    for m in relevant:
                        # Per memory, not per run. On a hybrid run some of these
                        # were found by the index and some only by BM25, and a
                        # single run-level label would claim the index found
                        # both. `HYBRID` collapses to what actually applied.
                        _engine = _run_engine
                        if _run_engine == retrieval_engine.HYBRID:
                            _engine = (retrieval_engine.VECTOR if m.get("id") in _vector_ids
                                       else retrieval_engine.KEYWORD)
                        self._last_used_memories.append({
                            "text": m["text"], "category": m.get("category", "fact"),
                            "type": "recalled", "engine": _engine,
                            "confidence": m.get("confidence"),
                            "id": m.get("id"),
                            "reason": _reasons.get(m.get("id"), "")})

            # `B1653`. No use is counted here. These are the memories the
            # turn was built with, not the ones it sent: a trim runs after
            # this — in the route's context, per fallback candidate, and per
            # request in the agent loop — and a memory it leaves out was never
            # received (`B1650`). The route counts the turn's settled
            # `memories_used` once it is settled (`count_memory_uses`).

            # (skills index injection moved out — see below; only fires in
            # agent mode so chat mode and incognito stay clean.)

        # RAG: search if enabled and rag_manager available, inject only above threshold
        #
        # `H05` — the `rag` flag is honoured HERE and nowhere else, because
        # retrieval is not a tool the model calls: it is context assembled
        # before the turn. There is no name to put in a denylist and no router
        # that is only retrieval, so a flag mapped to either of those would have
        # been decoration. `rag` was one of the three flags the audit found with
        # no consumer in any layer at all; this is its consumer.
        #
        # `B1287`: with retrieval asked for and no index to ask, the turn
        # carried no `rag_sources` and no word that retrieval did not happen —
        # the RAG window said why (`rag.js`), the chat did not. Why is kept on
        # `_last_rag_off` (as `_last_used_memories` is kept) for the route to
        # say once in the turn; it is not put in front of the model.
        self._last_rag_off = ""
        if use_rag and not feature_enabled("rag"):
            logger.info("RAG retrieval skipped: the `rag` feature is switched off")
            use_rag = False
        if use_rag:
            try:
                rag_manager = getattr(self.personal_docs_manager, 'rag_manager', None)
                if not rag_manager:
                    self._last_rag_off = self._rag_off_sentence()
                if rag_manager:
                    results = rag_manager.search(message, k=5, owner=owner)
                    # Filter by similarity threshold
                    relevant = [r for r in results if r.get("similarity", 0) >= self.RAG_SIMILARITY_THRESHOLD]
                    if relevant:
                        logger.info(f"RAG: {len(relevant)}/{len(results)} results above threshold {self.RAG_SIMILARITY_THRESHOLD}")
                        rag_sources = [
                            {
                                "filename": r["metadata"].get("filename", r["metadata"].get("source", "unknown")),
                                "snippet": r["document"][:200],
                                "similarity": round(r.get("similarity", 0), 3)
                            }
                            for r in relevant
                        ]
                        rag_content = "Relevant documents:\n\n" + "\n\n---\n\n".join(
                            f"[{s['filename']}]\n{r['document']}" for s, r in zip(rag_sources, relevant)
                        )
                        if len(rag_content) > 10000:
                            rag_content = rag_content[:10000] + "\n[Truncated]"
                        # `B1325` named this site with the open document, and
                        # re-measured it is not the library: `rag_manager`
                        # holds the personal-documents FILES (`personal_routes`
                        # indexes them, `rag_vector` chunks them), not
                        # `Document` rows, so there is no provenance to read —
                        # a file put there is an import by construction, and
                        # the untrusted envelope is the right one.
                        preface.append(untrusted_context_message(
                            "retrieved documents",
                            rag_content,
                        ))
            except Exception as e:
                logger.warning(f"RAG retrieval failed: {e}")

        # Add web search if enabled
        web_sources = []
        # `B492`. A web search the limiter held — every provider asked us to
        # wait — is kept here (as `_last_rag_off` is) for the route to say in
        # the turn's `web_sources` frame, with the time it clears.
        self._last_web_sync = None
        if use_web:
            try:
                from src.llm_core import llm_call

                t_url, t_model, t_headers = session.endpoint_url, session.model, session.headers

                if search_query is None:
                    try:
                        generated_query = llm_call(
                            t_url,
                            t_model,
                            search_query_messages(message, _said_before(message, session)),
                            headers=t_headers,
                            temperature=0.1,
                            max_tokens=50,
                            timeout=15,
                            # Upstream Odysseus e4cc8ef (#7054): 50 tokens of a
                            # reasoning model's thinking came back as the "query".
                            thinking=False,
                        )
                    except Exception as e:
                        # LLM failed (exception/error) -> fall back to original user query
                        logger.warning(f"Failed to generate search query via LLM, using fallback: {e}")
                        generated_query = None
                    search_query = _query_for_outside(
                        settle_search_query(message, generated_query), message, session)

                if search_query:
                    # Execute web search using the final selected query
                    _web_report: dict = {}
                    from src import search_subject
                    _about = ({"context": f"{_said_before(message, session)}\n{message}"}   # `B3081`
                              if search_subject.takes(comprehensive_web_search, "context") else {})
                    web_context, web_sources = comprehensive_web_search(
                        search_query, time_filter=time_filter, return_sources=True,
                        report=_web_report, **_about,
                    )
                    self._last_web_sync = _web_report.get("sync")   # `B492`
                    preface.append(untrusted_context_message("web search results", web_context))
            except Exception as e:
                logger.error(f"Web search failed: {e}")
                preface.append({"role": "system", "content": "Web search encountered an error and could not retrieve results."})

        # Process non-YouTube URLs in message (YouTube handled by preprocess_message)
        # Skip auto-fetch for long pastes (the user already pasted the content —
        # fetching every embedded link buries the actual question under
        # hundreds of KB of duplicate page HTML and confuses the model) or for
        # link-heavy pastes (>3 URLs typically means it's a boilerplate-laden
        # blog post, not a "summarize this URL" request).
        urls = extract_urls(message)
        non_yt_urls = [u for u in urls if not is_youtube_url(u)]
        skip_url_fetch = len(message) > 2000 or len(non_yt_urls) > 3
        if not skip_url_fetch:
            for url in non_yt_urls:
                try:
                    result = fetch_webpage_content(url)
                except Exception:
                    # The URL and exception can both contain signed-query
                    # credentials or response-controlled text. Keep the log
                    # diagnostic stable as well as the model-facing context.
                    logger.warning("Automatic URL fetch failed while building context")
                    result = {"success": False, "error": ""}
                if result.get('success'):
                    content = result.get('content', '')[:10000]
                    preface.append(untrusted_context_message(
                        f"web page: {url}",
                        f"Content from {url}:\n\n{content}",
                        provenance_origin="external",
                    ))
                else:
                    # A failed automatic URL fetch is context too. Never pass
                    # exception text or response-controlled diagnostics back to
                    # the model: reduce the result to a small transport-owned
                    # status and explicitly state that the page was not read.
                    error = str(result.get("error") or "")
                    status = "the page was unavailable"
                    status_match = re.match(r"^HTTP\s+(\d{3})\b", error)
                    if status_match:
                        status = f"the server returned HTTP {status_match.group(1)}"
                    elif error.startswith("TooLarge:"):
                        status = "the response exceeded the fetch size limit"
                    elif error.startswith("Rate limit"):
                        status = "the request was rate limited"
                    preface.append(untrusted_context_message(
                        "web page fetch failure",
                        f"A linked page was not read: {status}.",
                    ))

        # `B60`. The skills index used to be assembled here as well as in
        # `agent_loop._build_base_prompt`, and both landed in the same message
        # array: `agent_mode` is true only on the route whose `else` branch
        # calls `stream_agent_loop`, so the two always shipped together. A
        # duplicated catalogue was the small half. The large half was that the
        # two were gated differently and *between them every gate was defeated*
        # — this copy passed `active_toolsets=None`, so it advertised
        # procedures whose required tools were switched off, while the loop's
        # copy ignored the `skills_enabled` preference entirely. Turning skills
        # off did not turn the index off.
        #
        # One injection now, at the site that already gates on toolsets. The
        # gates this one uniquely honoured — the preference, `incognito`,
        # `allow_tool_preprocessing`, this module's own low-signal predicate —
        # reach it through the `suppress_skills` the route computes and hands
        # to `stream_agent_loop`. Nothing was lost; the suppressions started
        # working.

        # ── how this person writes, and how to pitch the reply ───────────
        #
        # `P13-17` / `P13-18` / `P13-19` / `P13-20`, one design under
        # `D-2026-09-09-01`. Three layers with three lifetimes, in the order
        # they have to happen: read the slow profile, compute the volatile
        # reading from this session's window, decide a register, and only then
        # fold this turn back into the profile — the fold needs the reading,
        # because `P13-20` learns what a joke means from what it co-occurs with.
        self._last_style_reading = None
        self._last_register = dict(memory_style.REGISTER_NEUTRAL)
        style_message = self._style_and_register(
            message, session, owner=owner, incognito=incognito,
            use_memory=use_memory, preset_system_prompt=preset_system_prompt)
        if style_message:
            preface.append(style_message)

        return preface, rag_sources, web_sources

    def count_memory_uses(self, used_memories) -> None:
        """`B1653`. Raise the use count of the memories a turn sent.

        `used_memories` is the turn's settled `memories_used` — the list the
        pill and the saved reply name, after every trim has taken off what it
        left out (`B1650`, `memories_sent`) — so the count and the pill are one
        set (`Law 7`). It was raised in `build_context_preface`, before any
        trim, so a memory a tight turn never sent still had its count raised,
        and `uses` (*injected into chat context N times*) counted a memory the
        model never received.
        """
        ids: list = []
        for m in used_memories or ():
            mid = (m or {}).get("id") if isinstance(m, dict) else None
            if mid and mid not in ids:
                ids.append(mid)
        if not ids or not hasattr(self.memory_manager, "increment_uses"):
            return
        try:
            self.memory_manager.increment_uses(ids)
        except Exception as _e:
            logger.warning("Failed to increment memory uses: %s", _e)

    @staticmethod
    def _rag_off_sentence() -> str:
        """`B1287`. Why this turn searched no documents, for the person.

        The index's own reason when it is down (`rag_unavailable_reason`, the
        sentence the RAG window shows), read without starting an init attempt.

        `B1532`: the chat no longer holds the manager `app.py` built at start —
        `PersonalDocsManager.rag_manager` reads the index as it stands — so an
        index that came up since is searched, and "started after Pantheon did,
        used after a restart" (this sentence's second half) is no longer true
        of anything. What is left is a manager with no index at all.
        """
        from src.rag_singleton import rag_unavailable_reason

        reason = rag_unavailable_reason(retry=False)
        return reason or "RAG did not search for this reply: no document index answered."

    def _style_and_register(self, message, session, *, owner=None,
                            incognito=False, use_memory=True,
                            preset_system_prompt=None):
        """Observe style, read the turn, and return the register message or None.

        **Returns `None` far more often than it returns a message, and that is
        the design rather than a shortcut.** `D-2026-09-09-01`: *"low confidence
        means behave normally — not 'behave gently'. Softening everything for
        someone who is not upset is patronising, and it is the failure people
        actually notice and resent."* A neutral register puts nothing on the
        wire at all, so on an ordinary turn this feature is not merely quiet, it
        is absent.

        **That absence is also what makes the placement affordable.** The
        message is a `user`-role one appended to the end of the preface, never
        folded into a `system` message — `src/user_time.py`'s `current_datetime_context_message` documents why in
        full (issue #2927: local llama.cpp / LM Studio backends key their
        KV-cache prefix off the system block byte-for-byte, so per-turn text in
        there invalidates the cache on every single request). Everything above
        it in this method that varies per turn — pinned memory, recalled memory,
        RAG, web — already arrives the same way through `own_context_message` /
        `untrusted_context_message`, which both return `role: "user"`. So this
        adds no new break on a turn where memory or RAG fired, and on a turn
        where nothing else fired it adds nothing at all, because there is no
        reading to report. `FIX-2026-10-09` item 1: it goes out through
        `turn_note_message`, so the merge in `src/llm_core.py` keeps it off the
        person's own turn instead of gluing it to the front of their question.

        **Two gates, and neither is about the feature working.** `incognito`
        means leave no trace, and a profile silently thickened by a private
        conversation is exactly the trace it promises not to leave. `use_memory`
        off means the person turned the Brain off, and observing how they write
        anyway — into the store they just switched off — would be the
        surveillance reading of this feature that `D-2026-09-09-01` draws a line
        against. Both skip the write *and* the read: with nothing observed there
        is nothing to be a deviation from.
        """
        from src import nobody_mode
        if not nobody_mode.policy_of(incognito).style_profile or not use_memory:   # `B2400`
            return None
        # The same capability check `count_memory_uses` above already uses, and for
        # the same reason: a memory manager that predates this row is a valid
        # manager, and a feature that reports "style pass skipped" through an
        # exception handler on every turn of a test double is a log nobody can
        # read. An `except` below still guards the work; this guards the
        # *absence* of the work, which is not an error.
        if not hasattr(self.memory_manager, "style_profile"):
            return None
        try:
            profile = self.memory_manager.style_profile(owner=owner)
            totals = (profile or {}).get("style") or {}

            window = [message]
            try:
                history = session.get_context_messages() or []
                # `B1955`: a context block (a Discuss chat's report) is not
                # how the person writes.
                window = [self._message_text(m) for m in history
                          if (m or {}).get("role") == "user"
                          and not is_framed_context_content(m.get("content"))] + [message]
            except Exception:
                # A session that cannot produce a window still gets a reading
                # from the current message. Degrading to "no reading at all"
                # here would make the feature depend on a transcript shape it
                # does not otherwise need.
                pass

            reading = memory_style.read(totals, window)
            observation = memory_style.observe(message)
            learned = memory_style.humour_means(
                ((profile or {}).get("humour") or {}).get("observations"))

            reg = memory_style.register(
                reading,
                humour=learned,
                joking=bool(observation.get("laugh_messages")),
                # `setting_is_explicit`, sixth application in this phase
                # (`H06`, `H08`, `D-2026-09-08-02`, `P13-05`, `P13-04`). A
                # preset carries a system prompt the person chose; a reading is
                # something we inferred. *"Someone running Razor asked for blunt
                # and minimal; a reading that they seem playful today does not
                # get to soften it."*
                persona_is_explicit=bool(preset_system_prompt),
            )
            self._last_style_reading = reading
            self._last_register = reg

            self.memory_manager.record_style_observation(
                message, owner=owner, reading=reading)

            text = memory_style.register_text(reg)
            if not text:
                return None
            # `FIX-2026-10-09` item 1. Still a `user`-role message appended to
            # the preface, for the KV-cache reason this method's docstring and
            # `build_context_preface`'s already give. What changed is that it
            # now says whose words it is: unmarked, `llm_core`'s consecutive-
            # user merge glued "How to pitch this reply: …" straight onto the
            # person's own question, and the owner's export shows a local model
            # reading the result as two instructions and a test.
            return turn_note_message(text)
        except Exception as e:
            # Never fails a turn. This is a delivery hint; a chat that dies
            # because we could not work out how someone types is a worse
            # product than one that answers in the default register.
            logger.warning("Style/register pass skipped: %s", e)
            return None

    @staticmethod
    def _message_text(message) -> str:
        """The text of one chat message, flattening multimodal content."""
        content = (message or {}).get("content", "")
        if isinstance(content, list):
            return " ".join(block.get("text", "") for block in content
                            if isinstance(block, dict) and block.get("type") == "text")
        return str(content or "")
