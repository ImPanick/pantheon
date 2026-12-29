# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/skills_routes.py
"""REST API for the Skills system.

The on-disk format is SKILL.md (frontmatter + structured body) under
`data/skills/<category>/<name>/`. Old shape (`title`, `problem`, `solution`,
`steps`) still accepted on input — they're translated to the new fields
(`description`, `when_to_use`, `body_extra`, `procedure`).
"""

import asyncio
import logging
import re
from typing import Dict, List, Literal, Optional

import httpx

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from services.memory.skills import SkillsManager, describe_skill_gate
from services.memory.skill_injection import (
    INDEX_ASSUMES_FETCH,
    INDEX_ASSUMES_NO_FETCH,
    INJECTED_FIELDS,
    WITHHELD_FIELDS,
    render_skill_index_block,
)
from services.memory.skill_lint import (
    DUPLICATE_REFUSAL,
    DUPLICATE_SIMILARITY,
    overlap_map,
    audit_flag_text as _audit_flag_text,
    audit_generic_blocker as _audit_generic_blocker,
    base_name as _base_name,
    should_check_retrieval_precision as _should_check_retrieval_precision,
    skill_similarity as _skill_similarity,
)
from services.memory.skill_improve import pinned_of as _pinned_of
from services.memory.skill_publish import AGENT_CANNOT_PUBLISH, pin_lifecycle
from src.auth_helpers import ONLY_A_PERSON_ANSWERS, get_current_user, request_is_a_person
from src.background_tasks import spawn_tracked
from src.prompt_security import untrusted_context_message
from src.text_helpers import strip_closed_think_blocks
from core.middleware import require_admin, require_operator

logger = logging.getLogger(__name__)

# Last-resort verdict extraction from a teacher/verifier model's prose (run when
# JSON parsing fails). `["\'\s:]*` already consumes whitespace, so the original
# trailing `\s*` made two adjacent \s-matching quantifiers that backtrack O(n^2)
# on a `verdict` + whitespace flood in untrusted model output (CodeQL
# py/polynomial-redos). Without it a single unbounded quantifier remains — the
# matched text is identical, and the scan is linear.
_VERDICT_PROSE_RE = re.compile(
    r'verdict["\'\s:]*["\']?(pass|needs_work|fail|inconclusive)', re.I
)


def _fetch_failure_sentence(e: Exception) -> Optional[str]:
    """`BRAIN-M-12` (P23-02). A failed download in one sentence a person can
    act on. The raw exception went out as the 502's `detail` and was printed
    twice — toast and status line — as `[SSL: CERTIFICATE_VERIFY_FAILED]
    certificate verify failed: self-signed certificate in certificate chain
    (_ssl.c:1016)` (measured). The exception still goes to the log."""
    import ssl
    import urllib.error

    host = "GitHub"
    try:
        req = getattr(e, "request", None)
        if req is not None and getattr(req, "url", None) is not None:
            h = str(req.url.host or "")
            if h and "github" not in h:
                host = h
    except Exception:
        pass   # httpx raises reading `.request` on an error made without one; "GitHub" stands
    text = str(e)
    if isinstance(e, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text or "SSL" in text[:12]:
        return f"Could not reach {host} (TLS certificate rejected)."
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code if e.response is not None else 0
        if code == 404:
            return f"{host} has nothing at that link."
        if code in (403, 429):
            return f"{host} refused for now (rate limit). Try again later."
        return f"Could not download from {host} (HTTP {code})."
    if isinstance(e, httpx.TimeoutException):
        return f"{host} did not answer in time."
    if isinstance(e, (httpx.HTTPError, urllib.error.URLError, ConnectionError, OSError)):
        return f"Could not reach {host}."
    return None


# `BRAIN-M-2` (P23-02): two states, refused otherwise (a 422 names the field).
SkillStatus = Literal["draft", "published"]


class SkillAddRequest(BaseModel):
    # New schema (preferred)
    name: Optional[str] = Field(None, max_length=80)
    description: Optional[str] = Field(None, max_length=200)
    category: str = Field("general", max_length=40)
    tags: List[str] = Field(default_factory=list)
    platforms: List[str] = Field(default_factory=list)
    requires_toolsets: List[str] = Field(default_factory=list)
    fallback_for_toolsets: List[str] = Field(default_factory=list)
    when_to_use: Optional[str] = Field(None, max_length=2000)
    procedure: List[str] = Field(default_factory=list)
    pitfalls: List[str] = Field(default_factory=list)
    verification: List[str] = Field(default_factory=list)
    status: SkillStatus = "draft"
    version: str = "1.0.0"
    confidence: float = 0.8
    # Manual adds via this endpoint are human-authored → "user", which exempts
    # them from auto-dedup and cap-eviction in add_skill. (The agent's own
    # skill writes go through do_manage_skills with source="learned".)
    source: str = "user"
    teacher_model: Optional[str] = None
    session_id: Optional[str] = None

    # Old schema (back-compat)
    title: Optional[str] = Field(None, max_length=200)
    problem: Optional[str] = Field(None, max_length=2000)
    solution: Optional[str] = Field(None, max_length=5000)
    steps: List[str] = Field(default_factory=list)


class SkillLintRequest(BaseModel):
    """A draft as the Add-Skill form holds it, mid-typing. `P8-12`.

    Deliberately **not** `SkillAddRequest`. That model caps `description` at 200
    characters and `name` at 80, so a form posting an over-long description
    would get a 422 — and "your description is 40 characters past the point the
    API truncates it" is one of the findings this endpoint exists to return. A
    validator that rejects the input instead of describing it would make the
    lint unable to report the single most common thing it is asked about.

    Nothing here is written anywhere. The request is a question.
    """

    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    when_to_use: Optional[str] = None
    procedure: List[str] = Field(default_factory=list)
    pitfalls: List[str] = Field(default_factory=list)
    verification: List[str] = Field(default_factory=list)
    # `B1490` / `B586`. The two tool fields the form sends, so the lint can say
    # when one names a tool Pantheon does not have. Without them here pydantic
    # dropped both before `lint_skill` saw the draft.
    requires_toolsets: List[str] = Field(default_factory=list)
    fallback_for_toolsets: List[str] = Field(default_factory=list)
    # `B613`. The card's SKILL.md editor holds the whole file, not the fields.
    # When this is set it is what is linted — parsed by the parser the save
    # uses (`Skill.from_markdown`), under `name` when one is given, because the
    # save pins the stored name whatever the text says.
    markdown: Optional[str] = None


class SkillImportUrlRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2000)


# `B1469`. The file *Download* gives (`GET /{skill_id}/export`), handed back.
# Bounded like a fetched bundle: a skill is a few text files, not an archive.
SKILL_FILE_MAX_FILES = 200
SKILL_FILE_MAX_BYTES = 2 * 1024 * 1024


class SkillImportFileRequest(BaseModel):
    skill: str = Field("", max_length=200)
    files: Dict[str, str] = Field(...)


# `P22-23`. What a person types under *Draft from a description*. Not capped by
# the model: a sentence over the cap is refused with a sentence, rather than
# with pydantic's list of constraint violations.
SKILL_DRAFT_MAX_CHARS = 2000


class SkillDraftRequest(BaseModel):
    description: str = ""


class SkillGroupCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    skills: List[str] = Field(default_factory=list, max_length=2000)


