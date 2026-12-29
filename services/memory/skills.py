# SPDX-License-Identifier: AGPL-3.0-or-later
# services/memory/skills.py
"""Skills storage layer.

Skills live on disk as `data/skills/<category>/<name>/SKILL.md` files with
YAML frontmatter and a structured markdown body (When to Use / Procedure /
Pitfalls / Verification). See `skill_format.py` for the format.

Usage counters (`uses`, `last_used`) live in a sidecar
`data/skills/_usage.json` keyed by owner plus skill name so the SKILL.md
content doesn't churn on every retrieval.

Ownership: skills declare `owner: <username>` in frontmatter. Single-user
deployments can leave that blank.

This module also retains a JSON fallback for any legacy `data/skills.json`
entries — they're surfaced as read-only `Skill` objects so old data still
loads while a user migrates them to disk.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Dict, Iterable, List, Optional, Tuple

from core.shared_store import holding, holds
from .skill_format import Skill, normalize_status, slugify
from .skill_lint import skill_similarity

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Versioning — `P8-10`
# ---------------------------------------------------------------------------
#
# A skill is a *directory*, so the copy of what a write replaced goes in a
# `versions/` sibling: it travels with the skill through a rename or a
# recategorisation (both are one `os.rename` of the directory), it is deleted
# with the skill, and it costs no schema anywhere.
#
# Snapshots are named `NNNN-<version>.md`, never `SKILL.md`, so `_iter_skill_files`
# — which yields any directory containing a `SKILL.md` — cannot mistake one for a
# skill of its own.

VERSIONS_DIRNAME = "versions"

# What the nightly audit costs if nothing caps it: `_audit_one_skill` can rewrite
# a skill up to three times a night. Twenty keeps roughly a week of real edits per
# skill and bounds the directory.
MAX_KEPT_VERSIONS = 20

_VERSION_FILE_RE = re.compile(r"^(\d{4})-([A-Za-z0-9._-]{0,40})\.md$")
_VERSION_ID_RE = re.compile(r"^\d{4}-[A-Za-z0-9._-]{0,40}$")
_VERSION_LABEL_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]")

# The fields whose change is an *edit*. Deliberately excluding `status`,
# `confidence`, `owner`, `teacher_model` and `created`: the audit writes those
# several times per skill per night (`_set_conf`, `_audit_finalize_status`), and
# a history recording them is a history with the real edit buried in it.
_SUBSTANTIVE_FIELDS = (
    "name", "description", "category", "tags", "platforms",
    "requires_toolsets", "fallback_for_toolsets", "fits",
    "when_to_use", "procedure", "pitfalls", "verification", "body_extra",
)


# ---------------------------------------------------------------------------
# Growth — `P13-08`
# ---------------------------------------------------------------------------
#
# A skill's life, one dated row per change, in the events table everything
# else that happens is written to (`src/events.record_event`, `P14-02`): the
# rows are kept as long as the rest (`events_retention_days`) and read back by
# `GET /api/skills/growth`. Written here because every write of a skill lands
# in `_write_skill` and every use in `record_use` — one place each, so no
# writer can change a skill without the row (`Law 14`).
#
# `outcome` is the change, from this list and nothing else (`Law 10`):
#   formed       — a skill that did not exist was written
#   strengthened — its confidence rose      weakened — it fell
#   published    — it is offered to the model now    drafted — it is not
#   edited       — what it says changed (`_SUBSTANTIVE_FIELDS`)
#   tested       — an audit or test judged it (`set_audit`)
#   used         — it was shown to the model (`record_use`)
#   removed      — it was deleted
SKILL_EVENT_KIND = "skill"
SKILL_CHANGES = ("formed", "strengthened", "weakened", "published", "drafted",
                 "edited", "tested", "used", "removed")


def _skill_event(name: str, change: str, *, owner: Optional[str],
                 session_id: Optional[str] = None, **detail) -> None:
    """One dated row of a skill's life. Never raises: a skill saved and its
    row lost is a gap in a history; a skill not saved is a lost skill."""
    try:
        from src.events import record_event
        record_event(SKILL_EVENT_KIND, name=name, owner=owner or None,
                     session_id=session_id, outcome=change,
                     detail={k: v for k, v in detail.items() if v not in (None, "")} or None)
    except Exception as exc:  # noqa: BLE001 — the history is not the skill
        logger.debug("skill growth row not written: %s", exc)


#: `P13-08`. Where a new skill came from, as the growth view says it.
_SOURCE_SAID = {
    "learned": "learned from a chat",
    "user": "you wrote it",
    "teacher-escalation": "the teacher model wrote it",
}

#: `P13-08`. A test's verdict, as the growth view says it.
_VERDICT_SAID = {
    "pass": "passed", "fail": "failed", "needs_work": "needs work",
    "inconclusive": "couldn't tell", "unknown": "couldn't tell", "skipped": "skipped",
}


def _pct(value) -> str:
    try:
        return f"{round(float(value) * 100)}%"
    except (TypeError, ValueError):
        return "?"


def _growth_said(change: str, d: Dict) -> str:
    """What one row says happened — a phrase a person reads, from the row."""
    if change == "formed":
        return f"Formed at {_pct(d.get('confidence'))}"
    if change in ("strengthened", "weakened"):
        word = "Stronger" if change == "strengthened" else "Weaker"
        return f"{word}: {_pct(d.get('previous'))} → {_pct(d.get('confidence'))}"
    if change == "published":
        return "Published — the model is offered it"
    if change == "drafted":
        return "Back to draft — the model is not offered it"
    if change == "edited":
        return (f"Renamed from {d['renamed_from']}" if d.get("renamed_from")
                else f"Changed (version {d.get('version') or '?'})")
    if change == "tested":
        if d.get("needs_approval"):
            return "Tested: stopped for your yes"
        return f"Tested: {_VERDICT_SAID.get(str(d.get('verdict') or ''), 'no verdict')}"
    if change == "removed":
        return "Removed"
    return change


def _growth_why(change: str, d: Dict) -> str:
    """Why, when the writer said — or, for a new skill, where it came from."""
    why = str(d.get("why") or "").strip()
    if change == "formed":
        source = _SOURCE_SAID.get(str(d.get("source") or ""), "imported")
        return f"{source}; {why}" if why else source
    if change == "tested" and d.get("by_teacher"):
        return why or "after the teacher model rewrote it"
    return why


def _growth_sentence(summary: Dict, days: int, error: Optional[str]) -> str:
    """The week in one line, or why there is no line."""
    if error:
        return error
    span = "this week" if days == 7 else f"in the last {days} day{'' if days == 1 else 's'}"
    parts = []
    for change, one, many in (("formed", "formed", "formed"),
                              ("strengthened", "got stronger", "got stronger"),
                              ("weakened", "got weaker", "got weaker"),
                              ("published", "was published", "were published"),
                              ("drafted", "went back to draft", "went back to draft"),
                              ("removed", "was removed", "were removed")):
        n = summary.get(change) or 0
        if n:
            parts.append(f"{n} {one if n == 1 else many}")
    used, uses = summary.get("used") or 0, summary.get("uses") or 0
    if used:
        parts.append(f"{used} {'was' if used == 1 else 'were'} used {uses} time{'' if uses == 1 else 's'}")
    if not parts:
        return f"Nothing happened to your skills {span}."
    return f"Your skills {span}: " + ", ".join(parts) + "."


def _content_fingerprint(sk: Skill) -> tuple:
    """What has to differ before a write counts as an edit worth keeping."""
    out = []
    for field in _SUBSTANTIVE_FIELDS:
        v = getattr(sk, field, None)
        out.append(tuple(str(x) for x in v) if isinstance(v, list) else str(v or ""))
    return tuple(out)


def _bump_patch(version: str) -> str:
    """`1.0.0` → `1.0.1`. Anything unparseable gains a `.1` rather than raising —
    `version:` is hand-editable frontmatter and a person's `v2-final` must not
    make a save fail."""
    s = str(version or "").strip()
    if not s:
        return "1.0.1"
    parts = s.split(".")
    if parts[-1].isdigit():
        parts[-1] = str(int(parts[-1]) + 1)
        return ".".join(parts)
    return s + ".1"


def _version_label(version: str) -> str:
    """The `<version>` half of a snapshot filename, with anything that could
    address a directory removed. The `NNNN-` prefix already makes `.`/`..`
    impossible; this stops a `/` in hand-written frontmatter creating one."""
    label = _VERSION_LABEL_UNSAFE_RE.sub("_", str(version or "").strip())[:40]
    return label or "0"


# ---------------------------------------------------------------------------
# Parse cache — `P8-19`
# ---------------------------------------------------------------------------
#
# Module-level, not instance-level, and that is the whole point: `SkillsManager`
# is constructed fresh at every call site (`SkillsManager(DATA_DIR)` appears in
# the agent loop three times per request, in every route handler and in the tool
# handler), so an instance cache would be a cache that is always cold.
#
# Keyed on `(st_mtime_ns, st_size, st_ino)` rather than mtime alone: every write
# in this module goes through `atomic_write_text`, which `os.replace`s a new
# file into position, so the inode moves even when a filesystem's mtime
# granularity would not.

_PARSE_CACHE: Dict[str, Tuple[tuple, Dict]] = {}

# Bounded so a long-lived process that churns through skill directories cannot
# grow it without limit. The bundled library alone is 286 files.
_PARSE_CACHE_MAX = 4096


def invalidate_skill_cache() -> None:
    """Drop every cached parse. For tests and for anything that edits SKILL.md
    files behind this module's back."""
    _PARSE_CACHE.clear()


def _copy_skill_dict(d: Dict) -> Dict:
    """A caller-safe copy of a cached skill dict.

    `load_all` writes the usage counters straight onto what it is handed, and
    `Skill.to_dict()` has no nested dicts — only lists — so duplicating the lists
    is the whole of the isolation needed, at a fraction of `deepcopy`'s cost.
    """
    return {k: (list(v) if isinstance(v, list) else v) for k, v in d.items()}


# `B1419`. Pantheon's own skills — written for this product's tools, published,
# and shipped switched on. A layer of their own, read before ECC's, because
# they are the install's procedures for its own machine rather than a vendored
# third-party catalogue: a first-party skill of the same name as an ECC one is
# the one the model is shown.
FIRST_PARTY_LIBRARY = "pantheon"
VENDORED_LIBRARY = "ecc"

# `B1715`. Pantheon's core skills — research, debugging, writing, memory and
# the rest — are about what nearly every turn could be about, so listing them
# with `manage_skills`' schema would put that whole editing tool into every
# prompt, a note included (`B1426`'s complaint, eleven times over). They reach
# a turn as its matched procedure when its words match (`get_relevant_skills`).
#
# `B1737`, the owner's ask (2026-11-01): *"We need to ensure the skills can be
# selected by the LLM... If it's entering a QA process, it needs to be able to
# call on the "QA" Skills."* Matching by the request's words alone left the
# choice to keyword luck, so the core set is now **catalogued too** — one line
# each — and opened with `use_skill`, a read-only tool with two arguments,
# rather than `manage_skills`. They still never offer `manage_skills`; that
# stays the person's-own-skills tool (`agent_loop._skills_for_turn`).
CORE_CATEGORY = "core"


def arrives_when_matched(s: Dict) -> bool:
    """A shipped core skill: never a reason to offer `manage_skills`.

    `B1737`: catalogued like any other skill now (`index_for`), and still
    pasted whole when the turn's words match it."""
    return (s.get("library") == FIRST_PARTY_LIBRARY
            and s.get("category") == CORE_CATEGORY
            and bool(s.get("bundled")))


def _only_by_its_tags(s: Dict) -> bool:
    """`B2906`. The playbooks for running machines are full of everyday words (what,
    page, today, write), so one shared with a request about a poem or a calendar
    pasted a whole procedure into it. They come by the words they are filed under."""
    return (s.get("library") == FIRST_PARTY_LIBRARY
            and s.get("category") == "operations"
            and bool(s.get("bundled")))


