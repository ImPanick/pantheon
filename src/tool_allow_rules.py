# SPDX-License-Identifier: AGPL-3.0-or-later
"""P7-04 — the owner-scoped auto-allow rule store behind the `allow_listed` rung.

`src/tool_capabilities.py` owns the gate. This module owns the rules it asks,
and the seam between them is one callable, `(tool_name, content) -> bool`, built
once per run by :func:`allow_rule_lookup_for` and handed to
`ToolRunSecurityContext.allow_rule_lookup` by `src/agent_loop.py`.

An **allow** rule decides nothing about whether an action may run. The gate
consults one only for an action it would otherwise refuse, so it can turn a
refusal into an allow and can do nothing else.

`B2328` (`code-ide` P8) adds the two rules a person writes the other way,
which only ever narrow: **deny** (never run it; no approval and no Auto lifts
it) and **ask** (always ask first, on every rung, in Auto too). Neither is a
second copy of `src/tool_policy.py`, which still decides what may run at all:
a deny rule refuses part of what policy allows, and can never allow anything
policy refuses. Strictest wins: a deny beats an ask, and an ask beats an allow.

A rule may be **for one project** (`project`, the run's workspace folder) or
for everywhere (empty). A project rule answers only inside that folder.

Four match kinds:

    any     every action of this tool
    exact   the normalised content equals the stored pattern
    prefix  the normalised content starts with the stored pattern
    glob    the pattern, where `*` is any run of characters and `?` any one
            (`git push *`, `src/*.py`); a trailing ` *` also matches with
            nothing after it, so `git push *` is `git push` too

A command tool's call is held against each command it runs, and a file tool's
against the paths it names (`tool_capabilities.rule_subjects`): an allow covers
a compound command only when it covers every command in it, and a deny or an
ask matches when any one of them matches. A command that cannot be read whole
is never covered by an allow, and a deny or ask is then looked for anywhere in
its text.

There is no regex kind and there must not be one. Users cannot write a regex
that means what they think it means, which in an allow-list means granting more
than they intended; and a catastrophically backtracking pattern evaluated on the
tool-dispatch path is a denial of service. Neither failure is worth the
expressiveness.

Normalisation is ``strip()`` on both sides and nothing else. Internal whitespace
is not collapsed and case is not folded, so ``git  push`` and ``GIT PUSH`` do not
match a rule written for ``git push``. This control only ever grants, so matching
*less* than the author meant costs a confirmation prompt, while matching *more*
costs the thing the prompt was protecting.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


MATCH_ANY = "any"
MATCH_EXACT = "exact"
MATCH_PREFIX = "prefix"
MATCH_GLOB = "glob"

EFFECT_ALLOW = "allow"
EFFECT_ASK = "ask"
EFFECT_DENY = "deny"
#: `B2328`. What a rule does, narrowest grant first.
EFFECTS: Tuple[str, ...] = (EFFECT_DENY, EFFECT_ASK, EFFECT_ALLOW)

# The set of kinds that exist. This tuple is authoritative for *which* kinds a
# chooser may offer — `GET /api/tool-allow-rules` returns it so nothing keeps a
# second copy of the three strings — but **not for the order they are shown in**.
#
# CORRECTED 2026-08-29. This comment used to read "ordered widest-first, which is
# the order a chooser should present them in", and the UI it was written for
# deliberately does the opposite. The UI is right: the widest grant is the one
# clicked without reading, and a list of permissions should widen as it goes
# rather than open on the answer that gives the most away. Presentation order is
# the chooser's call; membership is this tuple's.
MATCH_KINDS: Tuple[str, ...] = (MATCH_ANY, MATCH_EXACT, MATCH_PREFIX, MATCH_GLOB)

MAX_TOOL_NAME_LEN = 200
# Long enough for any realistic command or argument prefix, short enough that
# the identity index stays inside the btree row-size limit of the non-SQLite
# backends this schema is written to survive on.
MAX_PATTERN_LEN = 1024
# `B2328`. A glob is matched in time proportional to the pattern times the
# text, never worse; text past this is not looked at (a deny then looks at the
# start, an allow does not cover it).
MAX_GLOB_TEXT_LEN = 65536
MAX_PROJECT_LEN = 1024
# One owner's rules are loaded into memory for the life of a run, and the list
# view returns all of them. Neither wants an unbounded row count.
MAX_RULES_PER_OWNER = 200

# How long a run may keep its snapshot of an owner's rules.
#
# Rules are loaded once and reused because a database read per tool call on the
# dispatch path is a cost with no reader. But a snapshot held for the whole run
# is a revocation that does not take effect, and a run can last hours. Five
# seconds is short enough that "revoke" means revoked before the user has
# finished reading the confirmation, and long enough that one model turn's worth
# of tool calls shares a single query.
#
# The stale direction that matters is revocation, not creation: a rule created
# mid-run and not yet visible costs one confirmation prompt, while a rule revoked
# mid-run and still visible costs the thing the prompt was protecting.
#
# A TTL rather than an in-process invalidation counter on purpose. A counter is
# exact, but only within one worker: under any multi-worker deployment a
# revocation issued to worker A would go on being ignored by worker B forever.
# Bounded-and-wrong beats exact-and-silently-partial for a control that grants.
SNAPSHOT_TTL_SECONDS = 5.0


class AllowRuleError(ValueError):
    """A rule the store refuses to write. The message is shown to the user."""


def _database():
    """Resolve `core.database` at call time.

    Imported here rather than at module scope so `SessionLocal` is read from the
    live module attribute — tests rebind it, and a `from ... import SessionLocal`
    would silently keep the first factory it saw.
    """
    import core.database as cdb

    return cdb


def normalize_owner(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def normalize_tool_name(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def normalize_content(value: Any) -> str:
    """`strip()` and nothing more — see the module docstring."""
    return str(value).strip() if value is not None else ""


def normalize_pattern(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def normalize_match_kind(value: Any) -> str:
    kind = str(value).strip().lower() if value is not None else ""
    return kind if kind in MATCH_KINDS else ""


def normalize_effect(value: Any) -> str:
    effect = str(value).strip().lower() if value is not None else ""
    return effect if effect in EFFECTS else ""


def normalize_project(value: Any) -> str:
    """A project folder as a rule stores it: trimmed, without a trailing `/`.
    Empty is everywhere."""
    text = str(value).strip() if value is not None else ""
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return text


def in_project(project: str, workspace: Any) -> bool:
    """Whether a rule for `project` answers in a run whose folder is
    `workspace`: everywhere, that folder, or a folder inside it."""
    if not project:
        return True
    here = normalize_project(workspace)
    return bool(here) and (here == project or here.startswith(project.rstrip("/") + "/"))


def glob_match(pattern: str, text: str) -> bool:
    """`B2328`. `*` any run of characters, `?` any one, everything else itself.

    The two-pointer walk, which backs up only to the last `*` — linear in the
    text for each star, so no pattern a person can write makes the tool-dispatch
    path slow. A trailing ` *` also matches with nothing after it."""
    pattern = str(pattern)
    text = str(text)[:MAX_GLOB_TEXT_LEN]
    if pattern.endswith(" *") and text == pattern[:-2]:
        return True
    p = t = 0
    star = mark = -1
    while t < len(text):
        if p < len(pattern) and (pattern[p] == "?" or pattern[p] == text[t]) and pattern[p] != "*":
            p += 1
            t += 1
        elif p < len(pattern) and pattern[p] == "*":
            star, mark = p, t
            p += 1
        elif star != -1:
            p = star + 1
            mark += 1
            t = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def glob_search(pattern: str, text: str) -> bool:
    """Whether the glob matches anywhere in `text` — how a deny or an ask is
    looked for in a command that cannot be read whole."""
    core = pattern[:-2] if pattern.endswith(" *") else pattern
    return glob_match(f"*{core}*", text)


def rule_matches(match_kind: Any, pattern: Any, content: Any) -> bool:
    """Does one stored rule cover this action's content?

    Every branch that is not a match the caller can state precisely answers
    False, including an unrecognised kind: this function is the last thing
    between a stored row and an allow, so "I do not know what this row means"
    has to read as "no".
    """
    kind = normalize_match_kind(match_kind)
    if kind == MATCH_ANY:
        return True
    stored = normalize_pattern(pattern)
    if not stored:
        # An empty exact/prefix pattern is `any` wearing another kind's name —
        # every string starts with "". `create_rule` rejects one, and this
        # rejects a row that reached the table by some other path.
        return False
    normalized = normalize_content(content)
    if kind == MATCH_EXACT:
        return normalized == stored
    if kind == MATCH_GLOB:
        return glob_match(stored, normalized)
    if kind == MATCH_PREFIX:
        # Literal prefix, with no token-boundary rule bolted on. A boundary rule
        # would stop `git s` matching `git shove-everything`, but it would stop
        # it matching `git status` too — it separates nothing while making the
        # control impossible to predict from its own name. The mitigation for an
        # over-broad prefix belongs where the rule is written, which is why the
        # list shows the pattern verbatim and revoking is one call.
        return normalized.startswith(stored)
    return False


def _as_dict(row: Any) -> Dict[str, Any]:
    return {
        "id": row.id,
        "owner": row.owner,
        "tool_name": row.tool_name,
        "match_kind": row.match_kind,
        "pattern": row.pattern,
        "effect": normalize_effect(getattr(row, "effect", None)) or EFFECT_ALLOW,
        "project": normalize_project(getattr(row, "project", None)),
        "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def list_rules(owner: Any) -> List[Dict[str, Any]]:
    """Every rule this owner has, newest first. An unusable owner has none."""
    owner_key = normalize_owner(owner)
    if not owner_key:
        return []
    cdb = _database()
    db = cdb.SessionLocal()
    try:
        rows = (
            db.query(cdb.ToolAllowRule)
            .filter(cdb.ToolAllowRule.owner == owner_key)
            .order_by(cdb.ToolAllowRule.created_at.desc())
            .limit(MAX_RULES_PER_OWNER)
            .all()
        )
        return [_as_dict(row) for row in rows]
    finally:
        db.close()


def _widens_own_reach(tool_name: str, pattern: str) -> bool:
    """`P7-02`. Asked of the gate's own module, so this store and the gate
    cannot disagree about which actions no rule may cover."""
    from src.tool_capabilities import self_escalation_for

    return self_escalation_for(tool_name, pattern) is not None


def create_rule(
    owner: Any,
    tool_name: Any,
    match_kind: Any,
    pattern: Any = "",
    effect: Any = EFFECT_ALLOW,
    project: Any = "",
) -> Dict[str, Any]:
    """Write one rule, or return the identical rule this owner already has.

    Re-creating an existing rule answers with that rule rather than a second
    copy of it. The caller's intent — "this should be allowed" — is satisfied
    either way, and the list stays free of twins that make revocation look
    broken.

    Raises :class:`AllowRuleError` on anything it will not store. Refusing is
    always safe here; writing a rule nobody can describe is not.
    """
    owner_key = normalize_owner(owner)
    if not owner_key:
        raise AllowRuleError("An allow rule needs an owner.")

    tool = normalize_tool_name(tool_name)
    if not tool:
        raise AllowRuleError("An allow rule needs a tool name.")
    if len(tool) > MAX_TOOL_NAME_LEN:
        raise AllowRuleError(f"Tool name is longer than {MAX_TOOL_NAME_LEN} characters.")

    kind = normalize_match_kind(match_kind)
    if not kind:
        raise AllowRuleError(
            "Match kind must be one of: " + ", ".join(MATCH_KINDS) + "."
        )

    what = normalize_effect(effect if effect not in (None, "") else EFFECT_ALLOW)
    if not what:
        raise AllowRuleError("A rule does one of: " + ", ".join(EFFECTS) + ".")
    where = normalize_project(project)
    if len(where) > MAX_PROJECT_LEN:
        raise AllowRuleError(f"Project folder is longer than {MAX_PROJECT_LEN} characters.")
    if where and not where.startswith(("/", "~")):
        raise AllowRuleError("A project is its folder's full path, as the Code window opens it.")

    stored_pattern = normalize_pattern(pattern)
    if kind == MATCH_ANY:
        # Whatever was sent alongside `any` is not consulted by the matcher, so
        # storing it would put a string in the list that reads like a condition
        # and is not one.
        stored_pattern = ""
    elif not stored_pattern:
        raise AllowRuleError(
            f"A '{kind}' rule needs a pattern. To allow every use of a tool, "
            f"choose '{MATCH_ANY}' instead."
        )
    elif len(stored_pattern) > MAX_PATTERN_LEN:
        raise AllowRuleError(f"Pattern is longer than {MAX_PATTERN_LEN} characters.")
    elif what == EFFECT_ALLOW and kind == MATCH_EXACT and _widens_own_reach(tool, stored_pattern):
        # `P7-02`. The gate asks before every one of these and consults no rule
        # first, so an exact rule for one could never be used — and the card's
        # chooser would still have said "Saved. Pantheon will stop asking before
        # it does this." That is the control-that-reports-success-and-does-
        # nothing `P7-04` already had to come back for once. The chooser shows
        # this sentence verbatim in place of the toast. `prefix` and `any` rules
        # still cover the rest of what the tool does, so they are not refused.
        raise AllowRuleError(
            "Pantheon asks every time the assistant wants more access, so this "
            "cannot be saved as a rule. Your approval still covers this one action."
        )

    cdb = _database()
    db = cdb.SessionLocal()
    try:
        existing = (
            db.query(cdb.ToolAllowRule)
            .filter(
                cdb.ToolAllowRule.owner == owner_key,
                cdb.ToolAllowRule.tool_name == tool,
                cdb.ToolAllowRule.match_kind == kind,
                cdb.ToolAllowRule.pattern == stored_pattern,
                cdb.ToolAllowRule.effect == what,
                cdb.ToolAllowRule.project == where,
            )
            .first()
        )
        if existing is not None:
            return _as_dict(existing)

        count = (
            db.query(cdb.ToolAllowRule)
            .filter(cdb.ToolAllowRule.owner == owner_key)
            .count()
        )
        if count >= MAX_RULES_PER_OWNER:
            raise AllowRuleError(
                f"You already have {MAX_RULES_PER_OWNER} allow rules. "
                "Revoke one before adding another."
            )

        row = cdb.ToolAllowRule(
            id=str(uuid.uuid4()),
            owner=owner_key,
            tool_name=tool,
            match_kind=kind,
            pattern=stored_pattern,
            effect=what,
            project=where,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _as_dict(row)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def delete_rule(owner: Any, rule_id: Any) -> bool:
    """Revoke one of this owner's rules. False if they do not have it.

    Scoped by owner in the WHERE clause rather than checked after the read, so
    there is no path where a rule is loaded first and the ownership test is the
    thing that gets forgotten.
    """
    owner_key = normalize_owner(owner)
    key = str(rule_id).strip() if rule_id is not None else ""
    if not owner_key or not key:
        return False
    cdb = _database()
    db = cdb.SessionLocal()
    try:
        deleted = (
            db.query(cdb.ToolAllowRule)
            .filter(
                cdb.ToolAllowRule.owner == owner_key,
                cdb.ToolAllowRule.id == key,
            )
            .delete(synchronize_session=False)
        )
        db.commit()
        return bool(deleted)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


#: One rule as a run holds it: `(id, kind, pattern, effect, project)`.
_Rule = Tuple[str, str, str, str, str]


def _rule_covers(kind: str, pattern: str, subject: str) -> bool:
    """One rule against one command or one spelling of a path."""
    return rule_matches(kind, pattern, subject)


def _allows(rules: Tuple[_Rule, ...], tool: str, content: Any, workspace: Any) -> Optional[str]:
    """The id of the allow rule (or the first of the rules) that covers this
    whole call, or `None`."""
    from src.tool_capabilities import rule_subjects

    grants = [r for r in rules if r[3] == EFFECT_ALLOW]
    if not grants:
        return None
    for rule_id, kind, pattern, _e, _p in grants:
        if kind == MATCH_ANY:
            return rule_id
    whole = normalize_content(content)
    for rule_id, kind, pattern, _e, _p in grants:
        # An exact rule is the call the person read, all of it: it covers that
        # call, compound or not.
        if kind == MATCH_EXACT and rule_matches(kind, pattern, whole):
            return rule_id
    subjects = rule_subjects(tool, content, workspace)
    if subjects.runs is not None:
        # `B2328`. Every command it runs, each covered — `git status && rm -rf
        # ~` is not `git status`. One that cannot be read whole is covered by
        # nothing narrower than `any`.
        if subjects.unreadable or not subjects.runs:
            return None
        first = None
        for run in subjects.runs:
            # An exact rule is the call as the person read it, and a command
            # read back out of a call has lost its quoting and spacing — so it
            # covers whole calls only (above), never one command of many.
            hit = next((r[0] for r in grants if r[1] in (MATCH_PREFIX, MATCH_GLOB)
                        and _rule_covers(r[1], r[2], run)), None)
            if hit is None:
                return None
            first = first or hit
        return first
    if subjects.paths:
        hit = next((r[0] for r in grants if r[1] in (MATCH_EXACT, MATCH_PREFIX)
                    and rule_matches(r[1], r[2], whole)), None)
        if hit:
            return hit
        first = None
        for spellings in subjects.paths:
            hit = next((r[0] for r in grants if r[1] == MATCH_GLOB
                        and any(glob_match(r[2], sp) for sp in spellings)), None)
            if hit is None:
                return None
            first = first or hit
        return first
    return next((r[0] for r in grants if rule_matches(r[1], r[2], whole)), None)


def _stops(rules: Tuple[_Rule, ...], tool: str, content: Any,
           workspace: Any) -> Optional[Tuple[str, _Rule]]:
    """The deny (first) or ask rule this call meets, or `None`. A rule meets
    the call when it matches the call's text, any command it runs, or any
    spelling of any path it names."""
    stops = [r for r in rules if r[3] in (EFFECT_DENY, EFFECT_ASK)]
    if not stops:
        return None
    from src.tool_capabilities import rule_subjects

    whole = normalize_content(content)
    subjects = rule_subjects(tool, content, workspace)
    texts = [whole, *(subjects.runs or ()), *(sp for spellings in subjects.paths for sp in spellings)]
    for effect in (EFFECT_DENY, EFFECT_ASK):
        for rule in stops:
            if rule[3] != effect:
                continue
            kind, pattern = rule[1], rule[2]
            if kind == MATCH_ANY or any(rule_matches(kind, pattern, t) for t in texts):
                return effect, rule
            if subjects.unreadable and pattern:
                # What it runs is not known: the rule is looked for anywhere
                # in its text, so a deny is not dodged by `eval` or `$CMD`.
                if (kind == MATCH_GLOB and glob_search(pattern, whole)) or (
                        kind in (MATCH_PREFIX, MATCH_EXACT) and pattern in whole):
                    return effect, rule
    return None


def rule_words(effect: str, tool: str, kind: str, pattern: str, project: str = "") -> str:
    """`B2328`. A deny or ask rule, in the words the refusal and the card use."""
    what = f"anything {tool} does" if kind == MATCH_ANY else f"“{pattern}”"
    where = f" in {project}" if project else ""
    if effect == EFFECT_DENY:
        return (f"You told Pantheon never to run {what} with {tool}{where}, so it was not run. "
                f"Change it in Settings, under “Rules you wrote”.")
    return f"You told Pantheon to ask every time before {what} with {tool}{where}."


class _OwnerAllowRules:
    """The `(tool_name, content) -> bool` callable for one owner.

    Holds a snapshot of that owner's rules, indexed by tool name, and refreshes
    it when :data:`SNAPSHOT_TTL_SECONDS` has passed. Never raises: the gate reads
    a raised exception as "no rule" already, but a store that cannot answer must
    not be able to make an agent run fail either.

    `B2328`: bound to the run's folder, so a rule for one project answers only
    there; `stop(tool, content)` is the deny-and-ask half.
    """

    __slots__ = ("_owner", "_workspace", "_by_tool", "_loaded_at")

    def __init__(self, owner: str, workspace: Any = None) -> None:
        self._owner = owner
        self._workspace = normalize_project(workspace)
        self._by_tool: Optional[Dict[str, Tuple[_Rule, ...]]] = None
        self._loaded_at = 0.0

    def _load(self) -> Dict[str, Tuple[_Rule, ...]]:
        cdb = _database()
        db = cdb.SessionLocal()
        try:
            rows = (
                db.query(cdb.ToolAllowRule)
                .filter(cdb.ToolAllowRule.owner == self._owner)
                .limit(MAX_RULES_PER_OWNER)
                .all()
            )
            by_tool: Dict[str, List[_Rule]] = {}
            for row in rows:
                tool = normalize_tool_name(row.tool_name)
                kind = normalize_match_kind(row.match_kind)
                effect = normalize_effect(getattr(row, "effect", None) or EFFECT_ALLOW)
                project = normalize_project(getattr(row, "project", None))
                if not tool or not kind or not effect:
                    # A row the matcher could not evaluate is skipped rather
                    # than guessed at.
                    continue
                if not in_project(project, self._workspace):
                    continue
                by_tool.setdefault(tool, []).append(
                    (str(row.id), kind, normalize_pattern(row.pattern), effect, project)
                )
            return {tool: tuple(rules) for tool, rules in by_tool.items()}
        finally:
            db.close()

    def _snapshot(self) -> Dict[str, Tuple[_Rule, ...]]:
        now = time.monotonic()
        if self._by_tool is not None and (now - self._loaded_at) < SNAPSHOT_TTL_SECONDS:
            return self._by_tool
        try:
            loaded = self._load()
        except Exception:
            # No rules, not the last rules that worked. A store that errors must
            # never become a store that allows, and an unreachable database is
            # exactly when a stale grant would be least visible.
            logger.debug("Allow-rule snapshot load failed", exc_info=True)
            loaded = {}
        self._by_tool = loaded
        self._loaded_at = now
        return loaded

    def _record_use(self, rule_id: str) -> None:
        """Stamp the rule that matched, so a person can see it is still in use.

        Recency only — see the column's note in `core/database.py` for why there
        is no counter. The match already happened and the rule already exists,
        so failing to write the stamp is not a reason to withhold the grant:
        this swallows everything and the caller still gets its True.
        """
        try:
            cdb = _database()
            db = cdb.SessionLocal()
            try:
                db.query(cdb.ToolAllowRule).filter(
                    cdb.ToolAllowRule.id == rule_id
                ).update(
                    {"last_used_at": cdb.utcnow_naive()},
                    synchronize_session=False,
                )
                db.commit()
            finally:
                db.close()
        except Exception:
            logger.debug("Allow-rule use not recorded", exc_info=True)

    def __call__(self, tool_name: Any, content: Any = None) -> bool:
        try:
            tool = normalize_tool_name(tool_name)
            if not tool:
                return False
            rules = self._snapshot().get(tool)
            if not rules:
                return False
            # A deny or ask is never outranked by an allow: the gate asks the
            # stop half first, and this half answers no to anything it meets.
            if _stops(rules, tool, content, self._workspace) is not None:
                return False
            rule_id = _allows(rules, tool, content, self._workspace)
            if rule_id:
                self._record_use(rule_id)
                return True
            return False
        except Exception:
            logger.debug("Allow-rule lookup failed", exc_info=True)
            return False

    def stop(self, tool_name: Any, content: Any = None) -> Optional[Tuple[str, str]]:
        """`B2328`. `(effect, sentence)` for the deny or ask rule this call
        meets, or `None`. A store that cannot answer answers `None` here — the
        gate's own ladder still stands behind it."""
        try:
            tool = normalize_tool_name(tool_name)
            rules = self._snapshot().get(tool) if tool else None
            if not rules:
                return None
            met = _stops(rules, tool, content, self._workspace)
            if met is None:
                return None
            effect, rule = met
            self._record_use(rule[0])
            return effect, rule_words(effect, tool, rule[1], rule[2], rule[4])
        except Exception:
            logger.debug("Rule stop lookup failed", exc_info=True)
            return None


