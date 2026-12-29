# SPDX-License-Identifier: AGPL-3.0-or-later
# src/research_writer.py
"""Writing a Deep Research report from its evidence ledger (`DR-1`).

The old final step handed the model one evolving summary and asked for 1,500
words with citations; the model never saw the evidence and could cite any URL.
Here the report is built the way the strongest research agents build it:

1. ``build_outline`` — sections, each holding the ids of the claims it rests
   on. A claim the model leaves out is placed by the harness, so nothing found
   is dropped. Disagreements between sources are named.
2. ``write_section`` — one section at a time, from that section's claims and
   their verbatim quotes only, citing ``[E12]``.
3. ``write_frame`` — title, executive summary and conclusion from the sections.
4. ``verify_section`` — every cited sentence is checked against the quotes it
   cites; an unsupported one is rewritten from them or cut.

Every step has a deterministic fallback, so a weak local model that returns no
JSON still yields a report built from what the run found.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
from typing import Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from src.research_evidence import (
    EvidenceLedger, bm25_scores, cited_ids, cites_inside, domain_of, sentences, tokens,
)

logger = logging.getLogger(__name__)

LLM = Callable[..., Awaitable[str]]

MAX_SECTIONS = 8
SECTION_EVIDENCE_CAP = 40

OUTLINE_PROMPT = """\
You are planning a research report from collected evidence.

**Question:** {question}

**Sub-questions:**
{sub_questions}

**Evidence (id, claim, site):**
{evidence}
{format_hint}
Group the evidence into {min_sections}-{max_sections} report sections that answer the question in a \
logical order. Every evidence id should land in the section it supports. Name any point where \
sources disagree.

Return ONLY a JSON object:
{{"sections": [{{"heading": "...", "focus": "what this section must establish", "evidence": ["E1", "E4"]}}],
 "disagreements": [{{"topic": "...", "evidence": ["E2", "E9"]}}]}}
"""

SECTION_PROMPT = """\
You are writing one section of a research report.

**Question the report answers:** {question}
**Report outline:** {outline}
**This section:** {heading}
**It must establish:** {focus}
{format_hint}
**Evidence for this section** (cite only these ids):
{evidence}