def _first_party_library_root() -> str:
    """`<repo>/library/pantheon/skills` — resolved like the vendored root.

    `PANTHEON_FIRST_PARTY_SKILLS` names another folder, and set empty ships
    none (`B1715`: a test that measures a prompt's exact size, against a
    server it starts, has no other way to hold the shipped set out)."""
    override = os.environ.get("PANTHEON_FIRST_PARTY_SKILLS")
    if override is not None:
        return override
    here = os.path.dirname(os.path.abspath(__file__))
    repo = os.path.dirname(os.path.dirname(here))
    return os.path.join(repo, "library", FIRST_PARTY_LIBRARY, "skills")


def _default_library_root() -> str:
    """Where the bundled skill library ships: `<repo>/library/ecc/skills`.

    Resolved from this file's location rather than the working directory, so it
    is found identically whether Pantheon is started from the repo root, from a
    systemd unit, or inside the container. Missing is not an error — an install
    that has deleted the library simply has no bundled skills.
    """
    here = os.path.dirname(os.path.abspath(__file__))          # services/memory
    repo = os.path.dirname(os.path.dirname(here))              # repo root
    return os.environ.get("PANTHEON_SKILL_LIBRARY") or os.path.join(repo, "library", "ecc", "skills")


# ---------------------------------------------------------------------------
# Token / similarity helpers (kept for the relevance fallback)
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> set:
    return {w.strip('.,!?";:()[]') for w in (text or "").lower().split() if len(w) > 1}


#: `B1737`. Words a person and a skill use for the same kind of work. Kept
#: short on purpose: each line is a family the owner named or that the shipped
#: skills are filed under, not a thesaurus.
_FIND_SYNONYMS: Dict[str, tuple] = {
    "qa": ("qa", "test", "verify", "regression", "quality"),
    "quality": ("qa", "test", "verify"),
    "test": ("qa", "test", "verify"),
    "frontend": ("frontend", "ui", "web", "css", "html", "design", "component"),
    "front": ("frontend", "ui", "web"),
    "ui": ("frontend", "ui", "ux", "design", "interface"),
    "ux": ("ui", "ux", "design", "usability"),
    "design": ("design", "ui", "ux", "layout", "visual"),
    "web": ("web", "frontend", "page", "site"),
    "website": ("web", "frontend", "page", "site"),
    "a11y": ("accessibility", "a11y", "wcag"),
    "accessibility": ("accessibility", "a11y", "wcag"),
    "debug": ("debug", "failure", "error", "fix"),
    "bug": ("debug", "failure", "fix", "test"),
}

#: `B1737`. The least a skill must score to be named: one of the query's own
#: words in its description, or two synonyms in its name, category or tags.
_FIND_FLOOR = 0.5

_FIND_STOP = frozenset({
    "a", "an", "and", "the", "for", "to", "of", "in", "on", "with", "my",
    "this", "that", "it", "is", "do", "how", "i", "me", "we", "our", "skill",
    "skills", "some", "any", "about", "doing", "work", "task",
})