class SkillGroupUpdateRequest(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    enabled: Optional[bool] = None
    add: List[str] = Field(default_factory=list, max_length=2000)
    remove: List[str] = Field(default_factory=list, max_length=2000)


class SkillPackageUpdateRequest(BaseModel):
    enabled: Optional[bool] = None


class SkillForkRequest(BaseModel):
    name: Optional[str] = Field(None, max_length=128)


class SkillUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    tags: Optional[List[str]] = None
    platforms: Optional[List[str]] = None
    requires_toolsets: Optional[List[str]] = None
    fallback_for_toolsets: Optional[List[str]] = None
    when_to_use: Optional[str] = None
    procedure: Optional[List[str]] = None
    pitfalls: Optional[List[str]] = None
    verification: Optional[List[str]] = None
    status: Optional[SkillStatus] = None
    version: Optional[str] = None
    confidence: Optional[float] = None
    body_extra: Optional[str] = None
    # Old shape
    title: Optional[str] = None
    problem: Optional[str] = None
    solution: Optional[str] = None
    steps: Optional[List[str]] = None


def _skill_test_task(skill: dict) -> str:
    """Build a self-contained test task. Many skills act ON something (a doc,
    an email); if we just hand over the 'when to use' text the agent has nothing
    to work on and stalls asking for input. So we tell it to create its own
    realistic fixture first, then apply the skill end-to-end."""
    if not isinstance(skill, dict):
        skill = {}
    ctx = (skill.get("when_to_use") or skill.get("description") or skill.get("name") or "").strip()
    return (
        "Test this skill end-to-end. FIRST, set up a small realistic scenario it "
        "applies to — create any sample input it needs (e.g. a short document, a "
        "note, sample data). Do NOT ask the user for input; invent a plausible "
        "example yourself. THEN apply the skill fully to that example and show the "
        "result. Context for when this skill is used: " + (ctx or "(general)")
    )


def _skill_test_messages(md: str, task: str) -> list[dict]:
    """Keep user-editable skill text out of the trusted system role."""
    return [
        {
            "role": "system",
            "content": (
                "You are TESTING a skill. Follow the supplied reusable procedure "
                "to complete the user's task for real, using available tools step "
                "by step. If the skill is wrong, unclear, or references tools that "
                "do not exist, do your best; the problems will be reviewed afterward."
            ),
        },
        untrusted_context_message("skill under test", md),
        {"role": "user", "content": task},
    ]


async def _eval_skill_run(skill_md: str, task: str, transcript: str,
                          url: str, model: str, headers: Optional[dict]) -> dict:
    """LLM-as-judge: grade a skill test run from its transcript. Advisory only.

    Robust against local reasoning models (strips <think>, lenient JSON,
    generous token budget) — same defensive parsing used elsewhere.
    """
    import json as _json
    import re as _re
    from src.llm_core import llm_call_async

    sys_prompt = (
        "You are a strict QA reviewer judging whether an AI 'skill' (a reusable "
        "procedure) actually works. You are given the SKILL, the TASK it was tested "
        "on, and the TRANSCRIPT of the agent's run.\n\n"
        "Judge honestly:\n"
        "- Did following the skill accomplish the task?\n"
        "- Are the steps clear, correct, and reproducible?\n"
        "- Did it reference tools/commands that don't exist or that errored?\n"
        "- Is it too vague or generic to be a useful, reusable skill?\n"
        "- METADATA: do the frontmatter fields match what the skill actually does? "
        "Flag wrong/misleading/missing tags, a wrong category, a when_to_use that "
        "doesn't describe the real trigger, or a description that oversells or "
        "mismatches the body. List each metadata problem in 'issues' (prefix it "
        "with 'metadata:'). Metadata problems alone do NOT make the verdict 'fail' "
        "if the procedure works — note them as issues on an otherwise-passing run.\n\n"
        "IMPORTANT — fairness rule: if the run could NOT proceed because it lacked "
        "an input or target the test never provided (e.g. there was no document/"
        "email/data to act on, so the agent reasonably asked for it), that is NOT "
        "the skill's fault. Return verdict \"inconclusive\" — do NOT mark it fail "
        "or needs_work. Only judge the skill's PROCEDURE; reserve fail/needs_work "
        "for when the steps themselves are wrong, vague, or reference missing tools.\n\n"
        "If you need to reason, do it inside <think></think> FIRST. Then output "
        "ONLY this JSON (no fences):\n"
        '{"verdict": "pass" | "needs_work" | "fail" | "inconclusive", '
        '"confidence": 0.0-1.0, "summary": "one short sentence", '
        '"issues": ["short issue", ...]}'
    )
    # Give the judge plenty of transcript, and when it must trim, keep the TAIL
    # (the final result lives at the end) plus a bit of the head — truncating to
    # a short prefix made the judge wrongly call complete runs "incomplete /
    # missing sections" because it never saw the end.
    def _clip(t: str, limit: int = 24000) -> str:
        t = (t or "").strip() or "(no output produced)"
        if len(t) <= limit:
            return t
        head = limit // 4
        return t[:head] + "\n\n…[transcript trimmed for length]…\n\n" + t[-(limit - head):]
    user_msg = (
        f"=== SKILL ===\n{(skill_md or '')[:4000]}\n\n"
        f"=== TASK ===\n{task}\n\n"
        f"=== TRANSCRIPT ===\n{_clip(transcript)}"
    )
    _VERDICTS = ("pass", "needs_work", "fail", "inconclusive")

    def _parse(raw: str):
        """Return a final result dict on success, or None if unparseable."""
        text = (raw or '')
        # Strip closed think blocks. If a <think> was opened but never closed
        # (the model ran out of budget mid-reasoning), drop everything from it
        # onward so its stray braces don't poison JSON extraction.
        text = strip_closed_think_blocks(text)
        text = _re.sub(r'<think(?:ing)?>[\s\S]*$', '', text, flags=_re.I).strip()

        def _coerce(d):
            return d if (isinstance(d, dict) and "verdict" in d) else None

        data = None
        # Scan every balanced {...} candidate and keep the LAST one that parses
        # and carries a "verdict" — the transcript is full of JSON API bodies,
        # so a naive first-brace/last-brace span almost never parses.
        for m in _re.finditer(r'\{[\s\S]*?\}', text):
            frag = m.group(0)
            for cand in (frag, _re.sub(r',(\s*[}\]])', r'\1', frag)):
                try:
                    d = _coerce(_json.loads(cand))
                except Exception:
                    d = None
                if d is not None:
                    data = d
        # Fallback to the greedy outermost span (handles nested objects the
        # non-greedy scan above splits apart).
        if data is None:
            a, b = text.find('{'), text.rfind('}')
            if a >= 0 and b > a:
                frag = text[a:b + 1]
                for cand in (frag, _re.sub(r',(\s*[}\]])', r'\1', frag)):
                    try:
                        d = _coerce(_json.loads(cand))
                    except Exception:
                        d = None
                    if d is not None:
                        data = d
                        break

        v = str(data.get("verdict", "")).lower().strip() if isinstance(data, dict) else None
        # Last resort: pull the verdict keyword straight out of the prose so a
        # clearly-decided run isn't thrown away as "unparseable".
        if v not in _VERDICTS:
            km = _VERDICT_PROSE_RE.search(text)
            if km:
                v = km.group(1).lower()
                if data is None:
                    data = {}
        if not isinstance(data, dict) or v not in _VERDICTS:
            return None
        try:
            conf = float(data.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0
        return {
            "verdict": v,
            "confidence": max(0.0, min(1.0, conf)),
            "summary": str(data.get("summary", ""))[:400],
            "issues": [str(x)[:200] for x in (data.get("issues") or []) if str(x).strip()][:8],
        }

    # Two attempts: the first lets the judge reason; if a heavy reasoning model
    # burns its budget inside <think> and never emits the JSON, the second
    # forbids thinking and demands the JSON immediately.
    last_text = ""
    last_err = None
    for attempt in range(2):
        msgs = [{"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg}]
        if attempt == 1:
            msgs[0]["content"] = (
                sys_prompt + "\n\nDO NOT use <think> or any reasoning. Your reply "
                "must START with '{' and be ONLY the JSON object, nothing else."
            )
        try:
            raw = await llm_call_async(
                # Generous budget so a heavy reasoner can think AND still have
                # room to emit the JSON afterwards (reasoning tokens come out of
                # this same cap; the server clamps to its own max).
                url, model, msgs,
                temperature=0.1, max_tokens=32768, headers=headers, timeout=180,
            )
        except Exception as e:
            # Don't give up on a transient first-attempt error — let the second
            # (no-think) attempt run before reporting failure.
            last_err = e
            continue
        last_text = (raw or '')
        parsed = _parse(raw)
        if parsed is not None:
            return parsed

    if last_err is not None and not last_text:
        return {"verdict": "unknown", "confidence": 0, "summary": f"Evaluator call failed: {last_err}", "issues": []}
    return {"verdict": "unknown", "confidence": 0,
            # `BRAIN-M-13` (P23-02): a sentence a person can act on, not the
            # code's ("Evaluator returned unparseable output.").
            "summary": "The judge's answer could not be read — try again.", "issues": [], "raw": last_text[:300]}


async def _eval_skill_necessity(skill_md: str, others: list, url: str, model: str,
                                headers: Optional[dict]) -> Optional[dict]:
    """Advisory judge: is this skill worth keeping, or is it redundant / trivially
    unnecessary? Sees the OTHER skills' names+descriptions so it can spot
    duplicates. Returns {necessary, redundant_with, reason} or None. Never acts —
    purely a flag the UI surfaces."""
    import json as _json
    import re as _re
    from src.llm_core import llm_call_async

    catalog = "\n".join(f"- {o.get('name')}: {o.get('description', '')}" for o in others) or "(no other skills)"
    sys_prompt = (
        "You assess whether a reusable AI 'skill' (a saved procedure) is worth keeping. "
        "A skill is UNNECESSARY if it essentially duplicates another skill in the library, "
        "OR if it's so trivial/generic that a capable assistant would do it correctly with no "
        "saved procedure at all. A skill IS necessary if it captures a specific, non-obvious "
        "procedure, tool sequence, or hard-won detail.\n\n"
        "Be conservative: only call it unnecessary when you're confident. Reason in "
        "<think></think> first if needed, then output ONLY this JSON:\n"
        '{"necessary": true|false, "redundant_with": ["skill-name", ...], '
        '"reason": "one short sentence"}'
    )
    user_msg = (
        f"=== SKILL UNDER REVIEW ===\n{(skill_md or '')[:3000]}\n\n"
        f"=== OTHER SKILLS IN THE LIBRARY ===\n{catalog[:4000]}"
    )
    try:
        raw = await llm_call_async(
            url, model,
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
            temperature=0.1, max_tokens=8192, headers=headers, timeout=120,
        )
    except Exception as e:
        logger.warning(f"Necessity check failed: {e}")
        return None
    text = strip_closed_think_blocks(raw or '')
    text = _re.sub(r'<think(?:ing)?>[\s\S]*$', '', text, flags=_re.I).strip()
    data = None
    a, b = text.find('{'), text.rfind('}')
    if a >= 0 and b > a:
        frag = text[a:b + 1]
        for cand in (frag, _re.sub(r',(\s*[}\]])', r'\1', frag)):
            try:
                data = _json.loads(cand)
                break
            except Exception:
                continue
    if not isinstance(data, dict) or "necessary" not in data:
        return None
    return {
        "necessary": bool(data.get("necessary", True)),
        "redundant_with": [str(x)[:80] for x in (data.get("redundant_with") or []) if str(x).strip()][:6],
        "reason": str(data.get("reason", ""))[:200],
    }


async def _eval_skill_retrieval_precision(skill_md: str, others: list,
                                          url: str, model: str,
                                          headers: Optional[dict]) -> Optional[dict]:
    """Advisory judge: would this skill's metadata make retrieval over-select it?

    This is distinct from "does the procedure work?". It asks whether tags,
    description, and when_to_use are specific enough that the skill won't be
    injected into adjacent but wrong tasks.
    """
    import json as _json
    import re as _re
    from src.llm_core import llm_call_async

    catalog = "\n".join(f"- {o.get('name')}: {o.get('description', '')}" for o in others[:80]) or "(no other skills)"
    sys_prompt = (
        "You are auditing retrieval metadata for a reusable AI skill. The app selects "
        "skills by matching user requests against the skill name, description, tags, "
        "when_to_use, and procedure text. Judge whether this skill is likely to be "
        "over-selected for nearby but wrong requests.\n\n"
        "Focus ONLY on metadata/retrieval precision, not whether the procedure works. "
        "Flag broad tags such as network, installation, system, document, search, ssh, "
        "python, gpu, or server when they would cause this narrow skill to match too "
        "many adjacent tasks. Recommend narrower tags/when_to_use wording. Compare "
        "against the other skills to spot boundaries.\n\n"
        "Return ok=true only when the trigger metadata is narrow enough. If not ok, "
        "issues MUST start with 'metadata: retrieval:' and be actionable. Output ONLY JSON:\n"
        '{"ok": true|false, "summary": "one short sentence", "issues": ["metadata: retrieval: ..."]}'
    )
    user_msg = (
        f"=== SKILL UNDER REVIEW ===\n{(skill_md or '')[:5000]}\n\n"
        f"=== OTHER SKILLS IN LIBRARY ===\n{catalog[:5000]}\n\n"
        "Decide if this skill's retrieval metadata should be narrowed so it only "
        "fires for its intended scenario and not for adjacent skills above."
    )
    try:
        raw = await llm_call_async(
            url, model,
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
            temperature=0.1, max_tokens=4096, headers=headers, timeout=90,
        )
    except Exception as e:
        logger.warning(f"Retrieval precision check failed: {e}")
        return None
    text = strip_closed_think_blocks(raw or '')
    text = _re.sub(r'<think(?:ing)?>[\s\S]*$', '', text, flags=_re.I).strip()
    data = None
    a, b = text.find('{'), text.rfind('}')
    if a >= 0 and b > a:
        frag = text[a:b + 1]
        for cand in (frag, _re.sub(r',(\s*[}\]])', r'\1', frag)):
            try:
                data = _json.loads(cand)
                break
            except Exception:
                continue
    if not isinstance(data, dict) or "ok" not in data:
        return None
    return {
        "ok": bool(data.get("ok")),
        "summary": str(data.get("summary", ""))[:300],
        "issues": [str(x)[:220] for x in (data.get("issues") or []) if str(x).strip()][:6],
    }


# In-memory skill-test runs, keyed by (owner, skill_name). Runs server-side so
# the test survives the modal being closed; the UI polls /test-status. (Not
# persisted across restart — it's a "come back in a bit" convenience.)
#
# ── `B879` · the value is a LIST, oldest first ───────────────────────────────
#
# It was one dict — one job slot per `(owner, skill_name)`, assigned
# unconditionally by `POST /{skill_id}/test`. Testing the same skill twice
# therefore destroyed the first result, which is the whole of `P8-09`: a
# before/after comparison is two runs of ONE skill and there was nowhere to
# keep the second answer. The list is that somewhere.
#
# Newest last, so `runs[-1]` is "the current test" and every existing reader
# keeps the answer it used to get. Capped, because this is process memory: the
# cap is what the deny that used to sit at the top of `POST /test` was really
# protecting against, and it moves there — see `_append_skill_test_run`.
_skill_test_jobs: dict = {}

# Two for a comparison, plus room to re-run one side without losing the pair.
MAX_SKILL_TEST_RUNS = 4

#: `B886`. What an unattended audit that stopped for a person's yes tells them
#: to do — a thing they can do. The audit denied its own copy of the action
#: (`_retire_skill_approval`), so there is nothing left to "review"; a Test run
#: from the card reaches the same action and asks on a card that can be answered.
AUDIT_NEEDS_APPROVAL_SENTENCE = (
    "The audit stopped at an action that needs your yes, and did not run it. "
    "Press Test on this skill to run it yourself: it will ask you to allow or "
    "deny that action."
)


def _retire_skill_approval(approval_id, owner, why: str) -> None:
    """Destructively deny one pending skill-test approval.

    One function because there were two hand-written copies of this in this
    file and a third was about to be needed (`Law 14`). It is never a
    convenience: every call site is a place where the record has become
    unanswerable, and an unanswerable grant left pending is a live single-use
    authorisation waiting on a TTL.
    """
    if not approval_id:
        return
    try:
        from src.tool_approvals import tool_approval_store
        tool_approval_store.consume(
            approval_id,
            decision="deny",
            owner=owner,
            session_id=None,
        )
    except Exception:
        logger.debug(why, exc_info=True)


def _skill_test_runs(key) -> list:
    """The ordered run list for one skill, oldest first. Never None."""
    runs = _skill_test_jobs.get(key)
    if isinstance(runs, list):
        return runs
    return []


def _latest_skill_test_run(key):
    """The run `/test-status` answers about when nobody names one."""
    runs = _skill_test_runs(key)
    return runs[-1] if runs else None


def _skill_test_run(key, run_id):
    """One run by id, or None. Used by the approval route and the poller."""
    if not run_id:
        return None
    for run in _skill_test_runs(key):
        if run.get("run_id") == run_id:
            return run
    return None


def _skill_test_run_for_approval(key, approval_id: str):
    """The run holding this exact pending approval.

    `POST /{skill_id}/test-approval` used to look only at the one job slot, so
    with two runs in flight the card belonging to the *other* half could not be
    answered at all. Resolving by the sealed id keeps the owner check and the
    match check exactly where they were and stops the lookup being a guess
    about which run the person is looking at.
    """
    if not approval_id:
        return None
    for run in _skill_test_runs(key):
        if str((run.get("approval") or {}).get("approval_id") or "") == str(approval_id):
            return run
    return None


def _append_skill_test_run(key, run: dict) -> dict:
    """Add a run to the skill's list, evicting the oldest past the cap.

    **This is where `POST /{skill_id}/test`'s hand-written deny went**, and the
    move is the point of `B879`. That deny fired on every second test of a
    skill, because the job slot was about to be overwritten and the record
    would have become unreachable. With a list, a second test does not make the
    first one's card unreachable — so there is nothing to deny. What still
    makes a card unreachable is eviction, and that is exactly here.
    """
    runs = _skill_test_jobs.setdefault(key, [])
    if not isinstance(runs, list):  # pragma: no cover - defensive
        runs = []
        _skill_test_jobs[key] = runs
    runs.append(run)
    while len(runs) > MAX_SKILL_TEST_RUNS:
        dropped = runs.pop(0)
        _retire_skill_approval(
            (dropped.get("approval") or {}).get("approval_id"),
            dropped.get("owner") or (key[0] if key else None),
            "Could not retire evicted skill approval",
        )
    return run


def _new_skill_test_run(*, name, task, model, owner, md, url, headers,
                        label: str = "", source: str = "current",
                        source_label: str = "", status: str = "running",
                        pair: str = "") -> dict:
    """One run record. Same shape the single job slot had, plus its identity.

    `label`/`source`/`source_label` are what make a comparison readable on the
    wire and in the panel: which half this is, which text it ran, and how to
    say that in English to somebody who has never read this tracker.
    """
    import secrets as _secrets
    import time as _time

    return {
        "run_id": _secrets.token_urlsafe(8),
        "label": label,
        "pair": pair,
        "source": source,
        "source_label": source_label,
        "status": status,
        "task": task,
        "model": model,
        "skill": name,
        "owner": owner,
        "started": _time.time(),
        "log": [{"type": "skill_test_start", "task": task, "skill": name,
                 "model": model, "source": source_label or "current version"}],
        "verdict": None,
        "_run": {
            "md": md,
            "url": url,
            "model": model,
            "headers": headers,
            "owner": owner,
        },
    }


async def _run_skill_test_job(
    key,
    name,
    md,
    task,
    url,
    model,
    headers,
    owner,
    skills_manager=None,
    *,
    messages=None,
    transcript=None,
    exact_approval=None,
    run_id=None,
):
    """Background coroutine: run the skill in an agent loop, capture a condensed
    log + transcript, then have the judge grade it. Writes into _skill_test_jobs.

    `run_id` names which run in the skill's list this coroutine owns (`B879`).
    Omitted, it takes the newest, which is what every caller meant when the
    list was a single slot.
    """
    import json as _json
    from src.agent_loop import stream_agent_loop

    job = _skill_test_run(key, run_id) if run_id else _latest_skill_test_run(key)
    if job is None:
        return
    log = job["log"]
    transcript = transcript if isinstance(transcript, list) else []
    say_buf = []

    def _flush_say():
        if say_buf:
            log.append({"type": "say", "text": "".join(say_buf)})
            say_buf.clear()

    messages = list(messages) if isinstance(messages, list) else _skill_test_messages(md, task)
    try:
        async for chunk in stream_agent_loop(
            url, model, messages, headers=headers,
            temperature=0.3, max_tokens=0, max_rounds=8, owner=owner,
            exact_approval=exact_approval,
            # `B2127`. The skill under test is in the request whole; the
            # person's catalogue beside it cost tokens and let the run open an
            # installed copy of the skill instead of the draft being tested.
            suppress_skills=True,
        ):
            if not chunk.startswith("data: ") or chunk.strip() == "data: [DONE]":
                continue
            try:
                d = _json.loads(chunk[6:])
            except Exception:
                continue
            if d.get("delta"):
                say_buf.append(d["delta"]); transcript.append(d["delta"])
            elif d.get("type") == "tool_start":
                _flush_say()
                cmd = str(d.get("command") or d.get("args") or "")[:300]
                # `P4-11`: `round`. The skill-test panel replays this log, and
                # it kept the round on `agent_step` while dropping it from the
                # tool cards inside the step — so the transcript numbered the
                # rounds and then refused to say which one a tool ran in.
                log.append({"type": "tool_start", "tool": d.get("tool"),
                            "command": cmd, "round": d.get("round")})
                transcript.append(f"\n[tool {d.get('tool')}] {cmd}\n")
            elif d.get("type") == "tool_output":
                _flush_say()
                out = str(d.get("output") or "")[:600]
                tool_log = {"type": "tool_output", "output": out,
                            "round": d.get("round")}
                approval = d.get("ask_user")
                if isinstance(approval, dict):
                    tool_log["ask_user"] = approval
                log.append(tool_log)
                transcript.append(f"[output] {out}\n")
                if (
                    isinstance(approval, dict)
                    and approval.get("kind") == "tool_approval"
                    and approval.get("approval_id")
                ):
                    # Manual skill tests have their own polling UI instead of a
                    # chat session. Pause the run and retain only server-side
                    # continuation state until the same owner approves/denies
                    # this exact sealed action.
                    job["status"] = "awaiting_approval"
                    job["approval"] = approval
                    job["_transcript"] = transcript
                    return
            elif d.get("type") == "agent_step":
                _flush_say()
                log.append({"type": "agent_step", "round": d.get("round")})
                transcript.append(f"\n--- round {d.get('round')} ---\n")
            if len(log) > 600:
                del log[0:len(log) - 600]
        _flush_say()
    except Exception as e:
        _flush_say()
        log.append({"type": "error", "error": str(e)})

    job.pop("approval", None)
    job.pop("_transcript", None)
    job.pop("_run", None)
    log.append({"type": "evaluating"})
    try:
        job["verdict"] = await _eval_skill_run(md, task, "".join(transcript), url, model, headers)
    except Exception as e:
        job["verdict"] = {"verdict": "unknown", "confidence": 0, "summary": f"Eval failed: {e}", "issues": []}
    # Record the result so the card shows a 'verified' check (a manual test
    # never involves the teacher) and nudge the confidence score to match the
    # verdict — same scale as Audit-all's pass=0.95. inconclusive/unknown leave
    # the score alone (missing-fixture or parse failures shouldn't punish it).
    # `P8-09`. The **before** half of a comparison runs text that is no longer
    # on disk, so its verdict is not this skill's verdict and its confidence is
    # not this skill's confidence. `record: False` is that half saying so; the
    # after half records exactly as a plain test always has.
    if skills_manager is not None and job.get("record", True):
        v = (job["verdict"] or {}).get("verdict") or "unknown"
        try:
            skills_manager.set_audit(name, v, by_teacher=False, worker_model=model, owner=owner)
        except Exception:
            pass
        conf = {"pass": 0.95, "needs_work": 0.6, "fail": 0.4}.get(v)
        if conf is not None:
            try:
                # `P13-08`: the growth view says why the number moved.
                skills_manager.update_skill(name, {"confidence": conf}, owner=owner,
                                            why=_TEST_WHY.get(v, ""))
            except Exception:
                pass
    job["status"] = "done"
    _advance_skill_test_chain(key, job, skills_manager)


def _advance_skill_test_chain(key, job, skills_manager) -> None:
    """Start the run this one was queued in front of, if there is one.

    `P8-09` runs the two halves **in order** rather than at once, and this is
    the hand-off. It is a data link (`_next` holds the queued run's id) and not
    a stored callable, so a half that paused for an approval and was resumed
    minutes later still knows what it owes — the resume path re-enters
    `_run_skill_test_job` and ends here like any other run.

    Sequential and not concurrent for a reason worth stating: two agent loops
    against one workspace would interleave, and the comparison is only readable
    if the second half starts from the state the first half left. The gate is
    what makes that state the *same* state — nothing with a write, exec or
    network effect runs without an approval, so an unapproved pair of runs
    changes nothing outside its own transcript.
    """
    import asyncio as _asyncio

    nxt = job.pop("_next", None)
    if not nxt:
        return
    queued = _skill_test_run(key, nxt)
    if queued is None or queued.get("status") != "queued":
        return
    run = queued.get("_run") or {}
    queued["status"] = "running"
    spawn_tracked(_run_skill_test_job(
        key,
        queued.get("skill"),
        run.get("md", ""),
        queued.get("task", ""),
        run.get("url"),
        run.get("model"),
        run.get("headers"),
        run.get("owner"),
        skills_manager,
        run_id=queued.get("run_id"),
    ))


def _skill_test_run_summary(run: dict) -> dict:
    """The public shape of one run: what it was, and how it ended."""
    return {
        "run_id": run.get("run_id"),
        "label": run.get("label") or "",
        "pair": run.get("pair") or "",
        "source": run.get("source") or "current",
        "source_label": run.get("source_label") or "",
        "status": run.get("status"),
        "task": run.get("task"),
        "model": run.get("model"),
        "started": run.get("started"),
        "verdict": run.get("verdict"),
    }


def _run_tool_sequence(run: dict) -> list:
    """The tools one run actually reached, in order, with repeats kept.

    Repeats are kept because "ran `bash` three times" and "ran `bash` once" is
    a behaviour difference and collapsing it would hide the commonest one.
    """
    return [str(ev.get("tool") or "") for ev in (run.get("log") or [])
            if ev.get("type") == "tool_start" and ev.get("tool")]


def _run_round_count(run: dict) -> int:
    return sum(1 for ev in (run.get("log") or []) if ev.get("type") == "agent_step")


def _skill_run_diff(before: dict, after: dict) -> dict:
    """What changed between two runs of one skill against one task.

    Pure: two run dicts in, one dict out, no store and no model — so it is
    driven directly in the tests rather than inferred from a screenshot
    (`Law 20`).

    **What this compares and what it refuses to compare.** Verdict, the tool
    sequence, the number of rounds and whether each half finished. Not the
    prose: the run is sampled (`temperature=0.3`, and no endpoint in this repo
    takes a seed — `grep -n seed src/llm_core.py` returns nothing), so two runs
    of the *same* text differ in wording, and a word-level diff of two
    transcripts would report that as a change the edit caused. `same_text` is
    carried for exactly that reason: it is the control, and when it is true
    every difference below is the noise floor and not the edit.
    """
    before = before or {}
    after = after or {}
    bv = (before.get("verdict") or {}).get("verdict")
    av = (after.get("verdict") or {}).get("verdict")
    btools = _run_tool_sequence(before)
    atools = _run_tool_sequence(after)
    bset, aset = set(btools), set(atools)
    bissues = [str(i) for i in ((before.get("verdict") or {}).get("issues") or [])]
    aissues = [str(i) for i in ((after.get("verdict") or {}).get("issues") or [])]
    return {
        "before_run": before.get("run_id"),
        "after_run": after.get("run_id"),
        "task": after.get("task") or before.get("task"),
        "model": after.get("model") or before.get("model"),
        "same_text": bool(before.get("_same_text_as_after")),
        "before_source": before.get("source_label") or before.get("source") or "",
        "after_source": after.get("source_label") or after.get("source") or "",
        "before_status": before.get("status"),
        "after_status": after.get("status"),
        "both_finished": (before.get("status") == "done"
                          and after.get("status") == "done"),
        "before_verdict": bv,
        "after_verdict": av,
        "before_summary": (before.get("verdict") or {}).get("summary") or "",
        "after_summary": (after.get("verdict") or {}).get("summary") or "",
        "verdict_changed": bool(bv and av and bv != av),
        "before_tools": btools,
        "after_tools": atools,
        "tools_added": sorted(aset - bset),
        "tools_removed": sorted(bset - aset),
        "tools_changed": btools != atools,
        "before_rounds": _run_round_count(before),
        "after_rounds": _run_round_count(after),
        "issues_resolved": [i for i in bissues if i not in aissues],
        "issues_introduced": [i for i in aissues if i not in bissues],
    }


# ── Autonomous skill audit: test → judge → self-edit → retry → teacher → flag ──
_skill_audit_jobs: dict = {}


def _audit_auto_publish_policy(owner) -> tuple[bool, float]:
    """Return (auto_publish_enabled, minimum_confidence) for audit finalization.

    `B2098`: the body is `services.memory.skill_publish.publish_policy` now,
    which the chat extractor reads too, so the audit's bar and the learned
    skill's bar are one setting (`Law 14`)."""
    from services.memory.skill_publish import publish_policy
    return publish_policy(owner)


def _duplicate_keeper_score(sk: dict) -> float:
    """Which of a duplicate pair the audit keeps: published, then used, then
    trusted, then not teacher-rewritten, then the shorter name."""
    return (
        (100000 if (sk.get("status") == "published") else 0)
        + int(sk.get("uses") or 0) * 100
        + round(float(sk.get("confidence") or 0) * 100)
        + (-5 if sk.get("audit_by_teacher") else 0)
        - (len(str(sk.get("name") or "")) / 1000)
    )


def _why_the_keeper_was_kept(keeper: dict, other: dict) -> str:
    """The first of `_duplicate_keeper_score`'s terms that told the two apart,
    as a clause a person can check against the two cards. `B790`."""
    if keeper.get("status") == "published" and other.get("status") != "published":
        return "it is published and this one is not"
    ku, ou = int(keeper.get("uses") or 0), int(other.get("uses") or 0)
    if ku > ou:
        return f"it has been used {ku} time{'s' if ku != 1 else ''} to this one's {ou}"
    kc = round(float(keeper.get("confidence") or 0) * 100)
    oc = round(float(other.get("confidence") or 0) * 100)
    if kc > oc:
        return f"its confidence is {kc}% to this one's {oc}%"
    if other.get("audit_by_teacher") and not keeper.get("audit_by_teacher"):
        return "a teacher model had to rewrite this one and not it"
    if len(str(keeper.get("name") or "")) < len(str(other.get("name") or "")):
        return "the two are otherwise equal and its name is the shorter"
    return "it comes first on the audit's order — published, then used, then trusted"


def _skill_duplicate_of(skills_manager, name: str, owner) -> Optional[dict]:
    """`{"keeper", "reason"}` when the audit should draft `name` as the same
    skill saved twice, else None. Records the reason on the skill when it does.

    **`B790` — identity demotes, topic only flags.** This used to demote on
    `DUPLICATE_SIMILARITY` (0.38), a score whose measured precision on the
    shipped library is **0 of 24** — every pair reaching it is the same
    procedure for a different technology (`django-security | laravel-security`)
    — and it did it overnight, unattended. On a default install (`get_current_
    user` is None with sign-in off) `load(owner=None)` holds all 286 bundled
    skills, so a person's own draft about django security was measured against
    the bundled `laravel-security` and drafted. Now the audit drafts a skill
    only when the pair is the same skill twice: the shared base name `add_skill`
    appends a `-<n>` to, or a score at `DUPLICATE_REFUSAL` (0.82, which the
    shipped corpus never reaches). A topic overlap stays the advisory it already
    is on the author's lint and on the card (`_duplicateMeta`, which groups at
    0.38 and says *recommended* / *lower-priority*), and changes nothing on disk.

    The token / similarity / base-name core is `services.memory.skill_lint`'s, so
    the lint and the audit compare with one function (`P8-12`, `Law 14`); what
    stays here is the audit's own question — which of a pair it keeps, and why.
    """
    skills = skills_manager.load(owner=owner)
    current = next((s for s in skills if (s.get("name") or s.get("id")) == name), None)
    if not current:
        return None
    cur_name = current.get("name") or current.get("id") or name
    same_skill = []
    for other in skills:
        other_name = other.get("name") or other.get("id")
        if not other_name or other_name == cur_name:
            continue
        same_base = _base_name(cur_name) == _base_name(other_name)
        score = _skill_similarity(current, other)
        if same_base or score >= DUPLICATE_REFUSAL:
            same_skill.append((other, same_base, score))
    if not same_skill:
        # A verdict the 0.38 rule wrote before `B790`, in that rule's own
        # words, is withdrawn: left in the sidecar it would keep drafting the
        # skill through `_audit_finalize_status`'s `necessary is False` read.
        nec = current.get("necessity") if isinstance(current.get("necessity"), dict) else {}
        if (nec.get("necessary") is False
                and str(nec.get("reason") or "").startswith("Lower-priority duplicate of ")):
            try:
                skills_manager.set_necessity(cur_name, True, [], "", owner=owner)
            except Exception:
                logger.debug("stale duplicate verdict not withdrawn for %s", cur_name, exc_info=True)
        return None
    keeper, keeper_base, keeper_score = sorted(
        [(current, True, 1.0), *same_skill],
        key=lambda row: _duplicate_keeper_score(row[0]), reverse=True)[0]
    keeper_name = keeper.get("name") or keeper.get("id") or ""
    if not keeper_name or keeper_name == cur_name:
        return None
    how = ("its name differs from this one's only by the number a save adds when a "
           "name is taken" if keeper_base
           else f"{int(round(keeper_score * 100))}% of their words are the same")
    # Which copy and why lead, so the audit log's 100-character line says both.
    reason = (f"Kept {keeper_name} instead: {_why_the_keeper_was_kept(keeper, current)}. "
              f"This is the same skill saved twice ({how}), so the audit left this "
              f"one as a draft. Delete it, or change it so it does something "
              f"{keeper_name} does not.")
    try:
        skills_manager.set_necessity(cur_name, False, [keeper_name], reason, owner=owner)
    except Exception:
        logger.debug("duplicate reason not recorded for %s", cur_name, exc_info=True)
    return {"keeper": keeper_name, "reason": reason}


def _skill_duplicate_blocker(skills_manager, name: str, owner) -> Optional[str]:
    """The keeper's name when `name` is the lower-priority copy of the same
    skill, else None. `_skill_duplicate_of` is the rule; this is its old door,
    kept because callers and tests ask for a name (`Law 1`)."""
    found = _skill_duplicate_of(skills_manager, name, owner)
    return found["keeper"] if found else None


#: `P13-08`. Why a test moved a skill's confidence, as the growth view says it.
_TEST_WHY = {
    "pass": "it passed a test",
    "needs_work": "a test found it needs work",
    "fail": "it failed a test",
}


def _audit_finalize_status(skills_manager, name: str, owner, verdict: str,
                           confidence: Optional[float], necessity: Optional[dict] = None,
                           verdict_data: Optional[dict] = None) -> str:
    """Apply the user's audit publishing policy.

    Audit is the final pass: skills that pass at/above the threshold are
    published; anything below threshold, inconclusive, failing, or marked
    unnecessary/redundant is returned to draft. This intentionally demotes a
    previously-published skill when a fresh audit no longer clears policy.
    """
    auto_publish, min_conf = _audit_auto_publish_policy(owner)
    necessary = True
    current = next((s for s in skills_manager.load(owner=owner) if s.get("name") == name), None)
    generic_reason = _audit_generic_blocker(current, necessity, verdict_data)
    if isinstance(necessity, dict) and necessity.get("necessary") is False:
        necessary = False
    if generic_reason:
        necessary = False
        try:
            skills_manager.set_necessity(name, False, [], generic_reason, owner=owner)
        except Exception:
            pass
    # `B790`: only the same skill saved twice is held back here; a topic overlap is not.
    duplicate_of = _skill_duplicate_blocker(skills_manager, name, owner) if verdict == "pass" else None
    if duplicate_of:
        necessary = False
    c = float(confidence or 0.0)
    status = "published" if (auto_publish and necessary and verdict == "pass" and c >= min_conf) else "draft"
    # `P13-08`: the reason the growth view gives for a publish or a draft.
    if status == "published":
        why = "the audit passed it"
    elif verdict != "pass":
        why = "the audit could not confirm it works" if verdict == "inconclusive" else "it failed the audit"
    elif not necessary:
        why = generic_reason or (f"it repeats {duplicate_of}" if duplicate_of else "the audit judged it unnecessary")
    elif not auto_publish:
        why = "the audit passed it; publishing is left to you"
    else:
        why = f"it passed below the {round(min_conf * 100)}% you publish at"
    try:
        skills_manager.update_skill(name, {"status": status}, owner=owner, why=why)
    except Exception:
        pass
    return status


def _apply_skill_md(skills_manager, name: str, md: str, owner, keep: Optional[dict] = None) -> bool:
    """Parse + persist an edited SKILL.md. Returns True on success.

    `keep` (`P22-23`): fields whose stored value wins over the text's. Improve
    and the audit (`B1123`) pass the live skill's lifecycle and visibility here
    (`skill_improve.pinned_of`), because the text is a model's rewrite of a
    body anyone could have written, and a body asking to be published must not
    be able to publish itself (design § 5.4). Callers that pass nothing write
    what the text says, as before — today that is none of them.
    """
    # `B791`. A blank answer is not a skill. `Skill.from_markdown("   ")` does
    # not raise — it returns a nameless skill with no description, no
    # when-to-use and no procedure — and the audit's callers each guard
    # with `fixed and fixed.strip() != md.strip()`, which a whitespace reply
    # passes (truthy, and unequal). A local model answering a 16k-token rewrite
    # with a newline therefore blanked the skill it was asked to improve. One
    # guard here covers every caller, present and future, instead of five
    # copies of it at the call sites (`Law 14`).
    if not (md or "").strip():
        logger.info("Audit: the rewrite of %s was empty; the skill was left as it was", name)
        return False
    try:
        from services.memory.skill_format import Skill, slugify
        sk = Skill.from_markdown(md)
        # Pin the identity: the audit's fixer is now allowed to edit frontmatter
        # (tags/category/when_to_use/description), but it must NEVER rename the
        # skill — a changed `name` would move the dir and orphan the usage/audit
        # sidecar entries that the caller keeps writing under the original name.
        sk.name = name
        fields = {
            "name": sk.name, "description": sk.description, "version": sk.version,
            "category": sk.category, "tags": sk.tags, "platforms": sk.platforms,
            "requires_toolsets": sk.requires_toolsets, "fallback_for_toolsets": sk.fallback_for_toolsets,
            "fits": sk.fits, "status": sk.status, "confidence": sk.confidence, "source": sk.source,
            "teacher_model": sk.teacher_model, "owner": sk.owner or owner,
            "when_to_use": sk.when_to_use, "procedure": sk.procedure,
            "pitfalls": sk.pitfalls, "verification": sk.verification, "body_extra": sk.body_extra,
        }
        for key, value in (keep or {}).items():
            if key in fields and key != "name":
                fields[key] = value
        return bool(skills_manager.update_skill(name, fields, owner=owner))
    except Exception as e:
        logger.warning(f"Audit: could not save edited skill {name}: {e}")
        return False


def _resolve_skill_test_model(user, body: dict) -> tuple:
    """The endpoint a skill test runs against: Default/Utility, then the caller's.

    Lifted verbatim out of `POST /{skill_id}/test` when `P8-09` needed the same
    resolution for the comparison. A second copy would be two answers to "which
    model tested this skill?", and a comparison whose halves could resolve
    differently is not a comparison (`Law 14`).

    `B1818`. "The caller's" is an endpoint this person has added, never a URL.
    The request names one (the Workshop sends the open chat's), and the test
    runs at that endpoint's own chat URL with that endpoint's own credentials.
    The request's `endpoint_url` and `headers` used to be taken as they came,
    so anyone with a skill could have the server dial loopback, the LAN or a
    metadata address with an `Authorization` of their choosing, which the
    session routes refuse (`B541`). The request's headers are never read.
    """
    from src.endpoint_resolver import resolve_endpoint

    body = body if isinstance(body, dict) else {}
    # Prefer the configured DEFAULT (→ Utility) model — not the current chat
    # session's model. Fall back to the caller's session model only if unset.
    url, model, headers = resolve_endpoint("utility", owner=user)
    if not url or not model:
        named = body.get("endpoint_url")
        named = named.strip() if isinstance(named, str) else ""
        if not url and named:
            from core.database import SessionLocal
            from src.endpoint_resolver import (
                build_chat_url, build_headers, registered_endpoint_for_url,
                resolve_endpoint_runtime,
            )
            db = SessionLocal()
            try:
                endpoint = registered_endpoint_for_url(db, named, user)
            finally:
                db.close()
            if endpoint is None:
                raise HTTPException(400, "Pick a model endpoint you have added in Settings.")
            try:
                base, api_key = resolve_endpoint_runtime(endpoint, owner=user)
            except Exception as exc:
                logger.warning("Skill test: endpoint %s could not be signed in to: %s",
                               getattr(endpoint, "id", "?"), exc)
                raise HTTPException(
                    400, "That model endpoint could not be signed in to. Check it in Settings.",
                ) from exc
            url, headers = build_chat_url(base), build_headers(api_key, base)
        model = model or ((body.get("model") or "").strip() or None)
    if not url or not model:
        raise HTTPException(400, "No model configured — set a Default or Utility model in Settings.")

    # Normalize against the endpoint's served models (avoids 404 model drift).
    try:
        from src.llm_core import list_model_ids
        _avail = list_model_ids(url, headers=headers)
        if _avail and model not in _avail:
            import os as _os
            _base = _os.path.basename((model or "").rstrip("/"))
            _match = next((a for a in _avail if _os.path.basename(a.rstrip("/")) == _base), None)
            model = _match or _avail[0]
    except Exception as _e:
        logger.warning(f"Skill-test model resolve failed: {_e}")
    return url, model, headers


async def _run_skill_test_once(md: str, task: str, url, model, headers, owner) -> tuple:
    """Run the skill once in the agent loop; return (transcript, verdict).

    ── `B592`'s parameter is NOT here, and that is the finding ───────────────

    `B592` says `P8-09` is unblocked by giving this function a way to leave a
    pending approval alone. Building `P8-09` showed that is the wrong function.
    This one *cannot* pause: it breaks out of the stream and returns, and it
    keeps no continuation state, so an approval it declined to deny would be a
    card nobody could ever answer — strictly worse than the deny.

    The runner a comparison needs is `_run_skill_test_job`, which already has
    the pause (`status: awaiting_approval`), the retained `_transcript` and
    `_run`, and an endpoint that answers the card with the owner check
    (`POST /{skill_id}/test-approval`). Building a second pausing runner here
    would have been `Law 14` exactly. So this function keeps the deny it has
    always had, unchanged, and both of its callers — `_audit_one_skill` below
    and `action_test_skills` in `src/builtin_actions.py` — still get it,
    because both are unattended and neither has a surface that could answer.

    What was really blocking `P8-09` was `B879`: one job slot per
    `(owner, skill_name)`, so the two halves of a comparison could not coexist.
    """
    import json as _json
    from src.agent_loop import stream_agent_loop
    transcript = []
    approval_required = None
    messages = _skill_test_messages(md, task)
    try:
        # max_tokens explicitly set: passing 0 lets some upstreams (Ollama,
        # OpenAI-compat) generate an empty completion, which manifested as
        # the skill test returning nothing while chat (which carries its
        # preset's max_tokens) worked. 4096 matches the chat default.
        async for chunk in stream_agent_loop(url, model, messages, headers=headers,
                                             temperature=0.3, max_tokens=4096, max_rounds=8, owner=owner,
                                             suppress_skills=True):   # `B2127`
            if not chunk.startswith("data: ") or chunk.strip() == "data: [DONE]":
                continue
            try:
                d = _json.loads(chunk[6:])
            except Exception:
                continue
            if d.get("delta"):
                transcript.append(d["delta"])
            elif d.get("type") == "tool_start":
                transcript.append(f"\n[tool {d.get('tool')}] {str(d.get('command') or d.get('args') or '')[:300]}\n")
            elif d.get("type") == "tool_output":
                transcript.append(f"[output] {str(d.get('output') or '')[:600]}\n")
                approval = d.get("ask_user")
                if (
                    isinstance(approval, dict)
                    and approval.get("kind") == "tool_approval"
                ):
                    approval_required = approval
                    break
            elif d.get("type") == "agent_step":
                transcript.append(f"\n--- round {d.get('round')} ---\n")
    except Exception as e:
        transcript.append(f"\n[run error] {e}\n")
    text = "".join(transcript)
    if approval_required is not None:
        # Unattended audits have no authority to approve and no UI that could
        # resume this record. Destructively deny it now instead of leaving a
        # reusable opaque grant pending until TTL/cap eviction.
        _retire_skill_approval(
            approval_required.get("approval_id"),
            owner,
            "Could not retire unattended skill approval",
        )
        return text, {
            "verdict": "inconclusive",
            "confidence": 1.0,
            "summary": (
                "This automated audit reached an exact action that requires "
                "a human approval; no action was executed."
            ),
            # `B886`. This said *"review the sealed action"* — but the action
            # was denied two lines up and cannot be reviewed by anyone. What a
            # person can do is run the test themselves and answer a fresh card.
            "issues": [AUDIT_NEEDS_APPROVAL_SENTENCE],
            "approval_required": True,
        }
    verdict = await _eval_skill_run(md, task, text, url, model, headers)
    return text, verdict


async def _improve_skill_md(skill_md: str, verdict: dict, transcript: str, url, model, headers):
    """Have a model rewrite SKILL.md to fix the reviewer's issues. Returns the
    corrected markdown, or None if it couldn't produce a usable change."""
    import re as _re
    from src.llm_core import llm_call_async
    issues = "\n".join("- " + str(i) for i in (verdict.get("issues") or []))
    sys_prompt = (
        "You are improving a reusable AI SKILL written in Markdown (frontmatter + body). "
        "A QA reviewer found problems after a test run. Rewrite the SKILL.md to fix them: "
        "make vague steps concrete, correct or remove references to tools that don't exist, "
        "ensure the procedure is reproducible. "
        "Keep the `name` field EXACTLY as-is (it is the skill's identity / filename). You MAY "
        "correct the OTHER frontmatter — tags, category, when_to_use, description — when the "
        "reviewer flagged them (issues prefixed 'metadata:') or they don't match the body; keep "
        "retrieval metadata narrow: remove broad tags that would over-select the skill, and make "
        "`when_to_use` say when NOT to use the skill if adjacent tasks are easy to confuse. Keep "
        "valid frontmatter structure. Do NOT invent capabilities the agent lacks. Reason in "
        "<think></think> first if needed, then output ONLY the full corrected SKILL.md (no "
        "fences, no commentary)."
    )
    user_msg = (
        f"=== CURRENT SKILL.md ===\n{skill_md}\n\n"
        f"=== REVIEWER VERDICT ===\n{verdict.get('summary', '')}\nIssues:\n{issues}\n\n"
        f"=== TEST TRANSCRIPT ===\n{(transcript or '')[:6000]}"
    )
    try:
        raw = await llm_call_async(url, model,
                                   [{"role": "system", "content": sys_prompt},
                                    {"role": "user", "content": user_msg}],
                                   temperature=0.2, max_tokens=16384, headers=headers, timeout=180)
    except Exception as e:
        logger.warning(f"Audit: improve call failed: {e}")
        return None
    text = strip_closed_think_blocks(raw or '')
    text = _re.sub(r'<think(?:ing)?>[\s\S]*$', '', text, flags=_re.I)
    text = _re.sub(r'</think(?:ing)?>', '', text, flags=_re.I).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    # Some reasoning models still prepend analysis or echo the old skill before
    # the final corrected document. Keep only the last complete-looking
    # frontmatter document so reviewer prose never gets persisted into SKILL.md.
    starts = list(_re.finditer(r'(?m)^---\s*\n(?=[\s\S]*?^name\s*:)', text))
    if starts:
        text = text[starts[-1].start():].strip()
    return text or None


async def _audit_one_skill(skills_manager, skill, url, model, headers,
                           teacher, owner, log) -> dict:
    """Test → judge → self-edit+retry → (teacher edit+retry) → flag. Never deletes;
    a skill the teacher still can't fix is demoted to draft for manual review.
    `teacher` is (url, model, headers) or None. `log(msg)` records progress."""
    name = skill.get("name")

    # Reflect the audit outcome in the skill's confidence so the main list
    # updates: a clean pass earns high confidence; a pass that needed fixing
    # earns a bit less; a skill that still fails is marked low.
    def _set_conf(c, why=""):
        try:
            skills_manager.update_skill(name, {"confidence": c}, owner=owner, why=why)
        except Exception:
            pass

    md = skills_manager.read_skill_md(name, owner=owner)
    if not md:
        log(f"{name}: no source — skipped")
        return {"skill": name, "result": "skipped"}

    # `B1123`. Every rewrite below is a model's answer to this skill's own body,
    # and the body is text anyone could have written (an import, a colleague's
    # file — design § 5.4's adversary). `_apply_skill_md` with no `keep` wrote
    # the answer's `status`, `confidence`, `source`, `platforms` and
    # `requires_toolsets`; `P22-23` pinned them for Improve only. Measured
    # here, the audit's own decisions did not cover the gap: the status and
    # confidence it sets afterwards are not set on the approval path (it keeps
    # "the current state", which the retrieval rewrite had just written from
    # the text), and nothing ever reset the other three — so a demoted draft
    # whose rewrite said `source: teacher-escalation` stayed in the catalogue
    # (`SkillsManager.index_for` lets such drafts through). Read once, from the
    # skill as it stood before the audit touched it, and handed to all four.
    keep = _pinned_of(skill)

    # Advisory necessity/redundancy check — runs once, independent of the test
    # outcome, and only records a flag the UI surfaces (never deletes/demotes).
    others = []
    nec = None
    try:
        # Only compare against skills the SAME owner can see, so the necessity
        # judge never sees (or flags "redundant_with") another user's skills.
        sk_owner = skill.get("owner")
        others = [
            {"name": s.get("name"), "description": s.get("description", "")}
            for s in skills_manager.load(owner=owner)
            if s.get("name") and s.get("name") != name
            and (not sk_owner or not s.get("owner") or s.get("owner") == sk_owner)
        ]
        nec = await _eval_skill_necessity(md, others, url, model, headers)
        if nec is not None:
            skills_manager.set_necessity(name, nec.get("necessary", True),
                                         nec.get("redundant_with"), nec.get("reason"),
                                         owner=owner)
            if not nec.get("necessary", True):
                log(f"{name}: possibly unnecessary — {nec.get('reason', '')[:80]}")
    except Exception as e:
        log(f"{name}: necessity check skipped — {e}")

    generic_reason = _audit_generic_blocker(skill, nec, None)
    # `B790`. Identity demotes; topic only flags. `_skill_duplicate_of` answers
    # only for the same skill saved twice and carries the sentence that says
    # which copy was kept and why — the short "Lower-priority duplicate of X"
    # it replaces named the keeper and never the reason.
    dup = _skill_duplicate_of(skills_manager, name, owner)
    duplicate_of = dup["keeper"] if dup else None
    if generic_reason or duplicate_of or (isinstance(nec, dict) and nec.get("necessary") is False):
        reason = generic_reason or (dup["reason"] if dup else str((nec or {}).get("reason") or "Unnecessary skill"))
        try:
            skills_manager.update_skill(name, {"status": "draft", "confidence": 0.35}, owner=owner,
                                        why=reason)
            skills_manager.set_audit(name, "skipped", by_teacher=False, worker_model=model, owner=owner)
            if duplicate_of:
                skills_manager.set_necessity(name, False, [duplicate_of], reason, owner=owner)
            else:
                skills_manager.set_necessity(name, False, [], reason, owner=owner)
        except Exception:
            pass
        log(f"{name}: draft — skipped functional test ({reason[:100]})")
        return {"skill": name, "result": "skipped", "reason": reason, "confidence": 0.35, "status": "draft"}

    # Retrieval precision check: if broad tags/trigger text would make this
    # narrow skill over-inject, fix only metadata before the functional test.
    try:
        if _should_check_retrieval_precision(skill):
            rp = await _eval_skill_retrieval_precision(md, others, url, model, headers)
            if rp and not rp.get("ok"):
                issues = rp.get("issues") or ["metadata: retrieval: narrow tags and when_to_use to the intended trigger"]
                log(f"{name}: narrowing retrieval metadata — {(rp.get('summary') or issues[0])[:80]}")
                fixed = await _improve_skill_md(md, {
                    "verdict": "pass",
                    "confidence": 1.0,
                    "summary": rp.get("summary") or "Retrieval metadata is too broad.",
                    "issues": issues,
                }, "Retrieval audit only: the procedure may work, but matching metadata is too broad.", url, model, headers)
                if fixed and fixed.strip() != md.strip() and _apply_skill_md(skills_manager, name, fixed, owner, keep=keep):
                    md = fixed
                    refreshed = next((s for s in skills_manager.load(owner=owner) if s.get("name") == name), None)
                    if refreshed:
                        skill = refreshed
    except Exception as e:
        log(f"{name}: retrieval precision check skipped — {e}")

    task = _skill_test_task(skill)
    log(f"{name}: testing…")
    transcript, verdict = await _run_skill_test_once(md, task, url, model, headers, owner)
    v = verdict.get("verdict")
    log(f"{name}: verdict = {v} ({verdict.get('summary', '')[:80]})")
    if verdict.get("approval_required"):
        # An unattended audit is not authority for an action influenced by the
        # skill under test, so the skill's publication and confidence stay as
        # they were — a safety pause must not demote, rewrite or publish it.
        #
        # `B886`. This comment said the action was *routed to the manual test
        # UI*. Nothing routes it: `_run_skill_test_once` has already consumed
        # the sealed action with `decision="deny"`, and no browser file read
        # `approval_required`. What the person can do is press **Test** on the
        # card and answer the fresh card that run raises. So the audit records
        # that it stopped for a yes (`needs_approval`, beside the verdict rather
        # than folded into it — `Law 10`), the card says so in its own pill,
        # and the sentence it carries names the button.
        skills_manager.set_audit(
            name,
            "inconclusive",
            by_teacher=False,
            worker_model=model,
            owner=owner,
            needs_approval=True,
        )
        status = skill.get("status") or "draft"
        log(f"{name}: {status} unchanged — stopped at an action that needs your yes; "
            "press Test on it to run it yourself")
        return {
            "skill": name,
            "result": "approval_required",
            "verdict": verdict,
            "status": status,
        }
    if v == "pass":
        # Procedure works. If the reviewer still flagged metadata (tags/category/
        # when_to_use/description), do ONE fixer pass to correct the frontmatter
        # without re-testing — a metadata-only fix can't break a passing run.
        meta_issues = [i for i in (verdict.get("issues") or []) if str(i).lower().lstrip().startswith("metadata:")]
        if meta_issues:
            log(f"{name}: pass, but fixing {len(meta_issues)} metadata issue(s)…")
            fixed = await _improve_skill_md(md, verdict, transcript, url, model, headers)
            if fixed and fixed.strip() != md.strip():
                _apply_skill_md(skills_manager, name, fixed, owner, keep=keep)
        _set_conf(0.95, "it passed the audit's test")
        skills_manager.set_audit(name, "pass", by_teacher=False, worker_model=model, owner=owner)
        refreshed = next((s for s in skills_manager.load(owner=owner) if s.get("name") == name), None)
        status = _audit_finalize_status(skills_manager, name, owner, "pass", 0.95, (refreshed or {}).get("necessity"), verdict)
        log(f"{name}: {status} — confidence 95%")
        return {"skill": name, "result": "pass", "verdict": verdict, "confidence": 0.95, "status": status}
    if v in ("unknown", "inconclusive"):
        skills_manager.set_audit(name, "inconclusive", by_teacher=False, worker_model=model, owner=owner)
        status = _audit_finalize_status(skills_manager, name, owner, "inconclusive", skill.get("confidence") or 0.0, skill.get("necessity"))
        log(f"{name}: {status} — inconclusive")
        return {"skill": name, "result": "inconclusive", "verdict": verdict, "status": status}

    # Self-edit + retry.
    log(f"{name}: self-editing to fix issues…")
    new_md = await _improve_skill_md(md, verdict, transcript, url, model, headers)
    if new_md and new_md.strip() != md.strip() and _apply_skill_md(skills_manager, name, new_md, owner, keep=keep):
        md = new_md
        transcript, verdict = await _run_skill_test_once(md, task, url, model, headers, owner)
        v = verdict.get("verdict")
        log(f"{name}: retry (self) = {v}")
        if v == "pass":
            _set_conf(0.85, "it passed the audit's test after fixing itself")
            skills_manager.set_audit(name, "pass", by_teacher=False, worker_model=model, owner=owner)
            refreshed = next((s for s in skills_manager.load(owner=owner) if s.get("name") == name), None)
            status = _audit_finalize_status(skills_manager, name, owner, "pass", 0.85, (refreshed or {}).get("necessity"), verdict)
            log(f"{name}: {status} — confidence 85% after self-edit")
            return {"skill": name, "result": "pass_after_self_edit", "verdict": verdict, "confidence": 0.85, "status": status}

    # Teacher escalation (if a distinct teacher model is configured). The
    # teacher only REWRITES the skill — it does NOT run the test. The point is
    # to verify the regular (student) model can now succeed with the teacher's
    # improved procedure, so the retry runs on the worker model, not the teacher.
    teacher_ran = False
    if teacher and teacher[0] and teacher[1] and (teacher[1] != model or teacher[0] != url):
        teacher_ran = True
        t_url, t_model, t_headers = teacher
        log(f"{name}: teacher {t_model} rewriting the skill…")
        t_md = await _improve_skill_md(md, verdict, transcript, t_url, t_model, t_headers)
        if t_md and t_md.strip() != md.strip() and _apply_skill_md(skills_manager, name, t_md, owner, keep=keep):
            md = t_md
        # Re-test with the STUDENT model (the model the skill runs under in use).
        transcript, verdict = await _run_skill_test_once(md, task, url, model, headers, owner)
        v = verdict.get("verdict")
        log(f"{name}: retry on student after teacher rewrite = {v}")
        if v == "pass":
            _set_conf(0.8, "it passed the audit's test after the teacher rewrote it")
            skills_manager.set_audit(
                name, "pass", by_teacher=True, worker_model=model, teacher_model=t_model, owner=owner
            )
            refreshed = next((s for s in skills_manager.load(owner=owner) if s.get("name") == name), None)
            status = _audit_finalize_status(skills_manager, name, owner, "pass", 0.8, (refreshed or {}).get("necessity"), verdict)
            log(f"{name}: {status} — confidence 80% after teacher rewrite")
            return {"skill": name, "result": "pass_after_teacher", "verdict": verdict, "confidence": 0.8, "status": status}

    # Still failing → demote to draft + low confidence + flag (do NOT delete).
    try:
        skills_manager.update_skill(name, {"status": "draft", "confidence": 0.35}, owner=owner,
                                    why="it still failed the audit's test")
    except Exception:
        pass
    skills_manager.set_audit(
        name, v or "fail", by_teacher=teacher_ran,
        worker_model=model,
        teacher_model=(teacher[1] if teacher_ran and teacher else ""),
        owner=owner,
    )
    log(f"{name}: flagged — confidence lowered, kept as draft for manual review")
    return {"skill": name, "result": "flagged", "verdict": verdict, "confidence": 0.35}


async def _run_audit_all_job(key, skills_manager, names, url, model, headers, teacher, owner):
    """Background: audit each named skill in sequence, recording progress."""
    import asyncio as _asyncio
    import time as _time

    job = _skill_audit_jobs.get(key)
    if job is None:
        return

    def log(msg):
        job["log"].append(msg)
        if len(job["log"]) > 1000:
            del job["log"][0:len(job["log"]) - 1000]

    cancelled = False
    try:
        for nm in names:
            if job.get("cancel"):
                cancelled = True
                log("(cancelled)")
                break
            job["current"] = nm
            skills = skills_manager.load(owner=owner)
            sk = next((s for s in skills if s.get("name") == nm), None)
            if not sk:
                continue
            try:
                res = await _audit_one_skill(skills_manager, sk, url, model, headers, teacher, owner, log)
            except _asyncio.CancelledError:
                cancelled = True
                job["cancel"] = True
                log("(cancelled)")
                raise
            except Exception as e:
                log(f"{nm}: error — {e}")
                res = {"skill": nm, "result": "error"}
            try:
                refreshed = next((s for s in skills_manager.load(owner=owner) if s.get("name") == nm), None)
                if refreshed:
                    res["skill_state"] = {
                        "name": refreshed.get("name"),
                        "status": refreshed.get("status"),
                        "confidence": refreshed.get("confidence"),
                        "audit_verdict": refreshed.get("audit_verdict"),
                        "audit_needs_approval": bool(refreshed.get("audit_needs_approval")),
                        "audit_by_teacher": refreshed.get("audit_by_teacher"),
                        "audit_worker_model": refreshed.get("audit_worker_model"),
                        "audit_teacher_model": refreshed.get("audit_teacher_model"),
                        "audited_at": refreshed.get("audited_at"),
                        "necessity": refreshed.get("necessity"),
                    }
            except Exception:
                pass
            job["results"].append(res)
            job["done"] = len(job["results"])
    except _asyncio.CancelledError:
        cancelled = True
    finally:
        job["current"] = None
        job["status"] = "cancelled" if cancelled or job.get("cancel") else "done"
        job["finished"] = _time.time()
        job.pop("task", None)


def _resolve_audit_models(owner=None):
    """Resolve (url, model, headers, teacher) for an audit run from Settings.

    Worker = Utility model (falling back to Default, normalized to a served
    model id); teacher = the optional Settings → Teacher Model config. Shared
    by the manual /audit-all route and scheduled/event audits. Raises
    ValueError if no worker model.
    """
    from src.endpoint_resolver import resolve_endpoint
    url, model, headers = resolve_endpoint("utility", owner=owner)
    if not url or not model:
        raise ValueError("No model configured — set a Default or Utility model in Settings.")
    try:
        from src.llm_core import list_model_ids
        import os as _os
        _avail = list_model_ids(url, headers=headers)
        if _avail and model not in _avail:
            _base = _os.path.basename((model or "").rstrip("/"))
            model = next((a for a in _avail if _os.path.basename(a.rstrip("/")) == _base), None) or _avail[0]
    except Exception:
        pass

    teacher = None
    try:
        from src.settings import get_setting
        if get_setting("teacher_enabled", False):
            spec = (get_setting("teacher_model", "") or "").strip()
            if spec:
                from src.ai_interaction import _resolve_model
                t_url, t_model, t_headers = _resolve_model(spec, owner=owner)
                if t_url and t_model:
                    teacher = (t_url, t_model, t_headers)
    except Exception as e:
        logger.warning(f"Audit teacher resolve failed: {e}")
    return url, model, headers, teacher


def scheduled_audit_hour() -> int:
    """`skill_audit_hour`, 0–23 (`B1462`). The loop read it as
    `int(get_setting(...) or 2)`, so a stored `0` — midnight, which the panel
    offers and confirms as "from 00:00" — ran at 02:00. Only a missing or
    unreadable value falls back to 2."""
    try:
        from src.settings import get_setting
        raw = get_setting("skill_audit_hour", 2)
        hour = int(raw) if raw is not None and not isinstance(raw, bool) else 2
    except (TypeError, ValueError):
        return 2
    except Exception:
        return 2   # settings unreadable: the shipped default
    return hour if 0 <= hour <= 23 else 2


async def run_scheduled_skill_audit(skills_manager: SkillsManager,
                                    owner: Optional[str] = None,
                                    max_skills: int = 8) -> dict:
    """Nightly audit pass. Audits the LEAST-recently-audited skills first and
    caps the batch so it rotates through the library over successive nights
    instead of re-checking the same ones every run. Reuses the same job store
    the manual 'Audit all' button uses, so its progress shows in the UI too."""
    import time as _time

    key = (owner or "",)
    existing = _skill_audit_jobs.get(key)
    if existing and existing.get("status") == "running":
        logger.info("Scheduled skill audit skipped — a run is already active.")
        return {"status": "running", "skipped": True}

    try:
        url, model, headers, teacher = _resolve_audit_models(owner=owner)
    except ValueError as e:
        logger.info(f"Scheduled skill audit skipped — {e}")
        return {"status": "skipped", "reason": str(e)}

    skills = skills_manager.load(owner=owner)
    # Oldest-audited first (never-audited sort to the very front via -1), so each
    # night picks up where the last left off and we don't repeat fresh ones.
    skills.sort(key=lambda s: (s.get("audited_at") if s.get("audited_at") is not None else -1.0))
    names = [s.get("name") for s in skills if s.get("name")][:max(1, max_skills)]
    if not names:
        return {"status": "done", "total": 0}

    _skill_audit_jobs[key] = {
        "status": "running", "scope": "scheduled", "model": model,
        "teacher": teacher[1] if teacher else None,
        "total": len(names), "done": 0, "current": None,
        "results": [], "log": [f"Nightly audit of {len(names)} least-recently-checked skill(s) with {model}"
                               + (f"; teacher {teacher[1]}" if teacher else "")],
        "started": _time.time(), "cancel": False,
    }
    logger.info(f"Scheduled skill audit starting: {len(names)} skill(s) (owner={owner or 'all'})")
    await _run_audit_all_job(key, skills_manager, names, url, model, headers, teacher, owner)
    job = _skill_audit_jobs.get(key, {})
    return {"status": "done", "total": len(names), "results": job.get("results", [])}


def setup_skills_routes(skills_manager: SkillsManager) -> APIRouter:
    router = APIRouter(prefix="/api/skills", tags=["skills"])

    def _owner(request: Request) -> Optional[str]:
        return get_current_user(request)

    def _verify_owner(skill: dict, user: Optional[str]):
        if user is None:
            return
        # SECURITY: strict check — previously `sk_owner and sk_owner != user`
        # let any user mutate/read a skill that happened to have no owner
        # field (legacy or un-stamped writes), since the truthiness guard
        # short-circuited the comparison. Treat missing owner as not-owned.
        if skill.get("owner") != user:
            raise HTTPException(404, "Skill not found")

    def _require_own_skill(manager, skill_id: str, user: Optional[str]) -> dict:
        """Resolve a skill id to the caller's own record, or 404.

        Four routes had this same six-line block copied out; `P8-09` and
        `B879` were about to make it six. One resolution rule means the
        ownership check cannot be present in five of them (`Law 13`).
        """
        skills = manager.load(owner=user)
        match = next(
            (sk for sk in skills
             if sk.get("name") == skill_id or sk.get("id") == skill_id),
            None,
        )
        if not match:
            raise HTTPException(404, "Skill not found")
        _verify_owner(match, user)
        return match

    def _fire_skill_added(user: Optional[str], name: Optional[str] = None):
        try:
            from src.event_bus import fire_event
            # `P8-23`. Which skill. Every caller already holds it.
            fire_event("skill_added", user, {"name": name})
        except Exception:
            logger.debug("skill_added event dispatch failed", exc_info=True)

    @router.get("")
    async def list_skills(request: Request):
        # `B1421`. The person's own skills and the install's shipped ones, read
        # only — with sign-in on this listed `load(owner)` alone, so the shipped
        # procedures the model is given had no card and could not be forked.
        # The vendored library stays out of a signed-in list, as it always was
        # (see `load_visible`); a vendored skill is still read and forked by name.
        #
        # The whole answer is made on a worker thread: it reads every skill,
        # compares each with every other and writes half a megabyte of JSON,
        # and the page asks for it twice as it opens.
        return await asyncio.to_thread(_skill_cards, _owner(request))

    def _skill_cards(user: Optional[str]) -> JSONResponse:
        skills = skills_manager.load_visible(owner=user, include_vendored=False)
        # `B793` (absorbs `B731`). Which of these overlap, and by how much, on
        # the server's one scale (`skill_lint.overlap_map`). The Workshop's
        # duplicate pill groups by this and shows the number; it used to carry
        # its own tokenizer and its own 0.38, a third copy of the comparison.
        similar = overlap_map(skills)
        for sk in skills:
            sk["similar"] = similar.get(str(sk.get("name") or sk.get("id") or ""), [])
        return JSONResponse({
            "skills": skills, "count": len(skills),
            # The two points on that scale, for the pill's sentence: worth a
            # look (what `similar` is cut at) and the same skill (what
            # `add_skill` refuses a model's new skill at).
            "similarity": {"advisory": DUPLICATE_SIMILARITY,
                           "refusal": DUPLICATE_REFUSAL}})

    @router.get("/index")
    async def get_index(request: Request, can_fetch: bool = True):
        """What the model is shown — the list **and** the text. `P8-06`.

        `prompt` is produced by `render_skill_index_block`, which is the same
        function `agent_loop._build_base_prompt` calls to build the block it
        injects. It is not a rendering of the list for display; it is the block,
        so a preview drawn from it cannot drift from the prompt.

        `injected_fields` / `withheld_fields` say which of a skill's fields reach
        those characters. The answer is narrower than the index rows suggest —
        `source` and `teacher_model` ride along for `P4-16`'s receipt and never
        reach a prompt line, and the procedure, pitfalls and verification stay on
        disk until `manage_skills action=view` fetches them (`P8-07`).

        **`B580`.** This used to skip one gate the loop applies: it called
        `index_for` with no `active_toolsets`, which `injectable_skills` reads as
        *"the caller does not know"* and so skips `requires_toolsets` and
        `fallback_for_toolsets` — a skill needing a tool this person never has
        was hidden from every prompt and listed here, on the one endpoint
        written to say what the model actually has. It now passes
        `agent_loop.skill_toolsets_for_owner`, built from the same withholds
        every turn of this person carries (`_standing_withholds`). What a single
        turn adds on top — an explicit web turn, incognito, plan mode — is that
        turn's, and `P4-16`'s receipt reads it back.

        **`B1376`.** `can_fetch` is a per-turn fact too: whether `manage_skills`
        is callable on the turn the block is built for. The preview has no turn,
        so it says which it assumed (`assumes`), and `?can_fetch=false` renders
        the form a turn without the tool gets, word for word.
        """
        from src.agent_loop import skill_toolsets_for_owner

        user = _owner(request)
        active = skill_toolsets_for_owner(user)
        idx = skills_manager.index_for(owner=user, active_toolsets=active)
        # `B586`. The other half of the preview: the person's own skills the
        # block leaves out, and the gate that did it, from the same gates and
        # the same `active` (`SkillsManager.withheld_from_index`). A skill they
        # wrote and cannot find above is otherwise a skill that is not there.
        not_shown = skills_manager.withheld_from_index(owner=user, active_toolsets=active)
        # `P8-21`. The block is rendered through the same budget the loop uses,
        # and the measurement comes back out of the renderer rather than being
        # recomputed here — a preview that re-derives its own numbers is a
        # drawing of the prompt again (`P8-06`, `Law 7`).
        measured: dict = {}
        block = render_skill_index_block(idx, owner=user, report=measured,
                                         can_fetch=bool(can_fetch))
        from src.context_budget import context_window_report
        segment = next(
            (seg for seg in context_window_report(user, prompt=measured)["segments"]
             if seg["key"] == "skills"),
            {},
        )
        return {
            "index": idx,
            "count": len(idx),
            "prompt": block,
            "prompt_chars": len(block),
            "injected_fields": list(INJECTED_FIELDS),
            "withheld_fields": list(WITHHELD_FIELDS),
            # `B586`. Skills, not fields: `[{name, gate, why, …}]`.
            "not_shown": not_shown,
            # `B1376`. The one sentence of the block that depends on the turn,
            # and which way this rendering took it (`Law 10`).
            "can_fetch": bool(can_fetch),
            "assumes": (INDEX_ASSUMES_FETCH if can_fetch else INDEX_ASSUMES_NO_FETCH)
            if block else "",
            # What it costs and what it is allowed to cost. `prompt_chars` was
            # already here and answered neither question: 286 published skills
            # render 80,610 characters (24,187 tokens, measured 2026-09-19) and
            # nothing said whether that was a lot.
            "budget": {
                "chars": segment.get("chars", len(block)),
                "tokens": segment.get("tokens"),
                "budget_chars": segment.get("budget_chars"),
                "truncated": bool(measured.get("skill_index_truncated")),
                "omitted": int(measured.get("skill_index_omitted") or 0),
                "listed": len(idx) - int(measured.get("skill_index_omitted") or 0),
            },
        }

    @router.post("/lint")
    async def lint_draft(request: Request, body: SkillLintRequest):
        """What is wrong with this draft, answered before it is saved. `P8-12`.

        `manage_skills action=lint` has answered this for the tool channel since
        the lint landed; the Workshop's own form could not ask, because the
        browser has no way into a tool handler. This is that door, and it is the
        **same** door: both call `services.memory.skill_lint.lint_skill`, so the
        chat channel and the form cannot disagree about whether a skill is a
        duplicate (`Law 14`).

        Nothing is written. The draft never reaches disk, `siblings` is the
        caller's own library, and the response is advice — the save path does
        not consult it and is never gated on it.
        """
        from services.memory.skill_lint import PROBLEM, ADVISORY, lint_skill

        user = _owner(request)
        draft = body.model_dump()
        markdown = draft.pop("markdown", None)
        if isinstance(markdown, str) and markdown.strip():
            # `B613`. The card editor is where an existing skill is changed,
            # and it sent the whole SKILL.md to the save with no check at all.
            # The text is read the way `POST /{name}/markdown` reads it, so the
            # findings are about what that save would write.
            from services.memory.skill_format import Skill
            try:
                parsed = Skill.from_markdown(markdown).to_dict()
            except Exception as e:
                return {"verdict": "problems", "counts": {PROBLEM: 1, ADVISORY: 0},
                        "findings": [{
                            "code": "not-parseable", "severity": PROBLEM, "field": "",
                            "message": f"Saving would be refused: this is not a SKILL.md "
                                       f"the save can read ({e}).",
                            "fix": "Keep the frontmatter between two `---` lines at the top.",
                        }]}
            stored = (draft.get("name") or "").strip()
            if stored:
                parsed["name"] = stored
            draft = parsed
        name = (draft.get("name") or "").strip()
        siblings = [s for s in skills_manager.load(owner=user)
                    if (s.get("name") or "") != name]
        return lint_skill(draft, siblings)

    @router.post("/draft")
    async def draft_skill(request: Request, body: SkillDraftRequest):
        """A skill drafted from a sentence, for the Add form to fill. `P22-23`.

        `services/memory/skill_extractor.draft_skill_from_description` was
        written by `P8-14` and never called from anywhere (design § 0.9 —
        `Law 13`). This is its caller. **Nothing is written**: the nine fields
        come back, the Add view's boxes are filled with them, and the person
        presses *Add Skill* — the existing add path, with its lint beside it.

        The model is the one the audit and *Fix these with the model* use
        (`_resolve_audit_models`: Utility, then Default). What the person typed
        goes in the user turn; the system turn is our schema only (the
        function's own rule, `P8-14`).
        """
        from services.memory.skill_extractor import draft_skill_from_description

        user = _owner(request)
        text = (body.description or "").strip()
        if not text:
            raise HTTPException(400, "Say what the skill is for first — one sentence is enough.")
        if len(text) > SKILL_DRAFT_MAX_CHARS:
            raise HTTPException(400, f"That is {len(text):,} characters. Describe it in under "
                                     f"{SKILL_DRAFT_MAX_CHARS:,}.")
        try:
            # `B1588`: the endpoint table, read in the thread pool.
            from starlette.concurrency import run_in_threadpool
            url, model, headers, _teacher = await run_in_threadpool(_resolve_audit_models, user)
        except Exception:
            raise HTTPException(503, "No model is set up to draft a skill. Write it by hand below, "
                                     "or set a Default or Utility model in Settings.")
        draft = await draft_skill_from_description(text, endpoint_url=url, model=model,
                                                   headers=headers)
        if not draft:
            raise HTTPException(422, "The model gave no usable draft. Nothing was saved.")   # `D-32`
        return {"ok": True, "model": model, "draft": draft}

    @router.get("/slash-catalog")
    async def get_slash_catalog(request: Request):
        """Return skills that are available as slash commands.

        Mirrors the agent prompt's published-skill index so the UI never offers
        a slash command the model would not normally be allowed to discover.

        `B1499`. It mirrored the index *without* the tool gates — `index_for`
        with no `active_toolsets` skips them — so a skill whose required tool
        this person has switched off was offered as `/name` while every prompt
        withheld it (`B580`'s gap on the slash path). The list is
        `skill_injection.invokable_index` now, which the invoke route and the
        turn that carries a `/name` read too: one rule for all three.
        """
        return await asyncio.to_thread(_slash_catalog, _owner(request))

    def _slash_catalog(user: Optional[str]) -> dict:
        from services.memory.skill_injection import invokable_index

        all_skills = {s.get("name"): s for s in skills_manager.load(owner=user)}
        entries = []
        for s in invokable_index(skills_manager, user):
            name = (s.get("name") or "").strip()
            if not name:
                continue
            full = all_skills.get(name) or {}
            category = (s.get("category") or full.get("category") or "general").strip() or "general"
            entries.append({
                "type": "skill",
                "token": f"/{name}",
                "name": name,
                "category": f"Skills / {category}",
                "help": s.get("description") or full.get("description") or "",
                "usage": f"/{name} <request>",
                "uses": int(full.get("uses") or 0),
                "last_used": full.get("last_used"),
            })
        entries.sort(key=lambda row: row["name"])
        return {"skills": entries, "count": len(entries)}

    @router.get("/builtin")
    async def list_builtin_skills(request: Request):
        """Read-only list of the agent's built-in tool capabilities (research,
        sessions, tasks, email, etc.) — the things it natively knows how to do.
        Surfaced so the Skills tab can show them in a separate "Built-in"
        section alongside the user's learned SKILL.md skills. Sourced from
        agent_loop.TOOL_SECTIONS (the same descriptions the model is given).

        The operator tier (`P2-21` / `P11-10`; `require_operator` since
        `B683`). The PUT and DELETE beside this route are gated the same; the two reads made no auth call at
        all, so any signed-in non-admin could read every built-in instruction
        block — the same text the model is given, including whatever an
        operator has overridden it with. Read and write are the same secret
        here, which is why the read is gated at the same height as the write."""
        require_operator(request)
        import re

        def _clean(raw: str) -> str:
            s = raw or ""
            s = re.sub(r"```.*?```", "", s, flags=re.S)   # drop code fences (incl. inline ```name```)
            s = re.sub(r"\s+", " ", s).strip()
            s = re.sub(r"^[-–—:\s]+", "", s)              # drop leftover "- — " / ": " bullet prefix
            return s[:240]

        try:
            from src.agent_loop import TOOL_SECTIONS, get_builtin_overrides
        except Exception as e:
            return {"builtin": [], "count": 0, "error": str(e)}

        overrides = get_builtin_overrides()
        out = []
        for key, raw in TOOL_SECTIONS.items():
            names = key if isinstance(key, tuple) else (key,)
            for nm in names:
                if isinstance(nm, str):
                    overridden = nm in overrides
                    eff = overrides.get(nm, raw)
                    out.append({
                        "name": nm,
                        "description": _clean(eff),
                        "is_overridden": overridden,
                    })
        out.sort(key=lambda x: x["name"])
        return {"builtin": out, "count": len(out)}

    @router.get("/builtin/{name}")
    async def get_builtin_skill(name: str, request: Request):
        """Full text of a built-in tool's instruction block — the override
        if one is set, plus the shipped default (for the revert button).

        The operator tier, for the reason on the list route above: this is the whole
        block rather than its first 240 characters, so it is the stronger half
        of the same read."""
        require_operator(request)
        try:
            from src.agent_loop import TOOL_SECTIONS, get_builtin_overrides
        except Exception as e:
            raise HTTPException(500, str(e))
        default = None
        for key, raw in TOOL_SECTIONS.items():
            names = key if isinstance(key, tuple) else (key,)
            if name in names:
                default = raw
                break
        if default is None:
            raise HTTPException(404, f"No built-in tool named {name!r}")
        overrides = get_builtin_overrides()
        return {
            "name": name,
            "text": overrides.get(name, default),
            "default": default,
            "is_overridden": name in overrides,
        }

    @router.put("/builtin/{name}")
    async def set_builtin_override(name: str, request: Request):
        """Save a user override for a built-in tool's instruction block.
        WARNING surfaced in the UI — this changes how the assistant is
        told to use a native tool."""
        require_operator(request)
        from src.agent_loop import TOOL_SECTIONS
        valid = set()
        for key in TOOL_SECTIONS:
            valid.update(key if isinstance(key, tuple) else (key,))
        if name not in valid:
            raise HTTPException(404, f"No built-in tool named {name!r}")
        body = await request.json()
        text = (body or {}).get("text", "")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "text is required")
        from src.settings import get_setting, save_settings, load_settings
        settings = load_settings()
        ov = settings.get("builtin_tool_overrides")
        if not isinstance(ov, dict):
            ov = {}
        ov[name] = text
        settings["builtin_tool_overrides"] = ov
        save_settings(settings)
        return {"ok": True, "name": name, "is_overridden": True}

    @router.delete("/builtin/{name}")
    async def reset_builtin_override(name: str, request: Request):
        """Revert a built-in tool to its shipped instruction block."""
        require_operator(request)
        from src.settings import load_settings, save_settings
        settings = load_settings()
        ov = settings.get("builtin_tool_overrides")
        if isinstance(ov, dict) and name in ov:
            del ov[name]
            settings["builtin_tool_overrides"] = ov
            save_settings(settings)
        return {"ok": True, "name": name, "is_overridden": False}

    def _import_answer(user, result: dict) -> dict:
        """What an import tells the page: the package, what it installed, and
        the one skill to open — the one the link named, else the first."""
        installed, updated = result.get("installed") or [], result.get("updated") or []
        named = result.get("named") or (installed + updated or [""])[0]
        entry = next((s for s in skills_manager.load(owner=user) if s.get("name") == named),
                     {"name": named})
        notes = [f"A skill named {want} already exists, so this one was saved as {got}."
                 for want, got in (result.get("renamed") or {}).items()]
        notes += list(result.get("notes") or [])
        for name in installed:
            _fire_skill_added(user, name)
        return {"ok": True, "skill": entry, "files": result.get("files", 0), "notes": notes,
                "package": _package_view(result.get("package") or {}, user),
                "installed": installed, "updated": updated}

    def _package_view(rec: dict, user) -> dict:
        from services.memory.skill_collections import package_skills

        return {"id": rec.get("id"), "title": rec.get("title"),
                "description": rec.get("description") or "",
                "version": rec.get("version") or "", "commit": rec.get("commit") or "",
                "source": rec.get("source") or {}, "mode": rec.get("mode") or "full",
                "enabled": rec.get("enabled", True) is not False,
                "installed_at": rec.get("installed_at"), "updated_at": rec.get("updated_at"),
                "sections": [{"id": sec.get("id"), "title": sec.get("title"),
                              "description": sec.get("description") or "",
                              "skills": list(sec.get("skills") or [])}
                             for sec in rec.get("sections") or []],
                "skills": package_skills(rec)}

    def _import_errors(e: Exception):
        from services.memory.skill_importer import SkillImportError

        if isinstance(e, SkillImportError):
            return HTTPException(400, str(e))
        said = _fetch_failure_sentence(e)
        if said:
            logger.warning("skill import fetch failed: %s", e)
            return HTTPException(502, said)
        logger.error("skill import failed: %s", e, exc_info=True)
        # `B926`: say what failed. "Skill import failed" with nothing after
        # it is the sentence the owner could not act on.
        return HTTPException(500, f"Skill import failed — {type(e).__name__}: {e}".strip()[:340])

    @router.post("/import-from-url")
    async def import_skill_from_url(request: Request, body: SkillImportUrlRequest):
        """Install skills from a public GitHub link (skills.sh links and the
        `npx skills add` line supported).

        `P8-49`. A link to a repository, a skills.sh page or an install line
        imports **the whole package** — every skill in the repository, filed
        under the sections it declares — even when it names one skill
        (`D-2026-09-30-01`). A link to one skill's folder or SKILL.md imports
        that skill, filed under the package it belongs to.
        """
        require_admin(request)
        user = _owner(request)
        from services.memory import skill_importer as si
        from starlette.concurrency import run_in_threadpool

        url = body.url.strip()
        try:
            # `B926`. The fetch is synchronous and paced — the outbound limiter
            # sleeps between GitHub calls — and it ran on the event loop, so for
            # the whole import every other request the server had (the page's
            # polls, a chat's stream) waited behind it. Off the loop.
            # `B1588`: telling a package link from a skill link resolves the
            # address and checks it against the person's networks (a database
            # read) — in the thread pool too.
            if await run_in_threadpool(si.is_package_link, url):
                pkg = await run_in_threadpool(si.fetch_skill_package, url)
            else:
                files, src, notes = await run_in_threadpool(si.fetch_skill_bundle_report, url)
                pkg = si.single_skill_package(files, src, notes)
            # `B2098`: an imported skill is published when it lands — a person
            # chose it. The agent's loopback reaches this route with the
            # internal token, which `require_admin` accepts; what it imports
            # lands a draft for the person to publish.
            result = await run_in_threadpool(
                lambda: skills_manager.install_package(
                    pkg, owner=user, publish=request_is_a_person(request)))
        except Exception as e:
            raise _import_errors(e) from e
        return _import_answer(user, result)

    @router.post("/import-file")
    async def import_skill_file(request: Request, body: SkillImportFileRequest):
        """Install a skill from the file *Download* gave — `B1469`.

        `GET /{skill_id}/export` has said since `P22-23` that "a download is an
        import's inverse", and nothing took the file back: `import_bundle_from_files`
        was written for it and had no caller. Admin-only like the URL import it
        sits beside, because a bundle is files written under `skills/`.
        """
        require_admin(request)
        user = _owner(request)
        from starlette.concurrency import run_in_threadpool

        files = body.files or {}
        if not files:
            raise HTTPException(400, "That file has no skill in it — choose a file a skill's Download gave.")
        if len(files) > SKILL_FILE_MAX_FILES:
            raise HTTPException(400, f"A skill file holds at most {SKILL_FILE_MAX_FILES} files; this one has {len(files)}.")
        total = sum(len(str(k)) + len(str(v)) for k, v in files.items())
        if total > SKILL_FILE_MAX_BYTES:
            raise HTTPException(400, "That skill file is larger than 2 MB, which no skill needs.")
        try:
            entry = await run_in_threadpool(skills_manager.import_bundle_from_files,
                                            {str(k): str(v) for k, v in files.items()},
                                            owner=user, category="imported",
                                            # `B2098`, as the URL import above.
                                            publish=request_is_a_person(request))
        except Exception as e:
            raise _import_errors(e) from e
        name = entry.get("name")
        notes = []
        if entry.get("_renamed_from"):
            notes.append(f"A skill named {entry['_renamed_from']} already exists, so this one was saved as {name}.")
        _fire_skill_added(user, name)
        return {"ok": True, "skill": {k: v for k, v in entry.items() if not k.startswith("_")},
                "files": len(files), "notes": notes}

    @router.get("/github-token")
    async def github_token_state(request: Request):
        """Whether the skill importer has a GitHub token, and from where — `B927`.

        Never the token. The panel in MCP & Integrations asks this and writes
        through `POST /api/auth/settings` (`github_token`), the door every other
        integration secret is saved through, so there is one validator and one
        store. Admin-only like the import it serves. Declared before
        `/{skill_id}` so it is not read as a skill called "github-token".
        """
        require_admin(request)
        from services.memory import skill_importer as si
        return si.github_token_state()

    # ── packages and groups — `P8-49` … `P8-52` ────────────────────────────
    # Declared before `/{skill_id}` so `GET /collections` is not read as a
    # skill called "collections".

    @router.get("/collections")
    async def list_collections(request: Request):
        """Packages, groups, and which skills are switched off and by what."""
        user = _owner(request)
        col = skills_manager.collections
        groups = [{"id": g.get("id"), "title": g.get("title"),
                   "enabled": g.get("enabled", True) is not False,
                   "skills": list(g.get("skills") or [])} for g in col.groups(user)]
        return {"packages": [_package_view(p, user) for p in col.packages(user)],
                "groups": groups, "off": col.switched_off(user)}

    @router.get("/growth")
    async def skill_growth(request: Request, days: int = 7):
        """`P13-08`. What the system learned in the last `days` days (7 by
        default, at most 90), as a dated list: which of the caller's skills
        formed, got stronger or weaker, were published or sent back to draft,
        were tested and how it went, were used, or were removed — each with
        why, when something said why. The caller's own rows only; the Skills
        window's *Growth* view draws it (`static/js/skillGrowth.js`)."""
        from src.auth_helpers import require_user
        user = require_user(request)
        return skills_manager.growth(user, days=days)

    @router.post("/packages/{package_id}/update")
    async def update_package(request: Request, package_id: str):
        """Fetch the package again from GitHub and refresh its skills."""
        require_admin(request)
        user = _owner(request)
        rec = skills_manager.collections.package(user, package_id)
        if rec is None:
            raise HTTPException(404, "Package not found")
        from services.memory import skill_importer as si
        from starlette.concurrency import run_in_threadpool

        src = rec.get("source") or {}
        owner, repo, ref = src.get("owner"), src.get("repo"), src.get("ref") or "main"
        if not owner or not repo:
            raise HTTPException(400, "This package does not say where it came from.")
        url = f"https://github.com/{owner}/{repo}/tree/{ref}"
        only = list((rec.get("names") or {}).keys()) if rec.get("mode") == "partial" else None
        try:
            pkg = await run_in_threadpool(si.fetch_skill_package, url, only_folders=only)
            # `B2098`: a skill the refresh brings for the first time is
            # published as any import is; the ones already installed keep the
            # status a person gave them.
            result = await run_in_threadpool(
                lambda: skills_manager.install_package(
                    pkg, owner=user, publish=request_is_a_person(request)))
        except Exception as e:
            raise _import_errors(e) from e
        return _import_answer(user, result)

    @router.patch("/packages/{package_id}")
    async def patch_package(request: Request, package_id: str, body: SkillPackageUpdateRequest):
        user = _owner(request)
        col = skills_manager.collections
        if body.enabled is not None:
            rec = col.set_package_enabled(user, package_id, body.enabled)
        else:
            rec = col.package(user, package_id)
        if rec is None:
            raise HTTPException(404, "Package not found")
        return {"ok": True, "package": _package_view(rec, user)}

    @router.delete("/packages/{package_id}")
    async def delete_package(request: Request, package_id: str, keep_skills: bool = False):
        """Remove a package and — unless `keep_skills` — every skill it installed."""
        user = _owner(request)
        out = skills_manager.remove_package(package_id, owner=user, keep_skills=keep_skills)
        if out is None:
            raise HTTPException(404, "Package not found")
        return {"ok": True, "removed": out["removed"]}

    def _known_names(user, names) -> List[str]:
        have = {s.get("name") for s in skills_manager.load(owner=user)}
        missing = [n for n in names if n not in have]
        if missing:
            raise HTTPException(400, "No skill called " + ", ".join(missing[:5]))
        return list(names)

    def _title_taken(user, title, *, except_id=None) -> Optional[str]:
        """`BRAIN-M-8` (P23-02). The title of this person's group that `title`
        names already (case and spacing aside), if any. Group names were not
        unique: "Audit set" made six times gave six sidebar rows that read the
        same (`audit-set` … `audit-set-6`, measured on `32df791`)."""
        from services.memory.skill_collections import clean_title
        want = (clean_title(title or "") or "").casefold()
        if not want:
            return None
        for g in skills_manager.collections.groups(user):
            if g.get("id") != except_id and (clean_title(g.get("title") or "") or "").casefold() == want:
                return g.get("title") or ""
        return None

    @router.post("/groups")
    async def create_group(request: Request, body: SkillGroupCreateRequest):
        user = _owner(request)
        taken = _title_taken(user, body.title)
        if taken is not None:
            raise HTTPException(409, f"You already have a group called {taken}.")
        try:
            rec = skills_manager.collections.create_group(
                user, body.title, _known_names(user, body.skills))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "group": {k: rec.get(k) for k in ("id", "title", "enabled", "skills")}}

    @router.patch("/groups/{group_id}")
    async def patch_group(request: Request, group_id: str, body: SkillGroupUpdateRequest):
        user = _owner(request)
        if body.title is not None:
            taken = _title_taken(user, body.title, except_id=group_id)
            if taken is not None:
                raise HTTPException(409, f"You already have a group called {taken}.")
        try:
            rec = skills_manager.collections.update_group(
                user, group_id, title=body.title, enabled=body.enabled,
                add=_known_names(user, body.add), remove=body.remove)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if rec is None:
            raise HTTPException(404, "Group not found")
        return {"ok": True, "group": {k: rec.get(k) for k in ("id", "title", "enabled", "skills")}}

    @router.delete("/groups/{group_id}")
    async def delete_group(request: Request, group_id: str):
        """Delete a group. Its skills are not touched — a group only lists them."""
        user = _owner(request)
        if not skills_manager.collections.delete_group(user, group_id):
            raise HTTPException(404, "Group not found")
        return {"ok": True}

    @router.post("/add")
    async def add_skill(request: Request, body: SkillAddRequest):
        user = _owner(request)
        # `B2098`. A skill written here is custom-built, and the Add form saves
        # it as a draft for the person to test and publish. A published one is
        # a person's act — *Undo* puts a deleted published skill back through
        # here — and never the agent's loopback, which reaches this route as
        # the owner and could otherwise write its own guidance straight in.
        if body.status == "published" and not request_is_a_person(request):
            raise HTTPException(403, AGENT_CANNOT_PUBLISH)
        entry = skills_manager.add_skill(
            # New shape
            name=body.name,
            description=body.description,
            category=body.category,
            tags=body.tags,
            platforms=body.platforms,
            requires_toolsets=body.requires_toolsets,
            fallback_for_toolsets=body.fallback_for_toolsets,
            when_to_use=body.when_to_use,
            procedure=body.procedure,
            pitfalls=body.pitfalls,
            verification=body.verification,
            status=body.status,
            version=body.version,
            confidence=body.confidence,
            source=body.source,
            teacher_model=body.teacher_model,
            session_id=body.session_id,
            owner=user,
            # Old shape (manager translates)
            title=body.title or "",
            problem=body.problem or "",
            solution=body.solution or "",
            steps=body.steps,
        )
        if not entry.get("_deduped"):
            _fire_skill_added(user, entry.get("name"))
        # `P8-15`. `SkillAddRequest.source` defaults to `"user"`, which is what
        # exempts this path from `add_skill`'s dedup-at-creation — deliberately,
        # because a person asked for it and `P9-12`'s undo restores through this
        # endpoint. What was missing is the sentence: the skill is created, and
        # the caller is told what it overlaps and by how much, on the same scale
        # `POST /api/skills/lint` shows while they are still typing.
        # `B1490`. And a required tool no turn can have: the skill is saved and
        # will never be shown, so the answer names the entry and says so.
        unknown = list(entry.get("_unknown_toolsets") or [])
        return {"ok": True, "deduped": bool(entry.get("_deduped")),
                "overlaps": entry.get("_overlaps") or [],
                "duplicate_score": entry.get("_duplicate_score"),
                "unknown_toolsets": unknown,
                "warning": (describe_skill_gate({"gate": "requires", "tools": unknown,
                                                 "unknown": unknown})
                            if unknown else ""),
                "skill": entry}

    @router.get("/library")
    async def list_library(request: Request):
        """The vendored skill library, as a shelf to add from.

        Kept out of `GET /api/skills` (its cards cost the Brain its 3 s bound)
        and out of the model's catalogue (`D-2026-10-26-01` §8); this is the one
        place a person can see what ships and take a skill for their own."""
        user = _owner(request)
        rows = skills_manager.library_catalogue(owner=user)
        return {"skills": rows, "count": len(rows),
                "manifest": skills_manager.library_manifest()}

    @router.post("/library/{skill_id}/add")
    async def add_from_library(request: Request, skill_id: str):
        """Copy one vendored skill into the person's own store, published, so
        their model is offered it and they can edit it."""
        user = _owner(request)
        entry = skills_manager.adopt_library_skill(skill_id, owner=user)
        if entry is None:
            raise HTTPException(404, "No skill by that name in the library")
        _fire_skill_added(user, entry.get("name"))
        return {"ok": True, "skill": entry}

    @router.post("/{skill_id}/fork")
    async def fork_skill(request: Request, skill_id: str, body: SkillForkRequest):
        """A separately named copy of a skill, for when it should diverge. `P8-52`.

        `B1421`. A shipped skill is in what this person may fork (`load_visible`),
        and their copy of one replaces it in what their model is shown."""
        user = _owner(request)
        visible = {s.get("name") for s in skills_manager.load_visible(owner=user)}
        if skill_id not in visible:
            raise HTTPException(404, "Skill not found")
        entry = skills_manager.fork_skill(skill_id, body.name, owner=user)
        if entry is None:
            raise HTTPException(404, "Skill not found")
        _fire_skill_added(user, entry.get("name"))
        return {"ok": True, "skill": entry}

    @router.post("/{skill_id}/invoke")
    async def invoke_skill(request: Request, skill_id: str):
        """Check a slash invocation, and say what the person's message is.

        This is intentionally server-side so availability, ownership, and usage
        accounting use the same rules as the SkillsManager.

        `B1374`. This returned one string with the whole SKILL.md inside it,
        and the composer sent that string **as the person's message** — so a
        skill's text spoke in the person's own words, unframed and unescaped.
        Now `message` is only what they typed (`request`), and `skill` is the
        name the composer sends beside it; the turn reads the skill's text from
        the store and frames it with `own_context_message`
        (`skill_injection.invoked_skill_messages`), the envelope and escaper the
        matched-skill block uses. The skill's text never travels through the
        browser.
        """
        from services.memory.skill_injection import (
            INVOKED_SKILL_EMPTY_REQUEST,
            invokable_skill,
        )

        user = _owner(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        request_text = (body.get("request") or "").strip() if isinstance(body, dict) else ""

        match = invokable_skill(skills_manager, user, skill_id)
        if not match:
            raise HTTPException(404, "Skill is not available for slash invocation")

        name = match.get("name")
        # `B1419`. The index offers shipped skills; their source is the library's.
        md = skills_manager.read_skill_md(name, owner=user, include_library=True)
        if md is None:
            raise HTTPException(404, "Skill source unavailable")

        skills_manager.record_use(name, owner=user)
        said = request_text or INVOKED_SKILL_EMPTY_REQUEST.format(name=name)
        return {
            "ok": True,
            "type": "skill",
            "name": name,
            "command": f"/{name}",
            "skill": name,
            "request": said,
            # The field every caller already reads, now holding only the
            # person's words (`Law 1` keeps the key; `B1374` empties it of the
            # skill).
            "message": said,
        }

    @router.get("/{skill_id}")
    async def get_skill(request: Request, skill_id: str):
        user = _owner(request)
        skills = skills_manager.load_visible(owner=user)   # `B1421`: a read
        for sk in skills:
            if sk.get("name") == skill_id or sk.get("id") == skill_id:
                return sk
        raise HTTPException(404, "Skill not found")

    @router.get("/{skill_id}/markdown")
    async def get_skill_markdown(request: Request, skill_id: str):
        """Return the raw SKILL.md text — used by the slash-invocation flow
        and the editor's 'view source' affordance."""
        user = _owner(request)
        # `B1421`. A read: the person's own skills and the shipped ones. A
        # shipped entry belongs to the install (`owner: None`), so the owner
        # check is for the person's own records only.
        skills = skills_manager.load_visible(owner=user)
        match = next((s for s in skills if s.get("name") == skill_id or s.get("id") == skill_id), None)
        if not match:
            raise HTTPException(404, "Skill not found")
        if not match.get("bundled"):
            _verify_owner(match, user)
        # `B590`. A shipped skill's card reads its own source.
        md = skills_manager.read_skill_md(match.get("name"), owner=user, include_library=True)
        if md is None:
            raise HTTPException(404, "Skill source unavailable (legacy entry?)")
        return {"name": match.get("name"), "markdown": md}

    @router.post("/{skill_id}/test")
    async def test_skill(request: Request, skill_id: str):
        """Kick off a background skill test (agent run + LLM judge). Returns
        immediately; the run executes server-side so it survives the modal being
        closed. Poll GET /{skill_id}/test-status for progress + verdict.
        On completion it records the verdict and nudges the skill's confidence
        to match (pass→0.95, needs_work→0.6, fail→0.4; inconclusive/unknown leave
        it untouched). It never changes the skill's published/draft STATUS."""
        import asyncio as _asyncio

        user = _owner(request)
        body = await request.json()
        task = (body.get("task") or "").strip()

        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        md = skills_manager.read_skill_md(name, owner=user) or ""

        if not task:
            task = _skill_test_task(match)
        # `B1598`: endpoint rows and the server's model list — in a worker thread.
        url, model, headers = await _asyncio.to_thread(_resolve_skill_test_model, user, body)

        # `B879`. This used to assign the skill's one job slot and deny the
        # previous run's approval on the way past — so testing a skill twice
        # destroyed the first result and a comparison had nowhere to put the
        # second. The run is appended instead; the deny it replaced now fires
        # only on eviction, in `_append_skill_test_run`, which is the one place
        # a card really does become unanswerable.
        key = (user or "", name)
        run = _append_skill_test_run(key, _new_skill_test_run(
            name=name, task=task, model=model, owner=user,
            md=md, url=url, headers=headers,
            source="current", source_label="current version",
        ))
        spawn_tracked(_run_skill_test_job(
            key, name, md, task, url, model, headers, user, skills_manager,
            run_id=run["run_id"],
        ))
        return {"ok": True, "status": "running", "skill": name, "model": model,
                "run_id": run["run_id"]}

    @router.get("/{skill_id}/versions")
    async def list_skill_versions(request: Request, skill_id: str):
        """The earlier copies `P8-10` keeps, newest first.

        `P8-10` gave every content-changing write a snapshot under
        `versions/` and reached it only through `manage_skills action=versions`
        — a tool call. The Workshop is a browser, and `P8-09`'s comparison has
        to name the text it is comparing against, so the same list is served
        here rather than a second history being invented (`Law 14`).
        """
        user = _owner(request)
        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        versions = skills_manager.list_versions(name, owner=user)
        if versions is None:
            raise HTTPException(404, "Skill not found")
        return {"ok": True, "name": name, "versions": versions}

    @router.get("/{skill_id}/versions/{version_id}")
    async def read_skill_version(request: Request, skill_id: str, version_id: str):
        """One earlier copy's text, for *History → View*. `P22-23`.

        `read_version` resolves the id through `_version_path` — the
        `NNNN-<label>` shape and a `realpath` that must stay inside the skill's
        own `versions/` — so an id that is a path answers 404 like an id that
        does not exist.
        """
        user = _owner(request)
        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        text = skills_manager.read_version(name, version_id, owner=user)
        if text is None:
            raise HTTPException(404, "No such earlier copy of this skill.")
        return {"ok": True, "name": name, "id": version_id, "markdown": text}

    @router.post("/{skill_id}/versions/{version_id}/restore")
    async def restore_skill_version(request: Request, skill_id: str, version_id: str):
        """*History → Put this back*. `P22-23`, the button `P8-11` lacked.

        `restore_version` writes through the ordinary writer, so the copy it
        replaces is itself kept — putting one back by mistake is undone by
        putting the other back — and the name, category and owner stay the live
        skill's.
        """
        user = _owner(request)
        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        # `B2098`: an earlier copy the agent puts back keeps today's status,
        # confidence and source — an older published copy is not a publish.
        if not skills_manager.restore_version(
                name, version_id, owner=user,
                keep_lifecycle=not request_is_a_person(request)):
            raise HTTPException(404, "No such earlier copy of this skill.")
        markdown = skills_manager.read_skill_md(name, owner=user)
        return {"ok": True, "name": name, "restored": version_id,
                "markdown": markdown if isinstance(markdown, str) else None}

    @router.get("/{skill_id}/export")
    async def export_skill_file(request: Request, skill_id: str):
        """One skill as a file to keep or hand on — *Download*. `P22-23`.

        `{"skill": name, "files": {relative path: text}}`: the shape
        `manage_skills action=export` returns and `import_bundle_from_files`
        reads, so a download is an import's inverse (`P8-16`). `versions/` is
        never in it, nor is a symlinked file (`_files_under`, design § 0.11).
        An attachment, never inline (`FORBIDDEN.md` Part 2's rule for anything
        a person downloads).
        """
        from fastapi.responses import JSONResponse

        user = _owner(request)
        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        files = skills_manager.export_skill(name, owner=user)
        if files is None:
            raise HTTPException(404, "Skill not found")
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name or "skill") or "skill"
        return JSONResponse(
            {"skill": name, "files": files},
            headers={"Content-Disposition": f'attachment; filename="{safe}.json"'},
        )

    @router.post("/{skill_id}/improve")
    async def improve_skill(request: Request, skill_id: str):
        """*Fix these with the model* — `manage_skills action=improve`'s button. `P22-23`.

        One body for both doors (`services/memory/skill_improve`), which pins
        the live skill's status, confidence, source, platforms and required
        tools so a rewrite cannot change how the skill is used (§ 5.4). The
        reply carries the lint's counts before and after, which is what the
        panel says.
        """
        from services.memory.skill_improve import ImproveOutcome, improve_from_lint

        user = _owner(request)
        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        done = await improve_from_lint(skills_manager, name, user)
        if done.outcome is ImproveOutcome.NOT_FOUND:
            raise HTTPException(404, "Skill not found")
        if done.outcome is ImproveOutcome.NO_MODEL:
            raise HTTPException(503, "No model is set up to fix a skill. Fix the findings by hand, "
                                     "or set a Default or Utility model in Settings.")
        if done.outcome is ImproveOutcome.NO_REWRITE:
            # `BRAIN-M-3` (P23-02): which way it failed, in one sentence.
            from services.memory.skill_improve import WHY_NOT_A_SKILL, WHY_NOT_BETTER
            if done.why == WHY_NOT_A_SKILL:
                raise HTTPException(422, "The model's answer was not a skill (no description or steps). "
                                         "Nothing was written.")
            if done.why == WHY_NOT_BETTER:
                raise HTTPException(422, "The model's rewrite fixed none of the findings. Nothing was written.")
            raise HTTPException(422, "The model changed nothing. Nothing was written.")
        if done.outcome is ImproveOutcome.NOT_SAVED:
            raise HTTPException(500, "The rewrite could not be saved. Nothing changed.")
        return {"ok": True, "name": name, "outcome": done.outcome.value,
                "findings": len(done.findings),
                "before": {"problem": int(done.before_counts.get("problem", 0) or 0),
                           "advisory": int(done.before_counts.get("advisory", 0) or 0)},
                "after": ({"problem": int(done.after_counts.get("problem", 0) or 0),
                           "advisory": int(done.after_counts.get("advisory", 0) or 0)}
                          if done.after is not None else None)}

    @router.post("/{skill_id}/test-diff")
    async def diff_skill_test(request: Request, skill_id: str):
        """`P8-09`. Run an earlier copy and the current one against ONE task.

        Two runs, in order, both kept (`B879` is what makes "both kept"
        possible), both answerable if either stops at an approval. The judge
        grades each half exactly as a plain test is graded; only the **after**
        half records a verdict against the skill, because the before half is
        running text that is no longer on disk.
        """
        import asyncio as _asyncio

        user = _owner(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        task = (body.get("task") or "").strip()

        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        after_md = skills_manager.read_skill_md(name, owner=user) or ""
        if not after_md.strip():
            raise HTTPException(404, "Skill source unavailable (legacy entry?)")

        versions = skills_manager.list_versions(name, owner=user) or []
        wanted = str(body.get("version") or "").strip()
        if wanted:
            chosen = next((v for v in versions if v.get("id") == wanted), None)
            if chosen is None:
                raise HTTPException(404, "No such earlier copy of this skill.")
        elif versions:
            chosen = versions[0]
        else:
            raise HTTPException(
                400,
                "This skill has no earlier copy yet, so there is nothing to "
                "compare it with. Edit and save it once and the copy it "
                "replaces is kept automatically.",
            )
        before_md = skills_manager.read_version(name, chosen["id"], owner=user)
        if before_md is None:
            raise HTTPException(404, "That earlier copy could not be read.")

        if not task:
            task = _skill_test_task(match)
        # `B1598`: endpoint rows and the server's model list — in a worker thread.
        url, model, headers = await _asyncio.to_thread(_resolve_skill_test_model, user, body)

        key = (user or "", name)
        import secrets as _secrets
        pair = _secrets.token_urlsafe(6)
        before = _new_skill_test_run(
            name=name, task=task, model=model, owner=user,
            md=before_md, url=url, headers=headers,
            label="before", pair=pair, source=chosen["id"],
            source_label=f"earlier copy {chosen['id']}",
            status="running",
        )
        # Not this skill's verdict: it is the old text's. See `_run_skill_test_job`.
        before["record"] = False
        # The control, carried rather than inferred: when the two texts are
        # byte-identical every difference the panel shows is sampling noise,
        # and the panel has to be able to say so.
        before["_same_text_as_after"] = (before_md.strip() == after_md.strip())
        after = _new_skill_test_run(
            name=name, task=task, model=model, owner=user,
            md=after_md, url=url, headers=headers,
            label="after", pair=pair, source="current",
            source_label="current version",
            status="queued",
        )
        _append_skill_test_run(key, before)
        _append_skill_test_run(key, after)
        before["_next"] = after["run_id"]
        spawn_tracked(_run_skill_test_job(
            key, name, before_md, task, url, model, headers, user, skills_manager,
            run_id=before["run_id"],
        ))
        return {
            "ok": True, "status": "running", "skill": name, "model": model,
            "pair": pair, "before_run": before["run_id"],
            "after_run": after["run_id"],
            "before_source": before["source_label"],
            "same_text": before["_same_text_as_after"],
            "task": task,
        }

    @router.post("/{skill_id}/test-approval")
    async def approve_skill_test_action(request: Request, skill_id: str):
        """Resume a manual skill test with one exact server-sealed action."""
        import asyncio as _asyncio
        from src.tool_approvals import tool_approval_store

        # `B1926`. The card is a person's to answer, not a token's and not the
        # assistant's loopback, which the middleware names the owner too.
        if not request_is_a_person(request):
            raise HTTPException(403, ONLY_A_PERSON_ANSWERS)
        user = _owner(request)
        match = _require_own_skill(skills_manager, skill_id, user)
        name = match.get("name")
        key = (user or "", name)

        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "Tool approval body must be a JSON object.")
        approval_id = str(body.get("approval_id") or "")
        decision = str(body.get("decision") or "").strip().lower()
        # `B879`. The run is found by the sealed id rather than by "the" job,
        # because a comparison has two runs in the list and either half can be
        # the one waiting. Both checks that were here are still here and still
        # in this order: the run must be awaiting an approval, and the id must
        # be that run's. What is gone is the assumption that there is only ever
        # one run to look in.
        job = _skill_test_run_for_approval(key, approval_id)
        if job is None:
            latest = _latest_skill_test_run(key)
            if latest is None or latest.get("status") != "awaiting_approval":
                raise HTTPException(409, "This skill test is not awaiting an approval.")
            raise HTTPException(409, "This approval does not match the pending skill test action.")
        if job.get("status") != "awaiting_approval":
            raise HTTPException(409, "This skill test is not awaiting an approval.")
        expected = job.get("approval") or {}
        if approval_id != str(expected.get("approval_id") or ""):
            raise HTTPException(409, "This approval does not match the pending skill test action.")
        if decision not in {"approve", "deny"}:
            raise HTTPException(400, "Invalid tool approval decision.")

        pending = tool_approval_store.peek(approval_id)
        normalized_owner = str(user or "").strip().casefold()
        if (
            pending is None
            or pending.owner != normalized_owner
            or pending.session_id != ""
        ):
            # A card that lapsed is a decision — `P12-10` records it as
            # `denied_timeout` and the action did not run — so the run it
            # belongs to is finished, not still waiting. Before this, the run
            # stayed `awaiting_approval` for the life of the process and a
            # comparison whose first half lapsed left its second half queued
            # forever with nothing on screen saying why.
            if pending is None and job.get("status") == "awaiting_approval":
                job.pop("approval", None)
                job.pop("_transcript", None)
                job.pop("_run", None)
                job["log"].append({
                    "type": "approval_denied",
                    "text": ("The approval window closed before this was "
                             "answered; the action was not executed."),
                })
                job["verdict"] = {
                    "verdict": "inconclusive",
                    "confidence": 1.0,
                    "summary": ("The test stopped because its exact action was "
                                "not approved in time."),
                    "issues": [],
                }
                job["status"] = "done"
                _advance_skill_test_chain(key, job, skills_manager)
            raise HTTPException(409, "This tool approval is invalid or expired.")
        exact_approval = tool_approval_store.consume(
            approval_id,
            decision=decision,
            owner=user,
            session_id=None,
            # The button here says "Allow once" and there is no chat to carry a
            # scope into, so the gate must re-arm behind the sealed action.
            allow_continuation=False,
        )

        if decision == "approve" and exact_approval is None:
            raise HTTPException(409, "This tool approval could not be consumed.")
        job.pop("approval", None)
        if decision == "deny":
            job.pop("_transcript", None)
            job.pop("_run", None)
            job["log"].append({
                "type": "approval_denied",
                "text": "Exact action denied; the skill test stopped without executing it.",
            })
            job["verdict"] = {
                "verdict": "inconclusive",
                "confidence": 1.0,
                "summary": "The test stopped because its exact action was denied.",
                "issues": [],
            }
            job["status"] = "done"
            # A denied half still ends its half. The other half of a comparison
            # is queued behind this one, and leaving it queued forever would
            # make "deny" mean "abandon the comparison" without saying so.
            _advance_skill_test_chain(key, job, skills_manager)
            return {"ok": True, "status": "done", "decision": "deny",
                    "run_id": job.get("run_id")}

        run = job.get("_run") or {}
        transcript = job.pop("_transcript", [])
        # stream_agent_loop owns its per-round message list internally. Rebuild
        # continuation context from the original untrusted skill plus the
        # accumulated transcript so repeated approvals do not lose earlier
        # approved results, while keeping every transcript byte tainted.
        messages = _skill_test_messages(
            run.get("md", ""),
            job.get("task", ""),
        )
        if transcript:
            messages.append(untrusted_context_message(
                "skill test transcript",
                "".join(str(item) for item in transcript),
            ))
        messages.extend([
            {
                "role": "assistant",
                "content": str(expected.get("question") or "Allow this exact action once?"),
            },
            {
                "role": "user",
                "content": (
                    f"Approved the exact {exact_approval.pending.tool_name} "
                    "action shown above once."
                ),
            },
        ])
        job["status"] = "running"
        job["log"].append({
            "type": "approval_granted",
            "text": (
                f"Approved exact {exact_approval.pending.tool_name} action once; "
                "resuming test."
            ),
        })
        spawn_tracked(_run_skill_test_job(
            key,
            name,
            run.get("md", ""),
            job.get("task", ""),
            run.get("url"),
            run.get("model"),
            run.get("headers"),
            run.get("owner"),
            skills_manager,
            messages=messages,
            transcript=transcript,
            exact_approval=exact_approval,
            run_id=job.get("run_id"),
        ))
        return {"ok": True, "status": "running", "decision": "approve",
                "run_id": job.get("run_id")}

    @router.get("/{skill_id}/test-status")
    async def test_skill_status(request: Request, skill_id: str, run: str = ""):
        """Current background-test state for a skill (status / log / verdict).

        `B879` made the skill's runs a list; the six keys this has always
        answered with still describe **one** run, and with no `run` parameter
        that run is the newest — which is what every existing caller meant.
        `runs` is the list beside them, and `diff` is filled in when the two
        most recent runs are the two halves of one comparison (`P8-09`).
        """
        user = _owner(request)
        skills = skills_manager.load(owner=user)
        match = next((s for s in skills if s.get("name") == skill_id or s.get("id") == skill_id), None)
        name = (match or {}).get("name", skill_id)
        key = (user or "", name)
        runs = _skill_test_runs(key)
        if not runs:
            return {"status": "none"}
        job = _skill_test_run(key, run) if run else runs[-1]
        if job is None:
            raise HTTPException(404, "No such test run for this skill.")
        payload = {
            "status": job["status"],
            "task": job.get("task"),
            "model": job.get("model"),
            "log": job.get("log", []),
            "verdict": job.get("verdict"),
            "approval": job.get("approval"),
            "run_id": job.get("run_id"),
            "label": job.get("label") or "",
            "source_label": job.get("source_label") or "",
            "runs": [_skill_test_run_summary(r) for r in runs],
        }
        pair = job.get("pair") or ""
        if pair:
            halves = [r for r in runs if r.get("pair") == pair]
            before = next((r for r in halves if r.get("label") == "before"), None)
            after = next((r for r in halves if r.get("label") == "after"), None)
            if before is not None and after is not None:
                payload["diff"] = _skill_run_diff(before, after)
                payload["diff"]["before_log"] = before.get("log", [])
                payload["diff"]["after_log"] = after.get("log", [])
                payload["diff"]["before_approval"] = before.get("approval")
                payload["diff"]["after_approval"] = after.get("approval")
        return payload

    @router.post("/audit-all")
    async def audit_all_skills(request: Request):
        """Kick off a background audit of skills: each is tested + judged; if it
        needs work the model self-edits and retries; if a teacher model is
        configured it escalates; a skill that still fails is demoted to draft
        (never deleted). Poll GET /audit-status. Body:
        {scope: 'drafts'|'unchecked'|'all', names?: [...], skip_audited?: bool}. Default 'all'
        means every visible skill, including already-published skills, so audit
        can publish or demote according to the confidence threshold."""
        import asyncio as _asyncio
        import time as _time

        user = _owner(request)
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        scope = (body.get("scope") or "all").lower()
        requested_names = body.get("names")
        skip_audited = bool(body.get("skip_audited"))

        key = (user or "",)
        existing = _skill_audit_jobs.get(key)
        if existing and existing.get("status") == "running":
            return {
                "ok": True, "status": "running", "total": existing.get("total", 0),
                "done": existing.get("done", 0), "model": existing.get("model"),
            }

        # Worker model (Default, normalized) + optional teacher — shared resolver.
        try:
            # `B1598`: endpoint rows and a model list — in a worker thread.
            url, model, headers, teacher = await _asyncio.to_thread(_resolve_audit_models, user)
        except ValueError as e:
            raise HTTPException(400, str(e))

        skills = skills_manager.load(owner=user)
        by_name = {s.get("name"): s for s in skills if s.get("name")}
        if isinstance(requested_names, list):
            names = []
            seen = set()
            for raw in requested_names:
                nm = str(raw or "").strip()
                if not nm or nm in seen or nm not in by_name:
                    continue
                if scope not in ("all", "selected") and (by_name[nm].get("status") or "draft") == "published":
                    continue
                if skip_audited and by_name[nm].get("audit_verdict"):
                    continue
                names.append(nm)
                seen.add(nm)
            scope = "selected" if requested_names else scope
        elif scope == "all":
            names = [
                s.get("name") for s in skills
                if s.get("name") and (not skip_audited or not s.get("audit_verdict"))
            ]
        else:
            scope = "unchecked" if scope == "drafts" else scope
            names = [
                s.get("name") for s in skills
                if s.get("name")
                and (s.get("status") or "draft") != "published"
                and not s.get("audit_verdict")
            ]
        if not names:
            return {"ok": True, "status": "done", "total": 0, "results": [], "log": ["No skills to audit."]}

        _skill_audit_jobs[key] = {
            "status": "running", "scope": scope, "model": model,
            "teacher": teacher[1] if teacher else None,
            "total": len(names), "done": 0, "current": None,
            "results": [], "log": [f"Auditing {len(names)} skill(s) with {model}" + (f"; teacher {teacher[1]}" if teacher else "")],
            "started": _time.time(), "cancel": False,
        }
        task = _asyncio.create_task(_run_audit_all_job(key, skills_manager, names, url, model, headers, teacher, user))
        _skill_audit_jobs[key]["task"] = task
        return {"ok": True, "status": "running", "total": len(names), "model": model}

    @router.get("/audit-all/status")
    async def audit_status(request: Request):
        user = _owner(request)
        job = _skill_audit_jobs.get((user or "",))
        if not job:
            return {"status": "none"}
        return {
            "status": job["status"], "scope": job.get("scope"),
            "total": job.get("total", 0), "done": job.get("done", 0),
            "current": job.get("current"), "model": job.get("model"), "teacher": job.get("teacher"),
            "results": job.get("results", []), "log": job.get("log", []),
            "started": job.get("started"), "finished": job.get("finished"),
        }

    @router.post("/audit-all/cancel")
    async def audit_cancel(request: Request):
        user = _owner(request)
        job = _skill_audit_jobs.get((user or "",))
        if job:
            job["cancel"] = True
            job["status"] = "cancelled"
            job["current"] = None
            task = job.get("task")
            if task and not task.done():
                task.cancel()
        return {"ok": True, "status": "cancelled" if job else "none"}

    @router.post("/{skill_id}/markdown")
    async def save_skill_markdown(request: Request, skill_id: str):
        """Replace SKILL.md with new raw content. Parses + validates first."""
        from services.memory.skill_format import Skill
        user = _owner(request)
        body = await request.json()
        new_content = body.get("markdown")
        if not isinstance(new_content, str) or not new_content.strip():
            raise HTTPException(400, "markdown is required")
        skills = skills_manager.load(owner=user)
        match = next((s for s in skills if s.get("name") == skill_id or s.get("id") == skill_id), None)
        if not match:
            raise HTTPException(404, "Skill not found")
        _verify_owner(match, user)
        try:
            sk = Skill.from_markdown(new_content)
        except Exception as e:
            raise HTTPException(400, f"Could not parse SKILL.md: {e}")
        # Never rename on save: a changed `name` in the markdown would move
        # the skill dir (update_skill) and orphan the original id, so a later
        # delete 404s (#1333). Pin to the stored name, like _apply_skill_md.
        sk.name = match.get("name")
        if not sk.owner:
            sk.owner = match.get("owner") or user
        if not request_is_a_person(request):
            # `B2098`: a body the agent sends cannot publish the skill it is
            # written over, nor move its confidence or source.
            if sk.status == "published" and match.get("status") != "published":
                raise HTTPException(403, AGENT_CANNOT_PUBLISH)
            _kept = pin_lifecycle({}, match)
            sk.status = _kept.get("status", sk.status)
            sk.confidence = _kept.get("confidence", sk.confidence)
            sk.source = _kept.get("source", sk.source)
        ok = skills_manager.update_skill(match.get("name"), {
            "name": sk.name,
            "description": sk.description,
            "version": sk.version,
            "category": sk.category,
            "tags": sk.tags,
            "platforms": sk.platforms,
            "requires_toolsets": sk.requires_toolsets,
            "fallback_for_toolsets": sk.fallback_for_toolsets,
            "fits": sk.fits,
            "status": sk.status,
            "confidence": sk.confidence,
            "source": sk.source,
            "teacher_model": sk.teacher_model,
            "owner": sk.owner,
            "when_to_use": sk.when_to_use,
            "procedure": sk.procedure,
            "pitfalls": sk.pitfalls,
            "verification": sk.verification,
            "body_extra": sk.body_extra,
        }, owner=user, why="you edited it")   # `P13-08`
        if not ok:
            raise HTTPException(500, "Update failed")
        # Manual markdown edits can create or substantially rewrite a draft
        # skill without going through /add. Treat unaudited saves as new audit
        # candidates so the event-driven Skills Audit pipeline still runs.
        if not match.get("audit_verdict"):
            _fire_skill_added(user, sk.name)
        return {"ok": True, "name": sk.name}

    @router.put("/{skill_id}")
    async def update_skill(request: Request, skill_id: str, body: SkillUpdateRequest):
        user = _owner(request)
        skills = skills_manager.load(owner=user)
        match = next((s for s in skills if s.get("name") == skill_id or s.get("id") == skill_id), None)
        if not match:
            raise HTTPException(404, "Skill not found")
        _verify_owner(match, user)

        updates = body.model_dump(exclude_none=True)
        if not updates:
            return {"ok": True}
        if not request_is_a_person(request):
            # `B2098`. *Publish* on a card is this route, and it is the person's
            # alone: the agent's loopback is refused a publish outright, and
            # keeps the stored confidence and source on anything else it changes.
            if updates.get("status") == "published" and match.get("status") != "published":
                raise HTTPException(403, AGENT_CANNOT_PUBLISH)
            updates = pin_lifecycle(updates, match)
            if not updates:
                return {"ok": True}
        if "name" in updates:
            # `B1978`. update_skill refuses a name this owner already uses, and
            # its False would read below as "Skill not found". Say what it is.
            from services.memory.skill_format import slugify
            new_name = slugify(updates["name"] or match.get("name"))
            if new_name != match.get("name") and skills_manager._find_skill_path(new_name, user) is not None:
                raise HTTPException(409, f"A skill named '{new_name}' already exists")
        ok = skills_manager.update_skill(match.get("name"), updates, owner=user,
                                         why="you changed it")   # `P13-08`
        if not ok:
            raise HTTPException(404, "Skill not found")
        if not match.get("audit_verdict"):
            _fire_skill_added(user, match.get("name"))
        return {"ok": True}

    @router.delete("/{skill_id}")
    async def delete_skill(request: Request, skill_id: str):
        user = _owner(request)
        skills = skills_manager.load(owner=user)
        match = next((s for s in skills if s.get("name") == skill_id or s.get("id") == skill_id), None)
        if not match:
            raise HTTPException(404, "Skill not found")
        _verify_owner(match, user)
        ok = skills_manager.delete_skill(match.get("name"), owner=user,
                                         why="you deleted it")   # `P13-08`
        if not ok:
            raise HTTPException(404, "Skill not found")
        return {"ok": True}

    @router.post("/search")
    async def search_skills(request: Request):
        body = await request.json()
        query = body.get("query", "")
        if not query.strip():
            raise HTTPException(400, "query is required")
        user = _owner(request)
        skills = skills_manager.load(owner=user)
        results = skills_manager.get_relevant_skills(query, skills, max_items=10)
        return {"skills": results, "query": query, "count": len(results)}

    return router