def allow_rule_lookup_for(
    *,
    owner: Any,
    session_id: Any = None,
    workspace: Any = None,
) -> Optional[Callable[[Any, Any], bool]]:
    """The lookup `src/agent_loop.py` hands to `ToolRunSecurityContext`.

    Returns a callable answering ``lookup(tool_name, content) -> bool``, or
    ``None`` when there is no owner to scope rules to — which the gate reads as
    "no rules", so an ownerless run is gated exactly as it was before this
    module existed.

    ``session_id`` is accepted because the caller's contract passes it and is
    deliberately unused: rules are owner-scoped, so they outlive the chat that
    created them, stay listed after it is archived, and can be revoked from
    anywhere. A session-scoped rule would be a per-session grant that nothing
    lists once the session is gone — the complaint `P7-09` exists to answer.
    ``workspace`` (`B2328`) is the run's folder: a rule for a project answers
    only there.

    Builds the callable without touching the database: an owner with no rules
    should not cost a query at run start, and a store that is unreachable at
    run start should not be a run that fails to start.
    """
    owner_key = normalize_owner(owner)
    if not owner_key:
        return None
    return _OwnerAllowRules(owner_key, workspace)


def rule_stop_lookup_for(*, owner: Any, workspace: Any = None):
    """`B2328`. The `(tool_name, content) -> (effect, sentence) | None` the
    gate asks on every rung, before anything that could let a call through:
    the person's own deny and ask rules. `None` with no owner."""
    owner_key = normalize_owner(owner)
    if not owner_key:
        return None
    return _OwnerAllowRules(owner_key, workspace).stop