Write the section body in markdown (no top-level heading; ### subheadings are fine). Rules:
- Every factual sentence ends with the id(s) it rests on in square brackets, like [E3] or [E3, E7].
- Use only the evidence above. Do not add facts, numbers or sources of your own.
- Keep exact figures, dates and names as the evidence gives them.
- Where the evidence disagrees, say so and cite both sides.
- Analyse: explain why it matters and how the pieces relate, not just a list.
- About {words} words.
"""

FRAME_PROMPT = """\
These are the sections of a research report answering: {question}

{sections}

Return ONLY a JSON object with:
- "title": a specific report title (under 12 words)
- "summary": an executive summary of 3-6 sentences giving the direct answer first; \
end each sentence with the evidence ids it rests on, like [E3]
- "conclusion": 2-4 sentences that directly answer the question, with evidence ids
Use only what the sections say.
"""

VERIFY_PROMPT = """\
Check each sentence against the evidence quotes it cites.

{items}

For each sentence decide:
- "supported": the quotes state it.
- "partial": the quotes support part of it, or it overstates them.
- "unsupported": the quotes do not support it.
For partial or unsupported, give "fix": the sentence rewritten so the cited quotes fully \
support it, keeping its [E..] ids, or "" to drop it.

Return ONLY a JSON array: [{{"s": 1, "verdict": "supported", "fix": ""}}]
"""


# ---------------------------------------------------------------------------
# JSON parsing tolerant of local models
# ---------------------------------------------------------------------------

def _strip_fence(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def parse_json(text: str, want=dict):
    text = _strip_fence(text)
    try:
        v = json.loads(text)
        if isinstance(v, want):
            return v
    except (json.JSONDecodeError, TypeError):
        pass  # not bare JSON: the model wrapped it in prose, so look for the braces below
    open_c, close_c = ("{", "}") if want is dict else ("[", "]")
    start = text.find(open_c)
    end = text.rfind(close_c)
    if start != -1 and end > start:
        try:
            v = json.loads(text[start:end + 1])
            if isinstance(v, want):
                return v
        except json.JSONDecodeError:
            pass  # no JSON in the reply: None tells the caller to use its fallback
    return None


# `DR-6`. Local-model hardening. A step that wants JSON names its shape; a
# local model is held to it by its server (`llm_core`'s ``json_schema``), and
# a reply that still is not the JSON asked for is sent back once to be fixed
# before the step falls back. The shape travels in a context variable so every
# model call of the step (the run's `_llm`, a test's fake) is left as it was.
JSON_SCHEMA: contextvars.ContextVar = contextvars.ContextVar("research_json_schema", default=None)

REPAIR_PROMPT = ("That reply was not the JSON asked for. Reply again with only the JSON, "
                 "with no other words and no code fence.")


async def json_reply(llm: "LLM", messages: List[dict], parse: Callable, schema: Optional[dict],
                     **kwargs):
    """Ask, parse, and once more if the reply did not parse. Returns the reply
    the value came from and the value, None when neither reply parsed."""
    token = JSON_SCHEMA.set(schema)
    try:
        reply = await llm(messages, **kwargs)
        value = parse(reply)
        if value is not None:
            return reply, value
        logger.info("A reply was not the JSON asked for; asking once more")
        try:
            fixed = await llm(list(messages) + [
                {"role": "assistant", "content": (reply or "")[:4000]},
                {"role": "user", "content": REPAIR_PROMPT},
            ], **{**kwargs, "temperature": 0.0})
        except Exception as e:
            logger.warning("JSON repair failed: %s", e)
            return reply, None
        value = parse(fixed)
        return (fixed, value) if value is not None else (reply, None)
    finally:
        JSON_SCHEMA.reset(token)


def _list_of(item: dict) -> dict:
    return {"type": "array", "items": item}


_STR = {"type": "string"}
_IDS = _list_of(_STR)

OUTLINE_SCHEMA = {
    "type": "object",
    "properties": {
        "sections": _list_of({"type": "object", "properties": {
            "heading": _STR, "focus": _STR, "evidence": _IDS},
            "required": ["heading", "focus", "evidence"]}),
        "disagreements": _list_of({"type": "object", "properties": {
            "topic": _STR, "evidence": _IDS}, "required": ["topic", "evidence"]}),
    },
    "required": ["sections", "disagreements"],
}

FRAME_SCHEMA = {
    "type": "object",
    "properties": {"title": _STR, "summary": _STR, "conclusion": _STR},
    "required": ["title", "summary", "conclusion"],
}

VERIFY_SCHEMA = _list_of({
    "type": "object",
    "properties": {"s": {"type": "integer"},
                   "verdict": {"type": "string", "enum": ["supported", "partial", "unsupported"]},
                   "fix": _STR},
    "required": ["s", "verdict", "fix"],
})


def _ids(value, ledger: EvidenceLedger) -> List[str]:
    out = []
    for x in value if isinstance(value, list) else []:
        m = re.search(r"E\d+", str(x))
        if m and ledger.get(m.group(0)) and m.group(0) not in out:
            out.append(m.group(0))
    return out


# ---------------------------------------------------------------------------
# Outline
# ---------------------------------------------------------------------------

def fallback_outline(sub_questions: Sequence[str], ledger: EvidenceLedger) -> List[dict]:
    groups = ledger.by_sub_question()
    sections = []
    for i, q in enumerate(sub_questions):
        ids = [e["id"] for e in groups.get(i, [])]
        if ids:
            sections.append({"heading": q.rstrip("?"), "focus": q, "evidence": ids})
    rest = [e["id"] for k, v in groups.items()
            if not (isinstance(k, int) and 0 <= k < len(sub_questions)) for e in v]
    if rest:
        sections.append({"heading": "Further findings", "focus": "Other relevant findings",
                         "evidence": rest})
    return sections[:MAX_SECTIONS]


def place_unassigned(sections: List[dict], ledger: EvidenceLedger) -> None:
    """Attach every claim no section holds to the section it reads closest
    to, so the outline drops nothing the run found."""
    held = {i for s in sections for i in s["evidence"]}
    missing = [e for e in ledger.entries if e["id"] not in held]
    if not missing or not sections:
        return
    docs = [f"{s['heading']} {s.get('focus', '')}" for s in sections]
    for e in missing:
        scores = bm25_scores(tokens(e["claim"]), docs)
        best = max(range(len(sections)), key=lambda i: scores[i])
        sections[best]["evidence"].append(e["id"])


async def build_outline(llm: LLM, question: str, sub_questions: Sequence[str],
                        ledger: EvidenceLedger, *, format_hint: str = "",
                        timeout: int = 120) -> Tuple[List[dict], List[dict]]:
    sqs = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(sub_questions)) or "(none)"
    n = len(ledger)
    max_s = max(2, min(MAX_SECTIONS, 2 + n // 6))
    prompt = OUTLINE_PROMPT.format(
        question=question, sub_questions=sqs,
        evidence=ledger.compact(limit=250),
        format_hint=(f"\n**Required report format:**\n{format_hint}\n" if format_hint else ""),
        min_sections=min(3, max_s), max_sections=max_s,
    )
    sections: List[dict] = []
    disagreements: List[dict] = []
    try:
        _, data = await json_reply(llm, [{"role": "user", "content": prompt}],
                                   lambda r: parse_json(r, dict), OUTLINE_SCHEMA,
                                   temperature=0.2, max_tokens=3072, timeout=timeout)
        data = data or {}
        for s in data.get("sections") or []:
            if not isinstance(s, dict) or not str(s.get("heading", "")).strip():
                continue
            sections.append({
                "heading": str(s["heading"]).strip().lstrip("#").strip()[:120],
                "focus": str(s.get("focus") or "").strip()[:300],
                "evidence": _ids(s.get("evidence"), ledger),
            })
        for d in data.get("disagreements") or []:
            if isinstance(d, dict) and d.get("topic"):
                ids = _ids(d.get("evidence"), ledger)
                if len(ids) >= 2:
                    disagreements.append({"topic": str(d["topic"])[:200], "evidence": ids})
    except Exception as e:
        logger.warning("Outline step failed: %s", e)
    # A section the model gave no evidence keeps its place only if the
    # harness can place claims in it; one with nothing ends up dropped below.
    sections = sections[:MAX_SECTIONS]
    if not sections:
        sections = fallback_outline(sub_questions, ledger)
    place_unassigned(sections, ledger)
    sections = [s for s in sections if s["evidence"]]
    return sections, disagreements


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def _evidence_block(ledger: EvidenceLedger, ids: Sequence[str]) -> str:
    rows = []
    for eid in ids[:SECTION_EVIDENCE_CAP]:
        e = ledger.get(eid)
        if not e:
            continue
        quote = (e.get("quote") or "")[:420]
        rows.append(f"[{eid}] {e['claim']}\n    source: {e['title'] or domain_of(e['url'])}"
                    + (f'\n    quote: "{quote}"' if quote else ""))
    return "\n".join(rows)


def fallback_section(ledger: EvidenceLedger, ids: Sequence[str]) -> str:
    return "\n".join(f"- {ledger.get(i)['claim']} [{i}]" for i in ids if ledger.get(i))


async def write_section(llm: LLM, question: str, section: dict, outline: Sequence[str],
                        ledger: EvidenceLedger, *, format_hint: str = "",
                        max_tokens: int = 2048, timeout: int = 180) -> str:
    words = max(150, min(700, 60 * len(section["evidence"])))
    prompt = SECTION_PROMPT.format(
        question=question, outline=" | ".join(outline), heading=section["heading"],
        focus=section.get("focus") or section["heading"],
        format_hint=(f"**Report format to follow where it applies:** {format_hint}\n"
                     if format_hint else ""),
        evidence=_evidence_block(ledger, section["evidence"]), words=words,
    )
    try:
        text = await llm([{"role": "user", "content": prompt}], temperature=0.3,
                         max_tokens=max_tokens, timeout=timeout)
        text = re.sub(r"^\s*#{1,2}\s+[^\n]*\n", "", (text or "").strip())
        if cited_ids(text):
            return cites_inside(text.strip())
        logger.info("Section %r came back with no citations; using its evidence list",
                    section["heading"])
    except Exception as e:
        logger.warning("Section %r failed: %s", section["heading"], e)
    return fallback_section(ledger, section["evidence"])


async def write_frame(llm: LLM, question: str, sections: Sequence[Tuple[str, str]],
                      *, timeout: int = 180) -> Dict[str, str]:
    body = "\n\n".join(f"## {h}\n{t[:3000]}" for h, t in sections)
    try:
        _, data = await json_reply(llm, [{"role": "user", "content": FRAME_PROMPT.format(
            question=question, sections=body)}], lambda r: parse_json(r, dict), FRAME_SCHEMA,
            temperature=0.3, max_tokens=1536, timeout=timeout)
        data = data or {}
        return {k: cites_inside(str(data.get(k) or "").strip()) for k in ("title", "summary", "conclusion")}
    except Exception as e:
        logger.warning("Report frame failed: %s", e)
        return {"title": "", "summary": "", "conclusion": ""}


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def _put(text: str, sentence: str, instead: str) -> str:
    """``sentence`` replaced wherever ``text`` has it, however its lines wrap:
    `sentences` reads it on one line, and looked for as such a sentence the
    writer had wrapped was found unsupported and left in the report."""
    found = re.compile(r"\s+".join(re.escape(w) for w in sentence.split()))
    return found.sub(lambda _m: instead, text)


def cited_sentences(text: str) -> List[str]:
    out = []
    for s in sentences(text):
        if cited_ids(s) and s not in out:
            out.append(s)
    return out


async def verify_section(llm: LLM, text: str, ledger: EvidenceLedger, *,
                         timeout: int = 180) -> Tuple[str, int, int]:
    """Check each cited sentence of ``text`` against the quotes it cites.
    Returns the text with unsupported sentences rewritten or cut, how many
    sentences were checked and how many held as written."""
    cited = cited_sentences(text)
    if not cited:
        return text, 0, 0
    items = []
    for n, s in enumerate(cited, 1):
        quotes = []
        for eid in dict.fromkeys(cited_ids(s)):
            e = ledger.get(eid)
            if e:
                quotes.append(f'  [{eid}] "{(e.get("quote") or e["claim"])[:420]}"')
        items.append(f"S{n}: {s}\n" + "\n".join(quotes))
    try:
        _, verdicts = await json_reply(llm, [{"role": "user", "content": VERIFY_PROMPT.format(
            items="\n\n".join(items))}], lambda r: parse_json(r, list), VERIFY_SCHEMA,
            temperature=0.0, max_tokens=2048, timeout=timeout)
    except Exception as e:
        logger.warning("Verification failed: %s", e)
        return text, 0, 0
    if not verdicts:
        return text, 0, 0
    checked = held = 0
    for v in verdicts:
        if not isinstance(v, dict):
            continue
        try:
            n = int(str(v.get("s", "")).lstrip("Ss"))
        except ValueError:
            continue
        if not 1 <= n <= len(cited):
            continue
        verdict = str(v.get("verdict") or "").lower()
        if verdict not in ("supported", "partial", "unsupported"):
            continue
        checked += 1
        if verdict == "supported":
            held += 1
            continue
        original = cited[n - 1]
        fix = str(v.get("fix") or "").strip()
        # A rewrite may only lean on evidence the original cited.
        if fix and set(cited_ids(fix)) and set(cited_ids(fix)) <= set(cited_ids(original)):
            text = _put(text, original, fix)
        else:
            text = _put(text, original, "")
    text = re.sub(r"(?m)^[ \t]*(?:[-*+]|\d+[.)])[ \t]*$\n?", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), checked, held