def _find_stem(w: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "s"):
        if len(w) > len(suffix) + 2 and w.endswith(suffix):
            return w[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return w


def _find_tokens(text: str, *, expand: bool = False) -> set:
    """`B1737`. Lower-case, stemmed words, minus filler; with `expand`, the
    synonyms of each word too (`_FIND_SYNONYMS`)."""
    import re as _re
    words = [w for w in _re.split(r"[^a-z0-9]+", (text or "").lower()) if w]
    out: set = set()
    for w in words:
        if w in _FIND_STOP or len(w) < 2:
            continue
        stem = _find_stem(w)
        out.add(stem)
        if expand:
            for syn in _FIND_SYNONYMS.get(w, ()) + _FIND_SYNONYMS.get(stem, ()):
                out.add(_find_stem(syn))
    return out


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# `P8-20` / `B792`. Everything from here to `_relevance` exists because the
# union in `_jaccard`'s denominator made a skill harder to retrieve the more
# it said, and the shipped library says a lot.
#
# Measured 2026-09-19 against the 286 bundled skills, by calling the code and
# not by reading it: the indexed token set is median **40** tokens, p90 68,
# max 150. A query whose every token appears in a median skill therefore
# scores `n / 40`, so it needs **10** tokens to reach the agent loop's
# threshold of 0.25 (`src/agent_loop.py`'s `_build_system_prompt`, and again in `stream_agent_loop`) and 17
# against a p90 skill. Across 30 hand-labelled natural queries — "deploy to
# kubernetes", "write pytest tests for my python module" — the best raw score
# any of the 286 skills reached was **0.200**, **29 of 30 returned nothing at
# all**, and the one that returned something returned the wrong skill
# (`motion-foundations`, for a query about WCAG accessibility, off the
# description-substring boost rather than off any token match). The one escape
# hatch, the whole-token tag boost, is closed too: **3 of 286** bundled skills
# carry any tags.
#
# (`B792` states the same measurement with the intersection counted twice in
# the union — `n / (n + |S|)` rather than `n / |S|` — which is why it says 14
# tokens and 0.128 where the arithmetic gives 10 and 0.15. The correction
# makes the number less bad and changes no conclusion: 0.15 is still under
# 0.25, and the observed ceiling of 0.107 is well under both.)

# Words that tell you nothing about what a request is *aiming at*. Used ONLY
# to size the coverage denominator below — never to drop a token from a
# match, because "do" and "make" really are in some skills and a match on one
# is still a match. A deliberately short list: every word here is a word no
# skill in the library is *about*.
_QUERY_STOPWORDS = frozenset("""
an the and or but if then else of to in on at by for with from as
is are was were be been being am
this that these those it its
we our you your he she his her they them their
do does did done doing how what when where which who whom why whose
can could should would will shall may might must
not no nor so than too very just about into over under again further
here there all any both each few more most other some such only own same
now get got make made need want please help thanks
hi hello hey ok okay let lets
me my mine im ive ill id us
""".split())


def _subtokens(tokens: set) -> set:
    """`tokens`, plus the parts of every hyphen- or underscore-joined one.

    `_tokenize` splits on whitespace, so the skill named `golang-testing`
    contributes the single token `golang-testing` and the perfectly aimed
    query "golang testing" matched its name on **neither** word. 275 of the
    286 bundled skill names are hyphenated, so this was not an edge case.

    The whole token is kept as well as its parts. That is load-bearing rather
    than tidy: the tag boost in `get_relevant_skills` tests
    `tag_tokens <= query_tokens`, and a tag that stopped containing itself
    would stop boosting.
    """
    out = set(tokens)
    for t in tokens:
        if "-" in t or "_" in t:
            out.update(p for p in re.split(r"[-_]+", t) if len(p) > 1)
    return out


def _aim(query_tokens: set) -> set:
    """What the query is asking about: its content words, hyphens split.

    Empty when the query is nothing but stopwords — "what do I do now" aims
    at no skill, and returning its stopwords here would score every skill
    that happens to contain the word "do". An empty aim makes `_coverage`
    return 0, which leaves `_relevance` reporting exactly today's Jaccard.
    """
    return {t for t in _subtokens(query_tokens) if t not in _QUERY_STOPWORDS}


def _coverage(aim: set, skill_tokens: set) -> float:
    """How much of what the query asked about this skill actually covers.

    This is the denominator fix: `|aim & skill| / |aim|`. A skill is no longer
    punished for being thorough, because its own length has left the
    denominator entirely — the question asked is "does this skill cover what
    was asked", and the length of the answer is not part of that question.
    """
    if not aim:
        return 0.0
    return len(aim & _subtokens(skill_tokens)) / len(aim)


def _relevance(query_tokens: set, aim: set, skill_tokens: set) -> float:
    """The retrieval score. **It can only ever be >= today's Jaccard.**

    That `max` is not defensive padding, it is `Law 1` written as an
    invariant: no query/skill pair that matched before this change scores
    lower after it, so nothing that was retrievable stopped being
    retrievable. There is a real case behind it — a query made mostly of
    stopwords can out-score its own coverage on the union measure — and
    `tests/test_skill_retrieval_normalises_by_the_query.py` pins the
    invariant across the whole bundled library rather than trusting the
    argument.

    Jaccard is kept as a *tie-break* on top of coverage rather than
    discarded. Coverage alone puts every skill that covers the query at 1.0,
    including a 150-token skill that covers it incidentally; multiplying by
    `1 + jaccard` breaks those ties toward the skill that is *about* the
    query rather than the one that merely contains it. Measured through this
    manager on the same 30 labelled queries: union Jaccard gives recall@5
    0/30 and precision@1 0/30, coverage alone 26/30 and 15/30, and coverage
    with this tie-break 26/30 and **20/30** — the tie-break buys no recall and
    five places at rank 1, which is where it matters, because injection is
    capped at 3-5 skills.
    """
    j = _jaccard(query_tokens, skill_tokens)
    c = _coverage(aim, skill_tokens)
    return max(j, c * (1.0 + j))


def _to_float(x, default: float = 0.0) -> float:
    """Coerce a possibly hand-edited frontmatter value to float without
    raising — a blank or non-numeric `confidence:` in a SKILL.md must not
    blow up retrieval or eviction."""
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# What keeps a skill out of the model's catalogue — `B1361`, `B586`
# ---------------------------------------------------------------------------

def skill_gate(s: Dict, *, active_toolsets: Optional[List[str]] = None,
               platform: Optional[str] = None) -> Optional[Dict]:
    """Why `s` is kept out of what a turn may show the model, or None.

    The four gates `injectable_skills` has applied since `B1361`, unchanged in
    order and in meaning, returning the reason instead of a bare `continue` so
    the preview can say it (`B586`) — one function, two readers (`Law 7`).

    `gate` is an enum (`Law 10`): `vendored` · `status` · `platform` ·
    `requires` · `fallback`. `tools` names what decided it; for `requires`,
    `unknown` is the part no tool a turn can have is called (`B1490`), which
    no switch anywhere can turn on.
    """
    # `B869`/`B868`, the owner's call (`D-2026-10-26-01` §8). The 286 vendored
    # ECC skills stay out of what the model is shown by default, by rule rather
    # than by the coincidence that they parse as drafts at 0.8 under a 0.85
    # floor: a later sync that marked them published would otherwise put them
    # all in every prompt. They stay searchable (`get_relevant_skills`, the
    # person's search) and viewable (`read_skill_md`, `manage_skills view`).
    if s.get("library") == VENDORED_LIBRARY:
        return {"gate": "vendored"}
    status = s.get("status")
    # Published + None (pre-status legacy) always included.
    # Drafts only if the teacher wrote them.
    if status not in ("published", None):
        if not (status == "draft" and s.get("source") == "teacher-escalation"):
            return {"gate": "status", "status": status}
    # Platform gating
    if platform and s.get("platforms") and platform not in s["platforms"]:
        return {"gate": "platform", "tools": list(s["platforms"])}
    # requires_toolsets: hide unless every required toolset is active.
    # active_toolsets=None means the caller doesn't know the active set (API
    # listings, chat preface) — don't gate in that case; only an explicit list
    # filters.
    req = s.get("requires_toolsets") or []
    if req and active_toolsets is not None:
        missing = [t for t in req if t not in active_toolsets]
        if missing:
            from .skill_lint import unknown_toolsets
            return {"gate": "requires", "tools": missing,
                    "unknown": unknown_toolsets(missing)}
    # fallback_for_toolsets: hide when any of those toolsets is active
    fb = s.get("fallback_for_toolsets") or []
    if fb and active_toolsets:
        on = [t for t in fb if t in active_toolsets]
        if on:
            return {"gate": "fallback", "tools": on}
    # `B2904`. A sheet for one kind of gear is not in every prompt: it comes with
    # the thing on the person's map that it fits (`src/infra_gear.py`), and
    # `use_skill` opens it by name.
    if s.get("fits"):
        return {"gate": "fits", "tools": list(s["fits"])}
    return None


def _ticked(names) -> str:
    return ", ".join(f"`{n}`" for n in (names or []))


def describe_skill_gate(verdict: Optional[Dict]) -> str:
    """The sentence a person reads for a `skill_gate` verdict (or `off`). `B586`.

    Each one says what kept the skill out and what changes it, in the words the
    Add form uses for the field that did it (*Required tools*, *Only when these
    are unavailable*) — a reason with no next step is a complaint (`Law 15`).
    """
    v = verdict or {}
    gate = v.get("gate")
    if gate == "off":
        return ("Switched off — a package or group it is in is off. Turn that back "
                "on in Skills to show it.")
    if gate == "status":
        status = v.get("status") or "draft"
        if status == "draft":
            return "A draft. The model is shown no draft you write — publish it to use it."
        return f"Its status is {status}; the model is shown published skills only."
    if gate == "platform":
        return f"Only for {_ticked(v.get('tools'))}."
    if gate == "requires":
        from .skill_lint import describe_unknown_tools
        unknown = list(v.get("unknown") or [])
        off = [t for t in (v.get("tools") or []) if t not in unknown]
        parts = []
        if unknown:
            parts.append(f"Required tools names {describe_unknown_tools(unknown)}, "
                         + ("which is not a tool Pantheon has" if len(unknown) == 1
                            else "which are not tools Pantheon has")
                         + ", so this is never shown. Fix the name under Required tools.")
        if off:
            parts.append(f"Needs {_ticked(off)}, which "
                         + ("is" if len(off) == 1 else "are")
                         + " not on for you — switched off, or not allowed for your "
                         "account. Shown again when "
                         + ("it is" if len(off) == 1 else "they are") + " on.")
        return " ".join(parts)
    if gate == "fallback":
        tools = v.get("tools") or []
        return (f"Hidden while {_ticked(tools)} "
                + ("is" if len(tools) == 1 else "are")
                + " on: it is set to be used only when "
                + ("that tool is" if len(tools) == 1 else "those tools are")
                + " unavailable.")
    if gate == "fits":
        return (f"A sheet for one kind of gear. The model is given it when it works on something of yours that is {_ticked(v.get('tools'))}, "
                "and not before.")
    if gate == "vendored":
        return "Part of the vendored library, which the model is not shown."
    return ""


# ---------------------------------------------------------------------------
# SkillsManager
# ---------------------------------------------------------------------------


#: Every skill's counts and audit results are one file, for everyone: each
#: write reads it, changes its own entry and saves before the next.
_counts = holds(lambda self, *args, **kwargs: self.usage_file)


class SkillsManager:
    """Read/write SKILL.md files under <data_dir>/skills/."""

    def __init__(self, data_dir: str, library_root: Optional[str] = None):
        self.data_dir = data_dir
        self.skills_root = os.path.join(data_dir, "skills")
        self.usage_file = os.path.join(self.skills_root, "_usage.json")
        self.legacy_file = os.path.join(data_dir, "skills.json")  # back-compat
        # The bundled library ships **in the repo**, not in the data dir, and is
        # never written to. Two reasons it is a separate root rather than seeded
        # copies under data/skills/:
        #   * a `data/` wipe is a supported thing to do here (data is disposable)
        #     and must not cost the user the library;
        #   * seeding copies would make every update a three-way merge against
        #     files the user may have edited. A read-only layer that a
        #     same-named user skill shadows has no merge at all.
        self.library_root = library_root if library_root is not None else _default_library_root()
        # `B1419`. Every read-only layer, first-party first so it shadows the
        # vendored one. A caller that names its own `library_root` gets that
        # root alone — that is how a test isolates itself from what ships.
        self.library_roots: List[Tuple[str, str]] = [
            (lib, root) for lib, root in (
                ([(FIRST_PARTY_LIBRARY, _first_party_library_root())]
                 if library_root is None else [])
                + [(VENDORED_LIBRARY, self.library_root)])
            if root
        ]
        os.makedirs(self.skills_root, exist_ok=True)

    # ----------------------------------------------------------------------
    # Path helpers
    # ----------------------------------------------------------------------

    def _skill_dir(self, category: str, name: str) -> str:
        cat = slugify(category or "general", fallback="general")
        nm = slugify(name, fallback="skill")
        return os.path.join(self.skills_root, cat, nm)

    def _skill_file(self, category: str, name: str) -> str:
        return os.path.join(self._skill_dir(category, name), "SKILL.md")

    # ----------------------------------------------------------------------
    # Usage sidecar
    # ----------------------------------------------------------------------

    def _load_usage(self) -> Dict[str, Dict]:
        if not os.path.exists(self.usage_file):
            return {}
        try:
            with open(self.usage_file, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_usage(self, usage: Dict[str, Dict]) -> None:
        try:
            from core.atomic_io import atomic_write_json
            atomic_write_json(self.usage_file, usage, indent=2)
        except Exception:
            tmp = self.usage_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(usage, f, indent=2)
            os.replace(tmp, self.usage_file)

    @staticmethod
    def _usage_key(name: str, owner: Optional[str] = None) -> str:
        # Skill names are not globally unique once multiple owners are present.
        # Keep the usage sidecar keyed the same way the skill file is scoped.
        return f"{owner}::{name}" if owner else name

    def _usage_entry(self, usage: Dict[str, Dict], name: str, owner: Optional[str] = None) -> Dict:
        key = self._usage_key(name, owner)
        entry = usage.get(key)
        if isinstance(entry, dict):
            return entry
        return {}

    def set_audit(self, name: str, verdict: str, by_teacher: bool = False,
                  worker_model: str = "", teacher_model: str = "",
                  owner: Optional[str] = None, needs_approval: bool = False) -> None:
        """Record the last test/audit result for a skill in the usage sidecar
        (so it surfaces in load() without touching SKILL.md). Drives the
        'verified' check + teacher mark on the card.

        `needs_approval` (`B886`): the audit stopped at an action that needs a
        person's yes and ran nothing. A field of its own beside the verdict,
        which stays `inconclusive` for every reader that already knows that
        word; every later audit result rewrites it, so it describes the last
        audit and no earlier one."""
        import time as _t
        with holding(self.usage_file):
            usage = self._load_usage()
            key = self._usage_key(name, owner)
            e = usage.setdefault(key, {"uses": 0, "last_used": None})
            e["audit_verdict"] = verdict
            e["audit_needs_approval"] = bool(needs_approval)
            e["audit_by_teacher"] = bool(by_teacher)
            if worker_model:
                e["audit_worker_model"] = worker_model
            if teacher_model:
                e["audit_teacher_model"] = teacher_model
            e["audited_at"] = _t.time()
            self._save_usage(usage)
        # `P13-08`: whether what it learned was right, dated. Written once the
        # counts are let go: a database that is busy holds nobody else's up.
        _skill_event(name, "tested", owner=owner, verdict=verdict,
                     by_teacher=bool(by_teacher) or None,
                     needs_approval=bool(needs_approval) or None)

    @_counts
    def set_necessity(self, name: str, necessary: bool,
                      redundant_with=None, reason: str = "",
                      owner: Optional[str] = None) -> None:
        """Record the advisory 'is this skill necessary?' judgment in the usage
        sidecar. Surfaced on the card as a flag; never acts on the skill."""
        usage = self._load_usage()
        key = self._usage_key(name, owner)
        e = usage.setdefault(key, {"uses": 0, "last_used": None})
        e["necessity"] = {
            "necessary": bool(necessary),
            "redundant_with": list(redundant_with or []),
            "reason": str(reason or ""),
        }
        self._save_usage(usage)

    # ----------------------------------------------------------------------
    # Disk scan
    # ----------------------------------------------------------------------

    def _iter_skill_files(self) -> Iterable[str]:
        """The user's own skills. **Writable — the library is deliberately not here.**

        Its callers share this, and one of them (`backfill_owner`) *rewrites*
        every file it is handed. Folding the read-only library into this
        iterator would therefore not merely surface it; it would rewrite it in
        place on the next owner backfill. The library gets its own iterator
        below, used only on read paths.
        """
        if not os.path.isdir(self.skills_root):
            return
        for root, dirs, files in os.walk(self.skills_root, followlinks=False):
            if "SKILL.md" in files:
                yield os.path.join(root, "SKILL.md")
                # `B591`. A directory holding a SKILL.md is a skill, and what is
                # under it is that skill's files — `references/SKILL.md` shipped
                # as an example is a reference, not a second skill with a card,
                # an index line and a slot in `add_skill`'s dedup namespace.
                dirs[:] = []

    def _iter_library_files(self) -> Iterable[str]:
        """The bundled library. Read-only, and never yielded to a write path."""
        for _lib, path in self._iter_library_layers():
            yield path

    def _iter_library_layers(self) -> Iterable[Tuple[str, str]]:
        """`(library, SKILL.md path)` over every read-only layer, in shadowing
        order — first-party, then vendored (`B1419`)."""
        for lib, root_dir in self.library_roots:
            if not os.path.isdir(root_dir):
                continue
            for root, dirs, files in os.walk(root_dir, followlinks=False):
                if "SKILL.md" in files:
                    yield lib, os.path.join(root, "SKILL.md")
                    dirs[:] = []   # `B591`, as in `_iter_skill_files`

    def library_manifest(self) -> Dict:
        """What the bundled library is, and where it came from. {} if absent."""
        if not self.library_root:
            return {}
        path = os.path.join(os.path.dirname(self.library_root.rstrip(os.sep)), "MANIFEST.json")
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _read_skill(self, path: str) -> Optional[Skill]:
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            return Skill.from_markdown(text, path=path)
        except Exception as e:
            logger.warning(f"Failed to parse {path}: {e}")
            return None

    def _read_skill_dict(self, path: str) -> Optional[Dict]:
        """`Skill.to_dict()` for one file, parsed at most once per revision.

        `P8-19`. Before this, every request that injected skills re-read and
        re-parsed the whole store — twice in `_build_base_prompt` /
        `_build_system_prompt` and again in the tool-RAG pass — and the bundled
        library is 286 files and 2.5 MB of markdown that never change. The walk
        still happens (it is how a new or deleted skill is noticed); what is
        skipped is re-parsing a file whose bytes are the ones already parsed.
        """
        d = self._parsed_skill(path)
        return _copy_skill_dict(d) if d else None

    def _parsed_skill(self, path: str) -> Optional[Dict]:
        """`_read_skill_dict`'s answer without the copy: the kept parse itself,
        to look at and never to change or hand on."""
        try:
            st = os.stat(path)
        except OSError:
            return None
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = _PARSE_CACHE.get(path)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        sk = self._read_skill(path)
        if sk is None:
            return None
        d = sk.to_dict()
        if len(_PARSE_CACHE) >= _PARSE_CACHE_MAX:
            _PARSE_CACHE.clear()
        _PARSE_CACHE[path] = (stamp, d)
        return d

    def _find_skill_path(self, name: str, owner: Optional[str] = None) -> Optional[str]:
        """The file backing one of the user's own skills, or None.

        Same iteration order and same owner rule as every scan it replaces —
        it reads the cached parse rather than re-parsing the store to find one
        name, which is what `read_skill_md` did on every slash-command
        invocation and every audit step.
        """
        for path in self._iter_skill_files():
            d = self._parsed_skill(path)
            if not d or d.get("name") != name:
                continue
            if (d.get("owner") or "") != (owner or ""):
                continue
            return path
        return None

    # ----------------------------------------------------------------------
    # Versions — `P8-10`
    # ----------------------------------------------------------------------

    def _versions_dir(self, skill_dir: str) -> str:
        return os.path.join(skill_dir, VERSIONS_DIRNAME)

    def _keep_version(self, path: str, old_text: str, old_version: str) -> Optional[str]:
        """Put the SKILL.md that is about to be replaced into `versions/`.

        Returns the snapshot id, or None when the copy could not be written —
        which is logged and never raised: failing a save because the *history*
        could not be written would lose the edit as well as the copy.
        """
        vdir = self._versions_dir(os.path.dirname(path))
        try:
            os.makedirs(vdir, exist_ok=True)
            seq = 0
            for fn in os.listdir(vdir):
                m = _VERSION_FILE_RE.match(fn)
                if m:
                    seq = max(seq, int(m.group(1)))
            vid = f"{seq + 1:04d}-{_version_label(old_version)}"
            from core.atomic_io import atomic_write_text
            atomic_write_text(os.path.join(vdir, vid + ".md"), old_text)
            self._prune_versions(vdir)
            return vid
        except Exception as e:
            logger.warning("Could not keep a previous version of %s: %s", path, e)
            return None

    def _prune_versions(self, vdir: str) -> None:
        try:
            kept = sorted(
                (fn for fn in os.listdir(vdir) if _VERSION_FILE_RE.match(fn)),
                reverse=True,
            )
        except OSError:
            return
        for fn in kept[MAX_KEPT_VERSIONS:]:
            try:
                os.remove(os.path.join(vdir, fn))
            except OSError:
                pass

    def _version_path(self, skill_path: str, version_id: str) -> Optional[str]:
        """Resolve a snapshot id to a file inside this skill's `versions/`.

        Two guards, because one of them is a shape check and the other is the
        filesystem's own answer: the id must match `NNNN-<label>`, and the
        resolved path must still be inside the directory after `realpath`.
        """
        if not isinstance(version_id, str) or not _VERSION_ID_RE.match(version_id):
            return None
        base = os.path.realpath(self._versions_dir(os.path.dirname(skill_path)))
        target = os.path.realpath(os.path.join(base, version_id + ".md"))
        if os.path.commonpath([base, target]) != base or target == base:
            return None
        return target if os.path.isfile(target) else None

    def list_versions(self, name: str, owner: Optional[str] = None) -> Optional[List[Dict]]:
        """Earlier copies of one skill, newest first.

        `None` means "no such skill, for you" and `[]` means "this skill exists
        and has not been edited yet" — two different answers a caller has to be
        able to tell apart, which is why this is not one empty list (`Law 10`).
        """
        path = self._find_skill_path(name, owner)
        if path is None:
            return None
        vdir = self._versions_dir(os.path.dirname(path))
        out: List[Dict] = []
        try:
            entries = sorted(os.listdir(vdir), reverse=True)
        except OSError:
            return out
        for fn in entries:
            m = _VERSION_FILE_RE.match(fn)
            if not m:
                continue
            full = os.path.join(vdir, fn)
            try:
                st = os.stat(full)
            except OSError:
                continue
            out.append({
                "id": fn[:-3],
                "version": m.group(2),
                "saved_at": int(st.st_mtime),
                "bytes": int(st.st_size),
            })
        return out

    def read_version(self, name: str, version_id: str,
                     owner: Optional[str] = None) -> Optional[str]:
        """The SKILL.md text of one earlier copy, or None."""
        path = self._find_skill_path(name, owner)
        if path is None:
            return None
        target = self._version_path(path, version_id)
        if target is None:
            return None
        try:
            with open(target, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None

    def restore_version(self, name: str, version_id: str,
                        owner: Optional[str] = None,
                        keep_lifecycle: bool = False) -> bool:
        """Put an earlier copy back as the live SKILL.md. `P8-11`.

        The restore goes through the ordinary writer, so **the copy it replaces
        is itself kept** — a rollback made by mistake costs one more click
        rather than the work it undid.

        Identity does not travel with the body. A snapshot is a file a person can
        hand-edit, and `name`, `category` and `owner` decide which directory the
        skill lives in and which id the UI holds; letting a restore carry them
        would be the rename that `_apply_skill_md` and the markdown-save endpoint
        each already refuse, arriving by a third door.
        """
        path = self._find_skill_path(name, owner)
        if path is None:
            return False
        text = self.read_version(name, version_id, owner=owner)
        if text is None:
            return False
        current = self._read_skill(path)
        if current is None:
            return False
        try:
            sk = Skill.from_markdown(text, path=path)
        except Exception as e:
            logger.warning("Could not parse version %s of %s: %s", version_id, name, e)
            return False
        sk.name = current.name
        sk.category = current.category
        sk.owner = current.owner
        sk.created = current.created or sk.created
        if keep_lifecycle:
            # `B2098`. For a restore the agent asks for: an earlier copy that
            # was published is not a publish, so today's status, confidence and
            # source stay (`skill_publish.LIFECYCLE_FIELDS`).
            sk.status, sk.confidence, sk.source = current.status, current.confidence, current.source
        self._write_skill(sk)
        return True

    # ----------------------------------------------------------------------
    # Export — `P8-16`
    # ----------------------------------------------------------------------

    def export_skill(self, name: str, owner: Optional[str] = None) -> Optional[Dict[str, str]]:
        """One skill's directory as `{relative path: text}`, or None if absent.

        The exact shape `import_bundle_from_files` takes, so an export is an
        import's inverse and a round trip is a round trip rather than two
        formats that nearly agree (`Law 14`). The caps are the importer's own
        constants for the same reason: an export that could not be imported
        back would be a backup nobody can restore.

        `versions/` is excluded. It is this install's edit history, not part of
        the skill, and shipping it would put a colleague's rejected drafts in
        whatever the user shares.
        """
        path = self._find_skill_path(name, owner)
        if path is None:
            return None
        # A binary or unreadable extra file is not a reason to fail the export
        # of the procedure somebody actually wants; `_files_under` skips it.
        return self._files_under(os.path.dirname(path))

    def _write_skill(self, sk: Skill, *, bump: bool = True, why: str = "",
                     session_id: Optional[str] = None) -> str:
        """Persist a skill, keeping whatever it replaced.

        `P8-10`. Every write in this module lands here, which is why one place
        can make the guarantee: if the new markdown differs *substantively* from
        what is on disk, the old text goes to `versions/` first and the patch
        number moves. A caller that set the version itself is believed — a
        person who typed `2.0.0` meant it — and that is exactly the case no
        caller in this repo exercises today, which is why the field had never
        moved off `1.0.0`.
        """
        path = self._skill_file(sk.category or "general", sk.name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        from core.atomic_io import atomic_write_text
        try:
            with open(path, encoding="utf-8") as f:
                old_text = f.read()
        except OSError:
            old_text = None
        text = sk.to_markdown()
        old_sk = None
        if old_text is not None and old_text != text:
            try:
                old_sk = Skill.from_markdown(old_text)
            except Exception:
                old_sk = None
            if old_sk is not None and _content_fingerprint(old_sk) != _content_fingerprint(sk):
                self._keep_version(path, old_text, old_sk.version)
                if bump and str(sk.version or "") == str(old_sk.version or ""):
                    sk.version = _bump_patch(sk.version)
                    text = sk.to_markdown()
        atomic_write_text(path, text)
        sk.path = path
        self._record_growth(sk, old_sk, formed=old_text is None, why=why, session_id=session_id)
        return path

    @staticmethod
    def _record_growth(sk: Skill, old: Optional[Skill], *, formed: bool, why: str,
                       session_id: Optional[str]) -> None:
        """`P13-08`. The rows one write of `sk` makes: what changed, from what
        to what, and why when the writer said."""
        owner = sk.owner or None
        conf = round(float(sk.confidence or 0.0), 3)
        if formed:
            _skill_event(sk.name, "formed", owner=owner, session_id=session_id,
                         source=sk.source, confidence=conf, status=sk.status, why=why)
            return
        if old is None:
            return
        before = round(float(old.confidence or 0.0), 3)
        if abs(conf - before) >= 0.005:
            _skill_event(sk.name, "strengthened" if conf > before else "weakened", owner=owner,
                         confidence=conf, previous=before, why=why)
        if normalize_status(old.status) != normalize_status(sk.status):
            _skill_event(sk.name, "published" if normalize_status(sk.status) == "published"
                         else "drafted", owner=owner, why=why)
        if _content_fingerprint(old) != _content_fingerprint(sk):
            _skill_event(sk.name, "edited", owner=owner, version=sk.version, why=why,
                         renamed_from=old.name if old.name != sk.name else None)

    def backfill_owner(self, primary_owner: str, valid_owners: Optional[set[str]] = None) -> int:
        """Assign legacy/unclaimed skill files to the primary owner.

        Skills are disk-backed, so the DB legacy-owner migration cannot fix
        them. If strict owner filtering is enabled and SKILL.md files have no
        owner or an owner from a deleted/test account, the UI appears empty even
        though files still exist. This mirrors the DB legacy-owner sweep.
        """
        primary_owner = (primary_owner or "").strip()
        if not primary_owner:
            return 0
        valid_owners = set(valid_owners or [])
        changed = 0
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk:
                continue
            owner = (sk.owner or "").strip()
            if owner == primary_owner:
                continue
            if owner and owner in valid_owners:
                continue
            sk.owner = primary_owner
            try:
                self._write_skill(sk)
                changed += 1
            except Exception as e:
                logger.warning("Failed to backfill owner for skill %s: %s", sk.name, e)
        return changed

    # ----------------------------------------------------------------------
    # Public API — keeps the old method names so callers don't break
    # ----------------------------------------------------------------------

    def load_all(self, *, only_of: Optional[str] = None) -> List[Dict]:
        """Return every skill as a plain dict, plus any legacy JSON entries.

        `only_of` is `load`'s: that person's own and nobody else's. Theirs were
        picked out of a copy of everyone's and of the whole bundled library,
        made anew for each list, each `/` menu and each turn."""
        usage = self._load_usage()
        out: List[Dict] = []
        seen_names: set[str] = set()
        for path in self._iter_skill_files():
            d = self._parsed_skill(path)
            if not d:
                continue
            name, owner_of = d.get("name"), d.get("owner")
            if only_of is not None and owner_of != only_of:
                seen_names.add(name)
                continue
            d = _copy_skill_dict(d)
            u = self._usage_entry(usage, name, owner_of)
            d["uses"] = int(u.get("uses", 0))
            d["last_used"] = u.get("last_used")
            d["opens"] = int(u.get("opens", 0))
            d["last_opened"] = u.get("last_opened")
            d["audit_verdict"] = u.get("audit_verdict")
            d["audit_needs_approval"] = bool(u.get("audit_needs_approval"))   # `B886`
            d["audit_by_teacher"] = bool(u.get("audit_by_teacher"))
            d["audit_worker_model"] = u.get("audit_worker_model")
            d["audit_teacher_model"] = u.get("audit_teacher_model")
            d["audited_at"] = u.get("audited_at")
            d["necessity"] = u.get("necessity")
            out.append(d)
            seen_names.add(name)

        # The bundled library, second so a user's own skill of the same name
        # shadows it. That shadowing *is* the fork mechanism: save a skill under
        # a bundled name and yours wins, with no merge and nothing to undo.
        # Nobody owns a bundled skill, so one person's own are none of them;
        # its names still decide which legacy rows below are shadowed.
        if only_of is None:
            out.extend(self._library_entries(usage, seen_names))
        elif os.path.exists(self.legacy_file):
            self._library_entries(usage, seen_names)

        # Legacy JSON entries — surfaced as draft, not editable from new flow
        if os.path.exists(self.legacy_file):
            try:
                with open(self.legacy_file, encoding="utf-8") as f:
                    legacy = json.load(f)
                if isinstance(legacy, list):
                    for row in legacy:
                        if not isinstance(row, dict):
                            continue
                        name = slugify(row.get("title") or row.get("id") or "skill")
                        if name in seen_names:
                            continue
                        out.append({
                            "id": row.get("id") or name,
                            "name": name,
                            "description": row.get("title", ""),
                            "version": "0.0.1",
                            "category": "legacy",
                            "tags": row.get("tags") or [],
                            "status": normalize_status(row.get("status")),
                            "confidence": row.get("confidence", 0.5),
                            "source": row.get("source", "imported"),
                            "owner": row.get("owner"),
                            "when_to_use": row.get("problem", ""),
                            "procedure": row.get("steps") or [],
                            "pitfalls": [],
                            "verification": [],
                            "body_extra": row.get("solution", ""),
                            "title": row.get("title", ""),
                            "problem": row.get("problem", ""),
                            "solution": row.get("solution", ""),
                            "steps": row.get("steps") or [],
                            "uses": row.get("uses", 0),
                            "last_used": row.get("last_used"),
                            "_legacy": True,
                        })
            except Exception:
                pass
        return out

    def _library_entries(self, usage: Dict[str, Dict], shadowed: set,
                         *, include_vendored: bool = True) -> List[Dict]:
        """The read-only layers as skill dicts, skipping any name in `shadowed`
        (and adding each name it yields to it, so the first layer wins)."""
        out: List[Dict] = []
        for lib, path in self._iter_library_layers():
            if not include_vendored and lib == VENDORED_LIBRARY:
                continue
            d = self._parsed_skill(path)
            if not d or d.get("name") in shadowed:
                continue
            d = _copy_skill_dict(d)
            u = self._usage_entry(usage, d.get("name"), None)
            d["uses"] = int(u.get("uses", 0))
            d["last_used"] = u.get("last_used")
            d["opens"] = int(u.get("opens", 0))
            d["last_opened"] = u.get("last_opened")
            d["source"] = "bundled"
            d["bundled"] = True
            d["library"] = lib
            d["editable"] = False
            d["owner"] = None          # bundled skills belong to the install
            out.append(d)
            shadowed.add(d.get("name"))
        return out

    def load(self, owner: Optional[str] = None) -> List[Dict]:
        entries = self.load_all(only_of=owner)
        if owner is None:
            return entries
        # SECURITY: strict ownership filter. The previous predicate also
        # included skills with NO owner field (`not s.get("owner")`), which
        # leaked legacy / un-stamped skills to every authenticated user.
        # Hide them now; the owner needs to be backfilled on disk if those
        # skills should be visible to a specific user.
        return [s for s in entries if s.get("owner") == owner]

    # ----------------------------------------------------------------------
    # Packages and groups — `P8-49` … `P8-52`
    # ----------------------------------------------------------------------

    @property
    def collections(self):
        """The package and group records for this store (`skill_collections`)."""
        from .skill_collections import SkillCollections

        return SkillCollections(self.skills_root)

    def load_visible(self, owner: Optional[str] = None, *,
                     include_vendored: bool = True) -> List[Dict]:
        """The person's own skills and the install's shipped ones. `B1421`.

        `B1419`. The install's read-only skills belong to every person on it.
        `load(owner)` is the person's *own* store — what they may edit — and so
        held none of them, which meant a signed-in person's model never saw a
        single shipped skill while the same install with sign-in off saw all of
        them. A person's own skill of the same name still shadows the shipped
        one.

        `B1421`. The same was true of the Workshop: it listed `load(owner)`, so
        with sign-in on a person had no card for a shipped skill and no way to
        fork one — the one way to change a shipped procedure. This is what
        fork may copy from and what the card's source route reads;
        `load_active` is this list less what is switched off. The shipped
        entries carry `bundled: True` and `editable: False`, so every write path
        still refuses them.

        `include_vendored=False` is the Workshop's list for a signed-in person:
        Pantheon's own shipped skills, not the 286 vendored ones, which the
        model is not shown (`D-2026-10-26-01` §8) and which a signed-in list
        never carried. Measured: drawing them as cards put the Brain's first
        answer at 4.4–5.3 s against a 3 s bound
        (`tests/test_the_brain_says_it_is_loading.py`).

        `B1498`. With no owner, `load(None)` is the whole store — the library
        layers included — and this used to hand it back whole, so the flag was
        honoured for a person and ignored for nobody: an owner-less Workshop
        list drew all 286 vendored cards, the cost `B1421` measured. The flag
        now means the same thing either way. A person's own skill of a vendored
        name carries no `library` key (it shadowed the entry), so it stays.
        """
        entries = self.load(owner=owner)
        if owner is not None:
            own = {s.get("name") for s in entries}
            entries = entries + self._library_entries(self._load_usage(), own,
                                                      include_vendored=include_vendored)
        elif not include_vendored:
            entries = [s for s in entries if s.get("library") != VENDORED_LIBRARY]
        return entries

    def load_active(self, owner: Optional[str] = None) -> List[Dict]:
        """`load()` without the skills a switched-off package or group holds.

        `P8-51`. What the model may be shown — the injected catalogue, the
        keyword retrieval and the tool-selection pass all read this and not
        `load()`, which is what the Skills window reads, so a switched-off
        skill stays in view and editable while it is left out of every prompt.
        """
        entries = self.load_visible(owner=owner)
        try:
            off = self.collections.disabled_names(owner)
        except Exception:
            logger.warning("skill switches unreadable; every skill treated as on", exc_info=True)
            off = set()
        return [s for s in entries if s.get("name") not in off] if off else entries

    # ----------------------------------------------------------------------
    # Growth — `P13-08`
    # ----------------------------------------------------------------------

    def growth(self, owner: Optional[str], days: int = 7) -> Dict:
        """What happened to `owner`'s skills in the last `days` days, as a
        dated list a person reads: one row per change — formed, stronger,
        weaker, published, back to draft, changed, tested, removed — and one
        per skill for its uses. Each row says what happened (`said`), why
        when anything said why (`why`), and whether the skill is still there
        to open (`exists`). `summary` counts the skills behind each change and
        `sentence` says the week in one line. Newest first.

        `P13-08`'s `Verify:` is *a cold reader can say which skills got better
        this week, and why, from the page alone* — so the reason travels with
        the row it explains, from the writer that knew it (`update_skill`'s
        `why`, the audit's verdict), and is never reconstructed here."""
        from src.events import owner_events

        days = max(1, min(int(days or 7), 90))
        read = owner_events(SKILL_EVENT_KIND, owner, days=days)
        shown = {s.get("name"): s for s in self.load_visible(owner=owner, include_vendored=False)
                 if s.get("name")}
        rows: List[Dict] = []
        uses: Dict[str, Dict] = {}
        for e in read["events"]:
            change, name, d = e["outcome"], e["name"], e["detail"]
            if change not in SKILL_CHANGES or not name:
                continue
            if change == "used":
                u = uses.setdefault(name, {"count": 0, "last": e["ts"]})
                u["count"] += 1
                u["last"] = e["ts"]
                continue
            rows.append({"at": e["ts"], "skill": name, "change": change,
                         "said": _growth_said(change, d), "why": _growth_why(change, d),
                         "confidence": d.get("confidence"), "previous": d.get("previous"),
                         "verdict": d.get("verdict")})
        for name, u in uses.items():
            n = u["count"]
            rows.append({"at": u["last"], "skill": name, "change": "used", "uses": n,
                         "said": f"Used {n} time{'' if n == 1 else 's'}",
                         "why": "shown to the model in a chat"})
        for row in rows:
            now = shown.get(row["skill"])
            row["exists"] = now is not None
            row["confidence_now"] = now.get("confidence") if now else None
            row["status_now"] = now.get("status") if now else None
        rows.sort(key=lambda r: r["at"] or "", reverse=True)
        summary = {change: len({r["skill"] for r in rows if r["change"] == change})
                   for change in SKILL_CHANGES}
        summary["uses"] = sum(u["count"] for u in uses.values())
        return {"days": days, "rows": rows, "summary": summary,
                "sentence": _growth_sentence(summary, days, read.get("error")),
                "error": read.get("error")}

    def _library_path(self, name: str) -> Optional[str]:
        for path in self._iter_library_files():
            d = self._read_skill_dict(path)
            if d and d.get("name") == name:
                return path
        return None

    def _files_under(self, base: str) -> Dict[str, str]:
        """A skill folder as `{relative path: text}` — `export_skill`'s walk.

        `P22-23` (design § 0.11). `followlinks=False` governs *directories*
        only: a symlinked FILE is still listed in `files`, and `open()` follows
        it — so a skill folder holding `notes.md -> ~/.ssh/id_rsa` exported the
        key. Export is a button now (`GET /api/skills/{skill_id}/export`), so a
        symlinked file is skipped, and anything whose real path has left the
        skill's folder is skipped too.
        """
        from .skill_importer import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES

        out: Dict[str, str] = {}
        total = 0
        real_base = os.path.realpath(base)
        for root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d != VERSIONS_DIRNAME)
            for fn in sorted(files):
                if len(out) >= MAX_FILES or total >= MAX_TOTAL_BYTES:
                    return out
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                if os.path.islink(full):
                    logger.info("Skill export: skipping symlinked %s", rel)
                    continue
                real = os.path.realpath(full)
                if os.path.commonpath([real_base, real]) != real_base:
                    logger.info("Skill export: skipping %s, outside the skill's folder", rel)
                    continue
                try:
                    if os.path.getsize(full) > MAX_FILE_BYTES:
                        logger.info("Skill export: skipping oversized %s", rel)
                        continue
                    with open(full, encoding="utf-8") as f:
                        text = f.read()
                except (OSError, UnicodeDecodeError):
                    logger.info("Skill export: skipping unreadable %s", rel)
                    continue
                total += len(text.encode("utf-8", "ignore"))
                out[rel] = text
        return out

    def install_package(self, pkg, *, owner: Optional[str] = None,
                        publish: bool = True) -> Dict:
        """Install, or refresh, every skill of a fetched package. `P8-49`.

        `B2098`: a skill installed for the first time is **published** —
        whatever its own frontmatter says — because an imported skill is one a
        person chose (the owner's ruling). `publish=False` installs it a draft;
        the route passes that when the import is not a person's
        (`request_is_a_person`). A refresh leaves a skill already installed at
        the status it has.

        Each skill is written once, under its section's category — or the
        package's, when it declares no sections — and the package is recorded
        with the local name of each of its folders. A second import of the same
        repository **refreshes** the skills it installed the first time: same
        names, same folders, the previous SKILL.md kept in `versions/`, and the
        status and confidence a person gave them left alone. A name that is
        taken by any other skill — the person's own, another package's, or a
        bundled one — is not overwritten; the imported skill is saved under the
        next free name and the result says so.

        Returns `{"package", "installed", "updated", "renamed", "notes",
        "files", "named"}`.
        """
        from core.atomic_io import atomic_write_text
        from .skill_importer import SkillImportError, _safe_relpath

        col = self.collections
        prior = col.package(owner, pkg.id) or {}
        names: Dict[str, str] = dict(prior.get("names") or {})
        entries = self.load_all()
        taken = {e.get("name") for e in entries}
        own_paths = {}
        for path in self._iter_skill_files():
            d = self._read_skill_dict(path)
            if d and (d.get("owner") or "") == (owner or ""):
                own_paths[d.get("name")] = path
        sections = {sec.id: sec for sec in pkg.sections}
        many = len(pkg.sections) > 1
        installed: List[str] = []
        updated: List[str] = []
        renamed: Dict[str, str] = {}
        files_written = 0
        local_of: Dict[str, str] = {}

        for ps in pkg.skills:
            if "SKILL.md" not in ps.files:
                continue
            sk = Skill.from_markdown(ps.files["SKILL.md"])
            local = names.get(ps.folder)
            current = own_paths.get(local) if local else None
            if current is not None:
                old = self._read_skill(current)
                cat = (old.category if old else None) or "imported"
                target_dir = os.path.dirname(current)
            else:
                want = slugify(ps.name or sk.name or ps.folder.rsplit("/", 1)[-1] or "skill")
                local, i = want, 2
                while local in taken:
                    local, i = f"{want}-{i}", i + 1
                if local != want:
                    renamed[want] = local
                sec = sections.get(ps.section)
                cat = slugify((sec.id if (many and sec) else "") or pkg.title, fallback="imported")
                target_dir = self._skill_dir(cat, local)
                old = None
            for rel, text in ps.files.items():
                if rel == "SKILL.md":
                    continue
                safe = _safe_relpath(rel)
                if safe.split("/")[0] == VERSIONS_DIRNAME:
                    continue
                dest = os.path.join(target_dir, safe)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                atomic_write_text(dest, text)
                files_written += 1
            sk.name, sk.category, sk.owner, sk.source = local, cat, owner, "imported"
            note = f"Imported from {pkg.source_url} ({ps.folder or 'the repository root'})"
            extra = (sk.body_extra or "").strip()
            sk.body_extra = f"{extra}\n\n{note}".strip() if extra else note
            if old is not None:
                sk.status, sk.confidence, sk.version = old.status, old.confidence, old.version
                self._write_skill(sk)
                updated.append(local)
            else:
                sk.status = "published" if publish else "draft"   # `B2098`
                path = self._skill_file(cat, local)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                atomic_write_text(path, sk.to_markdown())
                installed.append(local)
                taken.add(local)
            files_written += 1
            names[ps.folder] = local
            local_of[ps.folder] = local

        if not local_of:
            raise SkillImportError("none of the package's skills had a SKILL.md to install")

        # Sections as fetched, then any skill this package installed before
        # that the fetch did not bring (a one-skill refresh, or a skill the
        # repository has since dropped) — kept where it was, not forgotten.
        out_sections = []
        placed = set()
        for sec in pkg.sections:
            members = [local_of[f] for f in sec.folders if f in local_of]
            if members:
                out_sections.append({"id": sec.id, "title": sec.title,
                                     "description": sec.description, "skills": members})
                placed.update(members)
        for old_sec in prior.get("sections") or []:
            keep = [n for n in old_sec.get("skills") or []
                    if n not in placed and n in own_paths]
            if not keep:
                continue
            same = next((s for s in out_sections if s["id"] == old_sec.get("id")), None)
            if same is None:
                same = {"id": old_sec.get("id"), "title": old_sec.get("title"),
                        "description": old_sec.get("description") or "", "skills": []}
                out_sections.append(same)
            same["skills"].extend(keep)
            placed.update(keep)

        now = time.time()
        full = (not pkg.partial) or prior.get("mode") == "full"
        rec = {
            "id": pkg.id,
            "title": pkg.title if (not pkg.partial or not prior) else prior.get("title") or pkg.title,
            "description": pkg.description or prior.get("description") or "",
            "version": pkg.version or prior.get("version") or "",
            "commit": pkg.commit or prior.get("commit") or "",
            "source": {"owner": pkg.src.owner, "repo": pkg.src.repo, "ref": pkg.src.ref,
                       "url": pkg.source_url},
            "mode": "full" if full else "partial",
            "enabled": prior.get("enabled", True),
            "installed_at": prior.get("installed_at") or now,
            "updated_at": now,
            "sections": out_sections,
            "names": {f: n for f, n in names.items() if n in placed},
        }
        rec = col.put_package(owner, rec)
        return {"package": rec, "installed": installed, "updated": updated,
                "renamed": renamed, "notes": list(pkg.notes), "files": files_written,
                "named": local_of.get(pkg.named) or ""}

    def remove_package(self, pid: str, *, owner: Optional[str] = None,
                       keep_skills: bool = False) -> Optional[Dict]:
        """Forget a package and, unless asked to keep them, delete its skills."""
        from .skill_collections import package_skills

        col = self.collections
        rec = col.package(owner, pid)
        if rec is None:
            return None
        removed: List[str] = []
        if not keep_skills:
            for name in package_skills(rec):
                if self.delete_skill(name, owner=owner):
                    removed.append(name)
        col.drop_package(owner, pid)
        return {"package": rec, "removed": removed}

    def fork_skill(self, name: str, new_name: Optional[str] = None,
                   owner: Optional[str] = None) -> Optional[Dict]:
        """A separately named copy, for when a skill should diverge. `P8-52`.

        The one time a copy is right (`D-2026-09-30-01`): the person means the
        two to differ. The fork is theirs — no package, no groups — and says
        in its body which skill it came from. A bundled skill can be forked
        too; that is the other way, beside shadowing it under its own name.
        """
        own_path = self._find_skill_path(name, owner)
        path = own_path or self._library_path(name)
        if path is None:
            return None
        shipped = own_path is None
        src = self._read_skill(path)
        if src is None:
            return None
        taken = {e.get("name") for e in self.load_all()}
        want = slugify(new_name or f"{name}-fork")
        local, i = want, 2
        while local in taken:
            local, i = f"{want}-{i}", i + 1
        from core.atomic_io import atomic_write_text
        from .skill_importer import _safe_relpath

        cat = src.category or "general"
        target_dir = self._skill_dir(cat, local)
        for rel, text in self._files_under(os.path.dirname(path)).items():
            if rel == "SKILL.md":
                continue
            dest = os.path.join(target_dir, _safe_relpath(rel))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            atomic_write_text(dest, text)
        sk = src
        sk.name, sk.owner, sk.source = local, owner, "user"
        sk.version = "1.0.0"
        note = f"Forked from `{name}`."
        extra = (sk.body_extra or "").strip()
        sk.body_extra = f"{extra}\n\n{note}".strip() if extra else note
        dest = self._skill_file(cat, local)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        atomic_write_text(dest, sk.to_markdown())
        sk.path = dest
        out = sk.to_dict()
        out["forked_from"] = name
        if shipped:
            # `B1421`. A copy of a shipped skill is how a person changes it, so
            # from here on their copy is the one their model is shown.
            try:
                self.collections.replace_with_copy(owner, name, local)
                out["replaces"] = name
            except Exception:
                logger.warning("the copy of %s was made but does not replace it", name,
                               exc_info=True)
        return out

    # ----------------------------------------------------------------------
    # The vendored library as a shelf — browse it, take a skill off it
    # ----------------------------------------------------------------------

    def library_catalogue(self, owner: Optional[str] = None) -> List[Dict]:
        """The vendored skills a person can add, as light rows.

        The 286 stay out of the model's catalogue (`D-2026-10-26-01` §8) and
        out of the Workshop's card list (`B1421`'s 3 s bound), which left them
        with no way to be found at all: the owner read that as every skill
        gone. This is the shelf — name, description, category and tags only, no
        usage or similarity pass — and a skill the person already holds under
        that name is marked rather than offered twice.
        """
        own = {s.get("name") for s in self.load(owner=owner)} if owner is not None else {
            s.get("name") for s in self.load_all() if not s.get("bundled")}
        out: List[Dict] = []
        seen: set = set()
        for lib, path in self._iter_library_layers():
            if lib != VENDORED_LIBRARY:
                continue
            d = self._read_skill_dict(path)
            name = (d or {}).get("name")
            if not name or name in seen:
                continue
            seen.add(name)
            out.append({
                "name": name,
                "description": d.get("description") or "",
                "category": d.get("category") or "",
                "tags": list(d.get("tags") or []),
                "added": name in own,
            })
        out.sort(key=lambda r: r["name"])
        return out

    def adopt_library_skill(self, name: str, owner: Optional[str] = None) -> Optional[Dict]:
        """Copy a vendored skill into the person's store, published.

        Under its own name where it can, so it shadows the library entry for
        them alone (the fork mechanism `load_all` describes); the copy is
        theirs to edit, and the model is shown it from the next turn. Another
        person's skill already at that path gets a suffixed name rather than
        being overwritten. Returns None when no vendored skill has the name.
        """
        own_path = self._find_skill_path(name, owner)
        if own_path is not None:
            existing = self._read_skill(own_path)
            return existing.to_dict() if existing else None
        path = None
        for lib, p in self._iter_library_layers():
            if lib != VENDORED_LIBRARY:
                continue
            d = self._read_skill_dict(p)
            if d and d.get("name") == name:
                path = p
                break
        if path is None:
            return None
        src = self._read_skill(path)
        if src is None:
            return None
        from core.atomic_io import atomic_write_text
        from .skill_importer import _safe_relpath

        cat = src.category or "general"
        local, i = name, 2
        while os.path.exists(self._skill_file(cat, local)):
            local, i = f"{name}-{i}", i + 1
        target_dir = self._skill_dir(cat, local)
        for rel, text in self._files_under(os.path.dirname(path)).items():
            if rel == "SKILL.md":
                continue
            dest = os.path.join(target_dir, _safe_relpath(rel))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            atomic_write_text(dest, text)
        sk = src
        sk.name, sk.owner, sk.source = local, owner, "library"
        sk.status = "published"
        sk.confidence = max(_to_float(sk.confidence, 0.0), 0.9)
        dest = self._skill_file(cat, local)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        atomic_write_text(dest, sk.to_markdown())
        sk.path = dest
        out = sk.to_dict()
        out["adopted_from"] = name
        return out

    # ----------------------------------------------------------------------
    # CRUD — disk-backed
    # ----------------------------------------------------------------------

    def add_skill(
        self,
        title: str = "",
        problem: str = "",
        solution: str = "",
        steps: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        source: str = "learned",
        teacher_model: Optional[str] = None,
        confidence: float = 0.8,
        session_id: Optional[str] = None,
        owner: Optional[str] = None,
        # New-schema fields (optional; fall back to old shape if absent)
        name: Optional[str] = None,
        description: Optional[str] = None,
        category: str = "general",
        when_to_use: Optional[str] = None,
        procedure: Optional[List[str]] = None,
        pitfalls: Optional[List[str]] = None,
        verification: Optional[List[str]] = None,
        platforms: Optional[List[str]] = None,
        requires_toolsets: Optional[List[str]] = None,
        fallback_for_toolsets: Optional[List[str]] = None,
        status: str = "draft",
        version: str = "1.0.0",
        body_extra: Optional[str] = None,
    ) -> Dict:
        # Normalize name
        nm = slugify(name or title or description or "skill")

        # Free dedup-at-creation (always, no API): for LLM-authored skills,
        # skip if a near-identical skill already exists. User-authored skills
        # are never auto-skipped — a human asked for it, and `P9-12`'s undo
        # depends on that exemption to restore a deleted member of a duplicate
        # pair. The every-X AI audit handles the fuzzier near-duplicates this
        # cheap check won't catch.
        #
        # `P8-15` / `B731`. The comparison is `skill_lint.skill_similarity`, the
        # same function the author-facing lint and the nightly blocker use, so
        # the 0.82 refused here and the 0.38 shown to the author are two points
        # on **one** scale. It used to be `_tokenize`/`_jaccard` — a whitespace
        # split that keeps stopwords and two-character words — which measured
        # 1.65× higher than the lint's tokens on the same pair, so the two
        # numbers were never comparable and `B731` compared them anyway.
        # Measured over all 40,755 pairs of the bundled library on 2026-09-19:
        # the corpus maximum is 0.700 on either scale, 0.791 on 2026-12-26, so nothing reaches 0.82
        # and this unification changed no decision this branch has ever made.
        #
        # **And the exemption is no longer silent.** `SkillAddRequest.source`
        # defaults to `"user"`, so every skill added from the Workshop form took
        # the exempt branch and nothing anywhere said what it had just copied.
        # The skill is still created; `_overlaps` says what it sits on top of.
        from .skill_lint import DUPLICATE_REFUSAL, skill_overlaps
        _all = self.load_all()
        _dedup_pool = _all if owner is None else [s for s in _all if s.get("owner") == owner]
        _candidate = {
            "name": nm,
            "description": (description or title or ""),
            "when_to_use": (when_to_use if when_to_use is not None else (problem or "")),
            "procedure": list(procedure if procedure is not None else (steps or [])),
            "tags": list(tags or []),
        }
        if source != "user":
            for s in _dedup_pool:
                if skill_similarity(_candidate, s) >= DUPLICATE_REFUSAL:
                    # Near-identical — don't grow the library; bump the
                    # existing skill's usage and return it so the caller
                    # knows it already exists.
                    try:
                        self.record_use(s["name"], owner=s.get("owner"))
                    except Exception:
                        pass
                    return {**s, "_deduped": True, "_duplicate_of": s.get("name"),
                            "_duplicate_score": round(skill_similarity(_candidate, s), 3)}

        # Avoid clobbering an existing skill with the same name
        existing = {s["name"] for s in _all}
        base = nm
        i = 2
        while nm in existing:
            nm = f"{base}-{i}"
            i += 1

        sk = Skill(
            name=nm,
            description=(description or title or "").strip(),
            version=version,
            category=category or "general",
            tags=list(tags or []),
            platforms=list(platforms or []),
            requires_toolsets=list(requires_toolsets or []),
            fallback_for_toolsets=list(fallback_for_toolsets or []),
            status=normalize_status(status),   # `BRAIN-M-2`
            confidence=float(confidence),
            source=source,
            teacher_model=teacher_model,
            owner=owner,
            when_to_use=(when_to_use if when_to_use is not None else (problem or "")),
            procedure=list(procedure if procedure is not None else (steps or [])),
            pitfalls=list(pitfalls or []),
            verification=list(verification or []),
            # `B1951`. The notes as given when the caller has them (a backup
            # restore does). `solution` is only their old alias, and it is
            # dropped whenever the skill also has steps.
            body_extra=(body_extra if body_extra is not None
                        else (solution if solution and not procedure else "")),
        )
        self._write_skill(sk, session_id=session_id)

        # `P8-15`. What the new skill sits on top of, on the scale the lint uses.
        # Advisory and never a refusal: this is the branch a person asked for.
        out = sk.to_dict()
        try:
            _cand = dict(_candidate, name=nm)
            overlaps = skill_overlaps(_cand, _dedup_pool)
            if overlaps:
                out["_overlaps"] = overlaps
        except Exception:
            logger.debug("overlap report skipped", exc_info=True)
        # `B1490`. A required tool no turn can have keeps this skill out of
        # every catalogue for good. Still saved — a person asked for it, and the
        # name may be a tool they are about to add — but the save says which
        # entry, so the caller can tell them; and it is logged, so a skill the
        # model wrote with a made-up tool name is not dropped in silence.
        from .skill_lint import unknown_toolsets
        unknown = unknown_toolsets(sk.requires_toolsets)
        if unknown:
            out["_unknown_toolsets"] = unknown
            logger.info("skill %s requires %s, which no tool is called; it will not be "
                        "shown to the model until that name is fixed", nm, unknown)
        return out

    def import_bundle_from_files(
        self,
        files: Dict[str, str],
        *,
        owner: Optional[str] = None,
        source_url: str = "",
        category: str = "imported",
        publish: bool = True,
    ) -> Dict:
        """Install a fetched skill bundle (relative path → text) under skills/.

        `B2098`: published, as every import is, unless `publish=False` — the
        route's answer when the import is not a person's."""
        from .skill_importer import SkillImportError, pick_skill_md, _safe_relpath
        from core.atomic_io import atomic_write_text

        if not files:
            raise SkillImportError("empty bundle")
        _rel, skill_md = pick_skill_md(files)
        sk = Skill.from_markdown(skill_md)
        nm = slugify(sk.name or _rel.split("/")[-2] or "skill")
        cat = slugify(category or sk.category or "imported", fallback="imported")

        existing = {s["name"] for s in self.load_all()}
        base = nm
        i = 2
        while nm in existing:
            nm = f"{base}-{i}"
            i += 1

        skill_dir = self._skill_dir(cat, nm)
        os.makedirs(skill_dir, exist_ok=True)

        # Preserve bundle layout (templates/, references/, etc.) under the skill dir.
        # `B926`: relative to the skill's own folder. The keys are repository
        # paths (`skills/pdf/forms.md`), so a bundle fetched from a subfolder
        # landed at `<skill>/skills/pdf/forms.md`, where SKILL.md's own
        # `forms.md` reference no longer pointed.
        bundle_dir = "/".join(_rel.split("/")[:-1])
        prefix = f"{bundle_dir}/" if bundle_dir else ""
        for rel, content in files.items():
            if prefix and rel.startswith(prefix):
                rel = rel[len(prefix):]
            safe = _safe_relpath(rel)
            dest = os.path.join(skill_dir, safe)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            atomic_write_text(dest, content)

        sk.name = nm
        sk.category = cat
        sk.owner = owner
        sk.source = "imported"
        sk.status = "published" if publish else "draft"   # `B2098`
        if source_url:
            extra = (sk.body_extra or "").strip()
            note = f"Imported from {source_url}"
            sk.body_extra = f"{extra}\n\n{note}".strip() if extra else note
        atomic_write_text(self._skill_file(cat, nm), sk.to_markdown())
        sk.path = self._skill_file(cat, nm)
        out = sk.to_dict()
        if nm != base:
            # `B926`: the import says when it did not keep the name it was given.
            out["_renamed_from"] = base
        return out

    def update_skill(self, skill_id: str, updates: Dict, owner: Optional[str] = None,
                     *, why: str = "") -> bool:
        """`skill_id` is the slug name. Allows updating any field plus
        renames if `name` changes (file is moved on disk).

        The call is owner-scoped: it matches a skill on disk only if
        `skill.owner == owner` (string compare; both empty-string and
        None mean "ownerless"). When `owner is None` (the default), the
        call only matches skills whose own `owner` field is empty —
        callers that want to edit an owned skill must pass the matching
        owner explicitly. This prevents a caller with one owner from
        mutating a file owned by another user that happens to share
        the same slug across category directories. The `owner` key in
        `updates` is also ignored — ownership is not an editable field
        via this path; rename or admin tooling is required for that.

        `why` (`P13-08`) is the reason the growth view shows beside the change
        — the audit's verdict, a person's edit — and nothing else reads it.
        """
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != skill_id:
                continue
            if (sk.owner or "") != (owner or ""):
                continue

            old_dir = os.path.dirname(path)

            scalar_keys = (
                "description", "version", "category", "status", "confidence",
                "source", "teacher_model", "when_to_use",
                "body_extra",
            )
            for k in scalar_keys:
                if k in updates:
                    setattr(sk, k, updates[k])
            if "status" in updates:
                sk.status = normalize_status(sk.status)   # `BRAIN-M-2`
            list_keys = ("tags", "procedure", "pitfalls", "verification",
                         "platforms", "requires_toolsets", "fallback_for_toolsets", "fits")
            for k in list_keys:
                if k in updates:
                    setattr(sk, k, list(updates[k] or []))

            # Old-schema field aliases
            if "title" in updates and "description" not in updates:
                sk.description = updates["title"]
            if "problem" in updates and "when_to_use" not in updates:
                sk.when_to_use = updates["problem"]
            if "solution" in updates and "body_extra" not in updates and not sk.procedure:
                sk.body_extra = updates["solution"]
            if "steps" in updates and "procedure" not in updates:
                sk.procedure = list(updates["steps"] or [])

            # Rename
            new_name = slugify(updates.get("name") or sk.name)
            if new_name != sk.name:
                # `B1978`. Not onto a name this owner uses in any category: the
                # folder check below sees only this one, and two skills with
                # one name are edited, deleted and grouped by whichever is
                # walked first.
                if self._find_skill_path(new_name, owner) is not None:
                    logger.warning("Skill rename target name in use: %s", new_name)
                    return False
                sk.name = new_name

            # Write to potentially new path
            new_path = self._skill_file(sk.category, sk.name)
            if new_path != path:
                # Move the whole skill directory if rename or recategorize
                new_dir = os.path.dirname(new_path)
                if os.path.isdir(new_dir):
                    logger.warning(f"Skill rename target exists: {new_dir}")
                    return False
                os.makedirs(os.path.dirname(new_dir), exist_ok=True)
                os.rename(old_dir, new_dir)
                # Also rename usage key
                with holding(self.usage_file):
                    usage = self._load_usage()
                    old_usage_key = self._usage_key(skill_id, sk.owner)
                    if old_usage_key in usage:
                        usage[self._usage_key(sk.name, sk.owner)] = usage.pop(old_usage_key)
                        self._save_usage(usage)
            self._write_skill(sk, why=why)
            if sk.name != skill_id:
                # `P8-50`. Groups and packages hold names, so a rename is
                # carried to them — a reference that could dangle is a copy.
                try:
                    self.collections.rename_skill(owner, skill_id, sk.name)
                except Exception:
                    logger.warning("skill rename not carried to its groups", exc_info=True)
            return True
        return False

    def delete_skill(self, skill_id: str, owner: Optional[str] = None, *, why: str = "") -> bool:
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != skill_id:
                continue
            if (sk.owner or "") != (owner or ""):
                continue
            skill_dir = os.path.dirname(path)
            try:
                # Remove the whole skill dir
                for root, dirs, files in os.walk(skill_dir, topdown=False):
                    for f in files:
                        os.remove(os.path.join(root, f))
                    for d in dirs:
                        os.rmdir(os.path.join(root, d))
                os.rmdir(skill_dir)
            except Exception as e:
                logger.warning(f"Failed to remove skill dir {skill_dir}: {e}")
                return False
            with holding(self.usage_file):
                usage = self._load_usage()
                usage_key = self._usage_key(skill_id, sk.owner)
                if usage_key in usage:
                    del usage[usage_key]
                    self._save_usage(usage)
            try:
                self.collections.forget_skill(owner, skill_id)
            except Exception:
                logger.warning("deleted skill not removed from its groups", exc_info=True)
            _skill_event(skill_id, "removed", owner=sk.owner or None,
                         confidence=round(float(sk.confidence or 0.0), 3), why=why)
            return True
        return False

    def record_use(self, skill_id: str, owner: Optional[str] = None) -> None:
        """One retrieval. `uses` counts what was **shown** to the model.

        `P8-21` re-measured what this number means and it is not what the card
        says. Its only caller is `agent_loop._build_system_prompt`, which
        increments it for every skill `get_relevant_skills` returned — before
        the model has read a word of it. So "used 40 times" is "matched 40
        times", and the matcher is Jaccard overlap against the last user
        message.

        `Law 1` and `Law 2` keep it exactly as it is: `uses` is on the wire, on
        the card and in three sort orders. What changed is that it is no longer
        the **only** number, and no longer the one that earns a retrieval boost.
        See `record_open`.
        """
        with holding(self.usage_file):
            usage = self._load_usage()
            key = self._usage_key(skill_id, owner)
            entry = usage.setdefault(key, {"uses": 0, "last_used": None})
            entry["uses"] = int(entry.get("uses", 0)) + 1
            entry["last_used"] = int(time.time())
            self._save_usage(usage)
        _skill_event(skill_id, "used", owner=owner)   # `P13-08`; with the counts let go

    @_counts
    def record_open(self, skill_id: str, owner: Optional[str] = None) -> None:
        """One open. `opens` counts what the model **fetched**. `P8-21`.

        A skill is opened when something calls `manage_skills action=view` and
        reads the whole SKILL.md. The index line carries name, description and
        category only (`skill_injection.INJECTED_FIELDS`), so fetching the file
        is a deliberate second step taken after reading the line — which is the
        nearest thing to evidence of use that exists anywhere on this path.

        It is not "the skill worked": nothing in this product knows that. It is
        "the model wanted the procedure", and that is a strictly better signal
        than "the retriever emitted it", which is what `uses` records.
        """
        usage = self._load_usage()
        key = self._usage_key(skill_id, owner)
        entry = usage.setdefault(key, {"uses": 0, "last_used": None})
        entry["opens"] = int(entry.get("opens", 0)) + 1
        entry["last_opened"] = int(time.time())
        self._save_usage(usage)

    # ----------------------------------------------------------------------
    # Reading a single skill (used by the skill_view tool)
    # ----------------------------------------------------------------------

    def _readable_skill_path(self, name: str, owner: Optional[str],
                             include_library: bool) -> Optional[str]:
        """The person's own file for `name`, else — on a read path that asked
        for it — the shipped one. `B590`/`B1419`: a write path must never be
        handed a library file, so the fallback is opt-in per call site."""
        path = self._find_skill_path(name, owner)
        if path is None and include_library:
            path = self._library_path(name)
        return path

    def read_skill_md(self, name: str, owner: Optional[str] = None, *,
                      include_library: bool = False) -> Optional[str]:
        path = self._readable_skill_path(name, owner, include_library)
        if path is None:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except Exception:
            return None

    def read_skill_reference(self, name: str, ref_path: str, owner: Optional[str] = None,
                             *, include_library: bool = False) -> Optional[str]:
        """Read a sub-file under the skill's directory (references/, etc).
        Refuses path traversal."""
        path = self._readable_skill_path(name, owner, include_library)
        if path is None:
            return None
        base = os.path.realpath(os.path.dirname(path))
        target = os.path.realpath(os.path.join(base, ref_path))
        if os.path.commonpath([base, target]) != base or target == os.path.dirname(path):
            return None
        if not os.path.isfile(target):
            return None
        try:
            with open(target, encoding="utf-8") as f:
                return f.read()
        except Exception:
            return None

    # ----------------------------------------------------------------------
    # Index — the lightweight summary injected into the system prompt
    # ----------------------------------------------------------------------

    def injectable_skills(
        self,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
    ) -> List[Dict]:
        """Every skill this turn may put in front of the model, whole.

        `B1361` (`fx9-skills`, 2026-10-14). *"May the model see this skill"* had
        **two** answers and they disagreed. `index_for` — the catalogue — applied
        four gates: published-or-teacher-draft, `platforms`, `requires_toolsets`,
        `fallback_for_toolsets`. The matched-skill injection in
        `agent_loop._build_system_prompt` passed `load_active()` straight to
        `get_relevant_skills`, which applies **none** of them, so the same
        message carried a catalogue that withheld a skill and a body that pasted
        its whole procedure in under *"a procedure proven to work. Follow them
        step by step."* Measured on `0bd089d` with six installed skills: a user's
        `half-written-thing` draft and a `needs-bash-only` skill whose
        `requires_toolsets: [bash]` was switched off were both withheld from the
        catalogue and both injected as bodies — the second undoing exactly the
        gate `B60` went to the trouble of honouring.

        So the gates live here once and the catalogue is this list's projection
        (`Law 7`). `get_relevant_skills` keeps its own looser rule, because its
        other callers — `GET /api/skills/search` and `manage_skills
        action=search` — are a *person* searching their own store, where a draft
        is exactly what they are looking for. What narrowed is the prompt.

        `B586`. The gates are `skill_gate`'s, which answers *why* as well as
        *whether*, so the preview's sentence about a skill left out and this
        list's decision to leave it out are one reading of the skill.
        """
        return [s for s in self.load_active(owner=owner)
                if skill_gate(s, active_toolsets=active_toolsets, platform=platform) is None]

    def withheld_from_index(
        self,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
    ) -> List[Dict]:
        """The person's own skills the catalogue leaves out, each with why. `B586`.

        `P8-06`'s preview shows what the model is given; a skill a person wrote
        and cannot find there needs the other half — the gate that kept it out,
        in a sentence (`describe_skill_gate`). Their own skills only: the
        install's shipped ones are the install's, and listing 286 vendored
        drafts nobody is shown would bury the one line that matters.

        `{"name", "gate", "why", …}` per skill; `gate` is the enum
        `skill_gate` returns, or `"off"` for a skill a switched-off package or
        group holds (`P8-51`, applied in `load_active` before any gate).
        """
        active_names = {s.get("name") for s in self.load_active(owner=owner)}
        out: List[Dict] = []
        for s in self.load_visible(owner=owner, include_vendored=False):
            if s.get("bundled"):
                continue
            name = s.get("name")
            if name not in active_names:
                verdict: Optional[Dict] = {"gate": "off"}
            else:
                verdict = skill_gate(s, active_toolsets=active_toolsets, platform=platform)
            if verdict is None:
                continue
            row = {"name": name, **verdict}
            row["why"] = describe_skill_gate(row)
            out.append(row)
        out.sort(key=lambda r: str(r.get("name") or ""))
        return out

    def index_for(
        self,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
    ) -> List[Dict]:
        """Return the `[{name, description, category, status}]` list the
        agent sees in its system prompt.

        Includes:
          - All published skills.
          - Drafts written by the teacher-escalation loop
            (`source == "teacher-escalation"`). The whole point of
            the teacher loop is for the student to find the new
            procedure on the very next turn — waiting for a manual
            publish click defeats the loop.

        Excludes user-created drafts (status=draft, source != teacher-
        escalation) — those are work-in-progress and pollute the
        prompt with half-finished procedures.

        `B1361`. The four gates above are `injectable_skills`' now, and this is
        its projection: the catalogue and the matched bodies cannot disagree
        about which skills exist, because there is one list.
        """
        out = []
        for s in self.injectable_skills(owner=owner, active_toolsets=active_toolsets,
                                        platform=platform):
            # `B1737`. The core set is listed too, so the model chooses a
            # procedure by its description rather than waiting for the
            # request's words to match one (`arrives_when_matched`).
            status = s.get("status")
            out.append({
                "name": s["name"],
                "description": s.get("description") or s.get("title", ""),
                "category": s.get("category", "general"),
                "status": status or "published",
                # `P4-16`. Where the procedure came from, and — when a teacher
                # wrote it — which model. The index is what the agent is shown,
                # so it is also what a report of "what was it shown" has to read
                # from; deriving those two fields from a second pass over the
                # store would be a second answer to the same question. Neither
                # reaches the prompt: the prompt lines are built from `name`,
                # `description` and `category` only.
                "source": s.get("source") or "",
                "teacher_model": s.get("teacher_model") or "",
                # `P8-21`. Carried for `render_skill_index_block`'s decision
                # about what survives the catalogue budget, and printed on no
                # prompt line — the same arrangement `source` and
                # `teacher_model` already have for `P4-16`'s receipt.
                "uses": int(s.get("uses") or 0),
                "opens": int(s.get("opens") or 0),
                # `B1737`. The install's own read-only skill: the catalogue
                # names it and leaves its description to `use_skill`.
                "shipped": bool(s.get("bundled")),
            })
        out.sort(key=lambda x: (x["category"], x["name"]))
        return out

    # ----------------------------------------------------------------------
    # Relevance search (kept for the existing /api/skills/search endpoint
    # and the `manage_skills` action="search"). Now operates on the new
    # field set.
    # ----------------------------------------------------------------------

    def get_relevant_skills(
        self,
        query: str,
        skills: Optional[List[Dict]] = None,
        threshold: float = 0.3,
        max_items: int = 5,
        min_confidence: float = 0.0,
    ) -> List[Dict]:
        if skills is None:
            skills = self.load_all()
        if not skills or not query.strip():
            return []
        # Consider published AND draft skills for relevance retrieval.
        # The teacher-escalation loop writes new skills as drafts; the
        # whole point is for the student to find them on the next try
        # without a manual publish click. The UI flags teacher-written
        # entries with a 🎓 badge so users can demote / delete bad
        # ones when they spot them.
        skills = [s for s in skills if s.get("status") in ("published", "draft")]
        # Confidence gate (used by prompt-injection, NOT by search): a DRAFT
        # skill must clear the bar to be injected. Published skills are already
        # vetted, so they always qualify. Missing confidence = treat as 1.0
        # (legacy skills shouldn't silently vanish). 0 disables the gate.
        if min_confidence > 0:
            def _passes(s):
                if s.get("status") == "published":
                    return True
                # Teacher-escalation drafts are auto-written from a (possibly
                # untrusted) trace and injected as authoritative guidance, so they
                # must EARN injection with an explicit, parseable confidence that
                # clears the bar — fail closed on a missing/garbage value instead
                # of treating it as 1.0. Hand-authored legacy drafts keep the
                # lenient "unset → keep" behavior so they don't silently vanish.
                if s.get("source") == "teacher-escalation":
                    c = s.get("confidence")
                    if c is None:
                        return False
                    return _to_float(c, 0.0) >= min_confidence  # unparseable → fail closed
                c = s.get("confidence")
                if c is None:
                    return True  # unset → don't filter (legacy)
                return _to_float(c, 1.0) >= min_confidence  # unparseable → pass
            skills = [s for s in skills if _passes(s)]
        if not skills:
            return []

        query_tokens = _tokenize(query)
        # `P8-20`. Computed once for the whole sweep rather than per skill —
        # `get_relevant_skills` runs over the user's store *plus* the 286
        # bundled files on every turn that injects, which is the cost `P8-19`
        # went to some trouble to bring down.
        query_aim = _aim(query_tokens)
        scored = []
        for sk in skills:
            text = " ".join([
                sk.get("name", ""),
                sk.get("description", ""),
                sk.get("when_to_use", ""),
                " ".join(sk.get("tags", []) or []),
                " ".join(sk.get("procedure", []) or []),
            ])
            # `P8-20` / `B792`. Was `_jaccard(query_tokens, _tokenize(text))`.
            # `_relevance` returns that number or a larger one, never a
            # smaller one — see its docstring for why that is the shape of
            # the fix and not a hedge.
            score = _relevance(query_tokens, query_aim, _tokenize(text))
            tagged = False
            for tag in sk.get("tags", []) or []:
                # Match tags as whole tokens, not substrings: `tag in query`
                # boosted e.g. a "ai" tag for any query containing "email".
                tag_tokens = _tokenize(tag)
                if tag_tokens and tag_tokens <= query_tokens:
                    score = max(score, 0.3) * 1.3
                    tagged = True
            if not tagged and _only_by_its_tags(sk):
                continue
            if query.lower() in (sk.get("description") or "").lower():
                score = max(score, 0.6)
            score *= 1.0 + _to_float(sk.get("confidence"), 0.5) * 0.1
            # `P8-21`. This boost used to key off `uses`, which is written by
            # this very function's caller for every skill it returns — so one
            # keyword coincidence bought a permanent 5% advantage in the next
            # match, and the next, compounding luck into rank. `opens` is the
            # model fetching the procedure through `manage_skills action=view`,
            # which nothing in the retrieval path writes.
            if sk.get("opens", 0) > 0:
                score *= 1.05
            if score >= threshold:
                scored.append((score, sk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [sk for _, sk in scored[:max_items]]

    # ----------------------------------------------------------------------
    # `B1737`. The model's own search — `use_skill query=…`
    # ----------------------------------------------------------------------

    def find_skills(
        self,
        query: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        limit: int = 8,
    ) -> List[Dict]:
        """Skills for a kind of work, chosen by the model rather than matched.

        `B1737`, the owner's ask (2026-11-01): when the agent starts QA it
        should be able to call on the QA skills, and on the frontend skills when
        it designs for the web. The catalogue lists what this turn is offered;
        this searches that **and** the vendored library, which stays out of
        every catalogue (`D-2026-10-26-01` §8: *"they remain searchable and
        viewable"*) and until now had no search the model could reach.

        Ranked on the words of the query against each skill's name, category
        and tags (counted double) and its description and *when to use*, with
        a crude stem so *testing* finds *test* and a short list of synonyms,
        counted half, so *QA* finds testing and *frontend* finds UI
        (`_FIND_SYNONYMS`). A skill this turn is offered wins a tie, because
        it is written for Pantheon's own tools; library rows are marked.
        Rows: `{name, description, category, source}` with `source` one of
        `pantheon` (shipped here), `yours` (the person's own) or `library`.
        """
        orig = _find_tokens(query)
        if not orig:
            return []
        syn = _find_tokens(query, expand=True) - orig
        # `B2904`: a gear sheet is in no catalogue, and is found here like the rest.
        offered = [s for s in self.load_active(owner=owner)
                   if (skill_gate(s, active_toolsets=active_toolsets) or {"gate": "fits"})["gate"] == "fits"]
        offered_names = {s.get("name") for s in offered}
        library = [s for s in self.load_active(owner=owner)
                   if s.get("library") == VENDORED_LIBRARY
                   and s.get("name") not in offered_names]

        def score(sk: Dict) -> float:
            strong = _find_tokens(" ".join([
                str(sk.get("name") or "").replace("-", " "),
                str(sk.get("category") or ""),
                " ".join(str(t) for t in (sk.get("tags") or [])),
            ]))
            weak = _find_tokens(" ".join([
                str(sk.get("description") or ""), str(sk.get("when_to_use") or "")])) - strong
            total = 0.0
            for words, weight in ((orig, 1.0), (syn, 0.5)):
                total += weight * (2.0 * len(words & strong) + len(words & weak))
            # One original word in a description is 1 / len(orig); a skill
            # filed under the query's own word (name, category, tag) twice that.
            value = total / len(orig)
            # Pantheon's own procedures name Pantheon's tools; a library one
            # was written for another harness, so a tie goes to ours.
            return value * (1.15 if sk.get("name") in offered_names else 1.0)

        scored = [(score(sk), sk) for sk in offered + library]
        scored = [(v, sk) for v, sk in scored if v >= _FIND_FLOOR]
        scored.sort(key=lambda r: (-r[0], str(r[1].get("name") or "")))
        rows: List[Dict] = []
        for _, sk in scored[:max(1, int(limit))]:
            if sk.get("name") in offered_names:
                source = "pantheon" if sk.get("bundled") else "yours"
            else:
                source = "library"
            rows.append({"name": sk["name"],
                         "description": sk.get("description") or "",
                         "category": sk.get("category") or "general",
                         "source": source})
        return rows

    def library_count(self, owner: Optional[str] = None) -> int:
        """How many vendored skills `find_skills` can reach. `B1737`."""
        try:
            return sum(1 for s in self.load_active(owner=owner)
                       if s.get("library") == VENDORED_LIBRARY)
        except Exception:
            return 0
