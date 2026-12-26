# SPDX-License-Identifier: AGPL-3.0-or-later
"""Write one row per thing that happened, and keep the window finite.

`P14-01`. `core/database.py` stores `message_count`, `total_input_tokens` and
`total_output_tokens` as **running counters on a session row**. So Pantheon
knows what a conversation has cost in total, and cannot say what it cost on
Tuesday, whether one model is cheaper than another, or whether a change helped.
The time dimension was not hard to query — it was discarded at write.

This module is the write. Everything in `P14` reads from what it produces, and
`P12-08` needs it before it can ask an operator to set a limit it cannot show
them consuming.

THREE RULES, EACH ONE A WAY THIS KIND OF CODE USUALLY GOES WRONG.

**1. It must never break a chat.** Measuring is worth exactly nothing if the
thing being measured stops working. `record_llm_round` opens its own session,
swallows everything, and returns a bool nobody has to check — so a missing
table on an old database, a locked file, or a schema drift costs a row of
history and not a person's message. That is also why it does not share the
session `accumulate_token_usage` uses for its counters: a failed commit here
would otherwise roll back the counter update, and the counters worked before
this file existed.

**2. It must not write a credential.** The metrics dict carries `endpoint_label`
(a human name, e.g. "Local llama.cpp") and `endpoint_id`. It must never carry
the endpoint URL, because those can hold credentials in userinfo or query —
`core/log_safety.redact_url` exists for exactly that reason — and this table is
read by usage views and may be carried in a diagnostic bundle. Anything that
looks like a URL is redacted on the way in rather than trusted.

**3. The window is finite by default.** An append-only table with no ceiling is
a defect on somebody's home server, not a feature. `events_retention_days`
ships at 90; `0` means keep everything, and that is a choice someone makes, not
one they inherit. Pruning is time-gated in-process rather than scheduled,
following `rate_limiter.py`'s pattern — this product has no daily job runner and
adding one for a DELETE would be the larger change.

THE STORE IS SQLITE, AND THAT IS A DECISION WITH A MEASUREMENT BEHIND IT
(`P14-06`, `D-2026-09-18-01`).

`DEFERRED.md` D-05 makes the case for TimescaleDB — hypertables, compression,
continuous aggregates — and the decision is *not yet, and not by default*, on
numbers rather than taste. Measured on this schema, this machine, with
`usage_over_time` and `usage_summary` as they ship:

    90 days ×   200 events/day =  18,000 rows ·  11 MB · chart  13 ms
    90 days × 2,000 events/day = 180,000 rows ·  88 MB · chart  87 ms
   365 days × 2,000 events/day = 730,000 rows · 369 MB · chart 195 ms

A year of a **heavy** install draws its chart in under a fifth of a second on
the store that is already here, so a second database earns nothing today, and
`Law 16` is why a hosted one is not even on the table: a metrics backend nobody
linked is *phoning home*, whatever the vendor calls it. `store_status()` below
is what makes "fine until it is not" a reading rather than a feeling — the
decision names the thresholds, and `src/self_checks.py` puts them in front of
the operator instead of waiting for someone to notice.

**The one thing the measurement did fault was the prune**, and it is fixed here
rather than filed: deleting 550,000 expired rows took **7.3 seconds in one
statement**, on the thread that has just finished a person's chat turn. See
`prune_events`.
"""
import contextvars
import json
import logging
import re
import threading
import time
import uuid
from datetime import timedelta
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_RETENTION_DAYS = 90
# `B1539`. What `events_retention_days` and `auth_events_retention_days` may be
# set to, in days: `0` keeps everything (the documented *forever*), and ten
# years is the top — sanity rather than policy, past the point where the number
# is a decision rather than a typo. A negative window was stored as typed and
# then read here as the default, so the Settings page showed a number the pruner
# was not using. `src.settings.int_setting_ranges` holds both keys to this.
RETENTION_DAYS_RANGE = (0, 3650)

# `P14-06`. The thresholds the decision named, in the code the decision is about.
#
# Both are row counts, because rows are what retention controls and bytes are
# what they imply: the measurement puts a row at ~506 bytes on disk with this
# schema's three indexes, so 500,000 rows is ~250 MB and a ~130 ms chart, and
# 2,000,000 is ~1 GB and a chart a person waits for. `watch` is "this is bigger
# than the shape it was designed for, look at your retention"; `over` is "the
# decision's own revisit condition has arrived".
#
# They are constants rather than settings on purpose: an operator tuning the
# number at which they are warned is tuning the warning, not the store.
STORE_WATCH_ROWS = 500_000
STORE_OVER_ROWS = 2_000_000
# Measured, not guessed — see the module docstring's table. Used only to turn a
# row count into a size an operator can picture; the real file size is reported
# beside it when the database is one we can stat.
MEASURED_BYTES_PER_ROW = 506

# Prune at most this often per process. Cheap enough to check on every write,
# rare enough that the DELETE is invisible.
_PRUNE_INTERVAL_SECONDS = 24 * 60 * 60
# `P14-06`. How much of one prune a person's turn may pay for.
#
# The prune runs inline, at the tail of `record_event`/`record_llm_round`, which
# is the thread that has just finished someone's chat turn. Measured: one
# `DELETE ... WHERE ts < cutoff` over 550,000 expired rows took **7.3 seconds**.
# Steady state is nothing like that — a day's worth is a couple of thousand rows
# and a few milliseconds — but the states that produce a backlog are ordinary:
# retention lowered from `0`, an install that has been off for a month, a first
# prune on a process that has been up for a day.
#
# So the DELETE is batched and time-boxed. What is left over is not forgotten:
# an unfinished prune rearms the interval gate (`_maybe_prune`) so the next
# write picks it up, and the backlog drains over a handful of turns instead of
# stalling one.
_PRUNE_BATCH_ROWS = 5_000
_PRUNE_BUDGET_SECONDS = 0.5
# None means "never pruned in this process", NOT "pruned at time zero".
#
# This was 0.0, and on Linux `time.monotonic()` counts from BOOT — so
# `now - 0.0 < 86400` is True for the first day of a machine's uptime and the
# gate returned early every time. A container starting on a freshly booted host
# would never prune, silently, and whether it pruned at all depended on how long
# the machine had been up. Exactly the class of default this project keeps
# finding: correct-looking, and load-bearing on something unrelated.
_last_prune: Optional[float] = None
_prune_lock = threading.Lock()
# `P14-06`. True when the last prune stopped on its time budget with expired
# rows still in the table. It defeats the 24-hour gate — an unfinished prune
# that then waits a day is a backlog that never drains — and nothing else reads
# it, so a failed prune (which returns 0 and sets nothing) is unaffected.
_prune_unfinished = False

_URLISH = re.compile(r"[a-z][a-z0-9+.-]*://", re.I)


def _safe_label(value: Any) -> Optional[str]:
    """A label, or nothing. Never a URL, and never something unbounded.

    A caller that hands us an endpoint URL instead of its label is a mistake we
    can absorb rather than store: redact it and keep the host. Silently writing
    `https://user:key@host/v1` into a table the usage views render would be the
    kind of leak nobody finds until it is on a screenshot.
    """
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    if not text:
        return None
    if _URLISH.search(text):
        try:
            from core.log_safety import redact_url
            text = redact_url(text) or "<endpoint>"
        except Exception:
            return "<endpoint>"
    return text[:200]


def _retention_days() -> int:
    try:
        from src.settings import get_setting
        value = int(get_setting("events_retention_days", DEFAULT_RETENTION_DAYS))
    except Exception:
        return DEFAULT_RETENTION_DAYS
    return value if value >= 0 else DEFAULT_RETENTION_DAYS


def _auth_retention_days(days: int) -> int:
    """`B685`. The auth audit trail's window: `auth_events_retention_days`
    when an operator set one (`0` keeps it forever), else `days` — the window
    every other row is pruned on, which is what it always followed."""
    try:
        from src.settings import get_setting
        raw = get_setting("auth_events_retention_days", None)
    except Exception:
        return days
    if raw is None or raw == "":
        return days
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return days
    return value if value >= 0 else days


def _int_or_none(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 2**63 - 1 else None


# Turn clock. Set when a chat request begins, read when the round is recorded.
#
# A ContextVar rather than a parameter because the two ends are far apart —
# `routes/chat_routes.py` at one, `accumulate_token_usage` at the other, with
# the whole agent loop in between — and threading a start time through that
# would touch far more than it measures. ContextVars follow async tasks, so
# concurrent turns do not read each other's clocks.
_turn_started: "contextvars.ContextVar[Optional[float]]" = contextvars.ContextVar(
    "pantheon_turn_started", default=None)


# The run this turn's events belong to (`P4-25`). Set beside the clock, so a
# turn cannot have a duration without an identity or the reverse.
_run_id: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "pantheon_run_id", default=None)


def mark_turn_start() -> None:
    """Start the clock for this turn and give it an identity.

    Safe to call more than once per turn — the first call wins, so a retry
    inside one request neither restarts the clock nor splits the receipt in two.
    """
    if _turn_started.get() is None:
        _turn_started.set(time.monotonic())
        _run_id.set(uuid.uuid4().hex)


def current_run_id() -> Optional[str]:
    return _run_id.get()


def _turn_elapsed_ms() -> Optional[int]:
    started = _turn_started.get()
    if started is None:
        return None
    return max(0, int((time.monotonic() - started) * 1000))


def record_event(kind: str, *, name: Optional[str] = None,
                 session_id: Optional[str] = None, owner: Optional[str] = None,
                 duration_ms: Optional[int] = None, outcome: str = "ok",
                 detail: Optional[Dict[str, Any]] = None) -> bool:
    """One row for anything that is not a model round. Never raises.

    `P14-02`. Tool calls, retrievals and approvals all land in the same table as
    `llm_round`, because "what happened at 14:02" should have one place to look
    rather than five — that is the whole reason `P14-01` built a table instead
    of three counters.
    """
    try:
        from core.database import SessionLocal, Event
        db = SessionLocal()
        try:
            db.add(Event(
                kind=kind,
                name=_safe_label(name),
                session_id=session_id,
                run_id=_run_id.get(),
                owner=owner,
                duration_ms=_int_or_none(duration_ms),
                outcome=(outcome or "ok")[:32],
                detail=json.dumps(detail, sort_keys=True, default=str) if detail else None,
            ))
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.debug("event not recorded: %s: %s", type(e).__name__, e)
        return False
    _maybe_prune()
    return True


#: `P11-08`. One `kind` for the whole auth audit trail, so "who logged in, who
#: changed a role, what was refused" is one range scan over the same table
#: everything else in `P14` already writes to.
AUTH_EVENT_KIND = "auth"

#: Substrings that make a detail key a credential. `record_auth_event` drops
#: any key containing one, whatever the caller meant by it. Rule 2 of this
#: module already says a credential must never be written; an audit log is the
#: place most likely to be handed a password by accident, because the function
#: that has one is the function recording the login. A deny-list here is worth
#: more than a docstring asking every future caller to remember.
_SECRETISH = ("password", "passwd", "secret", "token", "totp", "otp", "code",
              "hash", "cookie", "authorization", "credential", "key")


def _audit_detail(detail: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """`detail`, with anything credential-shaped removed. Never raises."""
    if not isinstance(detail, dict):
        return None
    clean: Dict[str, Any] = {}
    for raw_key, value in detail.items():
        key = str(raw_key)
        if any(word in key.lower() for word in _SECRETISH):
            clean[key] = "[redacted]"
            continue
        clean[key] = value
    return clean or None


def record_auth_event(action: str, *, actor: Optional[str] = None,
                      subject: Optional[str] = None, outcome: str = "ok",
                      detail: Optional[Dict[str, Any]] = None) -> bool:
    """One row for one authentication or authorization decision. Never raises.

    `P11-08`. The row asks for logins, role changes, privilege grants and
    failures, and says to feed the telemetry table rather than invent a second
    store — so this is `record_event` with a fixed `kind` and a redaction pass,
    not a new writer. `D-05` made the case for the table and `P14-01` built it;
    an audit log in its own file would be the second store the row forbids and
    the second retention policy nobody would remember to prune (`Law 14`).

    `actor` is who did it and lands in `owner`, so "everything this account did"
    is the index that already exists. `subject` is who it was done TO, which is
    a different person for every admin action and goes in `detail` because the
    table has one owner column and overloading it would make both questions
    unanswerable.

    `outcome` is `"ok"` or `"error"`; a refusal is an event, not a missing one.

    **Local by default, like everything else here.** `Law 16` is about the
    destination: these rows go to the same SQLite table as every other event,
    they leave the machine only through an exporter the operator configured,
    and they are pruned like the rest — on `auth_events_retention_days` when
    an operator set one, else on `events_retention_days` (`B685`). A window is
    a choice an operator can change and an append-only file nobody prunes is
    not.
    """
    payload = _audit_detail(detail) or {}
    if subject:
        payload["subject"] = str(subject)[:200]
    # `B2745`. Where the request came from, when there is one: what a SIEM's
    # sign-in rules group failures by.
    from src import audit_context
    came_from = audit_context.client_ip()
    if came_from and "ip" not in payload:
        payload["ip"] = came_from
    name = _safe_label(str(action or "").strip()[:200] or None)
    try:
        from src import audit_chain
        # Chained since `B2745` (`src/audit_chain.py`), so an edited or removed
        # sign-in shows.
        audit_chain.append(AUTH_EVENT_KIND, {"detail": payload}, name=name,
                           owner=str(actor).strip().lower()[:200] if actor else None,
                           outcome=(outcome or "ok")[:32], run_id=_run_id.get())
    except Exception as e:  # noqa: BLE001 — an audit row never stops the sign-in it records
        logger.warning("auth audit not recorded: %s", type(e).__name__)
        return False
    audit_context.mark_recorded()
    _maybe_prune()
    return True


#: `B684`. The outcomes a reader may ask for. `failures` and `ok` narrow;
#: `all` keeps both, failures first — the successful logins are the noise.
AUTH_OUTCOMES = ("all", "failures", "ok")
#: How far back a party filter looks. The table is pruned on
#: `auth_events_retention_days`, so this bounds a scan, not the history.
_AUTH_SCAN_ROWS = 20000


def auth_events(limit: int = 100, *, outcome: str = "all",
                party: Optional[str] = None) -> Dict[str, Any]:
    """The last *limit* auth audit rows, for a person to read (`B684`).

    `P11-08` wrote `kind="auth"` rows and nothing read them, so *who logged in,
    who changed a role, what was refused* was answerable only with SQL. Two
    things a usage view does not need, both from the row:

    * **either party.** `party` matches the actor (the indexed `owner` column)
      **or** the subject (in `detail`, because an admin action names two people
      and the table has one owner column — `record_auth_event` says why);
    * **failures first.** With `outcome="all"` the refusals come before the
      successes, each newest first, so the first screen is the one worth reading.

    Never raises: an unreadable table is said in `error`, not as an empty list
    that reads as "nobody has signed in".
    """
    out: Dict[str, Any] = {"events": [], "outcome": outcome, "party": party or "",
                           "limit": 0, "error": None}
    outcome = outcome if outcome in AUTH_OUTCOMES else "all"
    out["outcome"] = outcome
    try:
        limit = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        limit = 100
    out["limit"] = limit
    who = (party or "").strip().lower()
    from src import audit_chain
    try:
        from core.database import SessionLocal, Event

        db = SessionLocal()
        try:
            q = db.query(Event).filter(Event.kind == AUTH_EVENT_KIND)
            if outcome == "failures":
                q = q.filter(Event.outcome != "ok")
            elif outcome == "ok":
                q = q.filter(Event.outcome == "ok")
            rows = q.order_by(Event.ts.desc(), Event.id.desc()).limit(
                _AUTH_SCAN_ROWS if who else (limit if outcome != "all" else _AUTH_SCAN_ROWS)).all()
        finally:
            db.close()
    except Exception as e:
        out["error"] = f"The audit log could not be read: {type(e).__name__}: {e}"
        return out

    def view(e) -> Dict[str, Any]:
        try:
            detail = json.loads(e.detail) if e.detail else {}
        except (TypeError, ValueError):
            detail = {}
        if isinstance(detail, dict):
            # `B2745`. The chain's own fields are not what happened. A row
            # whose person was erased says so, and one from before a rename
            # keeps the name it was written under.
            was, erased = detail.get("owner_was"), detail.get("erased")
            detail = audit_chain.recorded(detail)
            if erased:
                detail["erased"] = erased
            elif was and was != e.owner:
                detail["name then"] = was
        subject = detail.pop("subject", None) if isinstance(detail, dict) else None
        return {"ts": e.ts.isoformat() + "Z" if e.ts else None, "action": e.name or "",
                "actor": e.owner or "", "subject": subject or "",
                "outcome": e.outcome or "ok", "detail": detail or {}}

    events = [view(e) for e in rows]
    if who:
        events = [v for v in events if who in (v["actor"].lower(), str(v["subject"]).lower())]
    if outcome == "all":
        events = ([v for v in events if v["outcome"] != "ok"]
                  + [v for v in events if v["outcome"] == "ok"])
    out["events"] = events[:limit]
    return out


def owner_events(kind: str, owner: Optional[str], *, days: int,
                 limit: int = 5000) -> Dict[str, Any]:
    """`P13-08`. One person's rows of one `kind` from the last `days` days,
    oldest first: `{"events": [{ts, name, outcome, session_id, detail}],
    "error"}`. Never raises — an unreadable table is said in `error`, not as an
    empty list that reads as "nothing happened". Rows with no owner are not a
    person's and are not returned."""
    out: Dict[str, Any] = {"events": [], "error": None}
    if not owner:
        return out
    try:
        from core.database import SessionLocal, Event, utcnow_naive

        cutoff = utcnow_naive() - timedelta(days=max(1, int(days)))
        db = SessionLocal()
        try:
            rows = (db.query(Event)
                    .filter(Event.kind == kind, Event.owner == owner, Event.ts >= cutoff)
                    .order_by(Event.ts.asc(), Event.id.asc())
                    .limit(max(1, int(limit))).all())
        finally:
            db.close()
    except Exception as e:
        out["error"] = f"The history could not be read: {type(e).__name__}: {e}"
        return out
    for e in rows:
        try:
            detail = json.loads(e.detail) if e.detail else {}
        except (TypeError, ValueError):
            detail = {}
        out["events"].append({
            "ts": e.ts.isoformat() + "Z" if e.ts else None, "name": e.name or "",
            "outcome": e.outcome or "", "session_id": e.session_id,
            "detail": detail if isinstance(detail, dict) else {}})
    return out


def record_llm_round(session_id: str, metrics: Dict[str, Any], *,
                     outcome: str = "ok") -> bool:
    """One row for one model round. Returns True if it landed; never raises.

    The return value exists for tests. Production callers ignore it on purpose —
    there is nothing useful for a chat handler to do about a failed history
    write, and the temptation to log loudly on every failure is how a broken
    disk turns into a hundred megabytes of log.
    """
    try:
        from core.database import SessionLocal, Event, Session as DBSession

        owner = None
        db = SessionLocal()
        try:
            row = db.query(DBSession).filter(DBSession.id == session_id).first()
            owner = getattr(row, "owner", None) if row else None

            extras = {
                k: metrics.get(k) for k in ("endpoint_id", "requested_model")
                if metrics.get(k) is not None
            }
            # `B2097`. A Nobody turn is counted — its model, tokens and time,
            # which say nothing of what was said — but not tied to its chat,
            # which ends and keeps nothing.
            from src import nobody_mode
            db.add(Event(
                kind="llm_round",
                session_id=session_id if nobody_mode.current_policy().keeps_history else None,
                run_id=_run_id.get(),
                owner=owner,
                model=_safe_label(metrics.get("model") or metrics.get("actual_model")),
                endpoint=_safe_label(metrics.get("endpoint_label")),
                input_tokens=_int_or_none(metrics.get("input_tokens")),
                output_tokens=_int_or_none(metrics.get("output_tokens")),
                # `P14-02` fills this. It measures the TURN — from the chat
                # request arriving to the totals being accumulated — so it
                # includes tool calls and retries, not just time in the model.
                # That is the number an operator watching a dashboard cares
                # about, and calling it round latency without saying so would
                # be the kind of quietly-wrong metric that outlives its author.
                duration_ms=_turn_elapsed_ms(),
                outcome=(outcome or "ok")[:32],
                detail=json.dumps(extras, sort_keys=True) if extras else None,
            ))
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.debug("event not recorded: %s: %s", type(e).__name__, e)
        return False

    _maybe_prune()
    return True


def prune_events(days: Optional[int] = None, *,
                 auth_days: Optional[int] = None,
                 budget_seconds: float = _PRUNE_BUDGET_SECONDS,
                 batch_rows: int = _PRUNE_BATCH_ROWS) -> int:
    """Delete rows older than the retention window. Returns rows removed.

    `B685`. Two windows, one pass: the auth audit trail (`AUTH_EVENT_KIND`)
    on `auth_days` — `auth_events_retention_days`, which follows `days` unless
    an operator set it — and every other row on `days`. Each is its own
    predicate in the same batched, budgeted delete, so a year of audit costs a
    year of audit rows and not a year of model rounds; and `0` for either keeps
    that half whole, as `0` always has.

    `days=0` keeps everything, and says so by doing nothing rather than by
    quietly using a default — a retention setting that silently ignores the
    value you gave it is worse than none.

    **Batched and time-boxed** (`P14-06`). This runs on the thread that has just
    finished a person's chat turn, and one DELETE over a real backlog is not a
    fast statement: 550,000 expired rows measured at 7.3 seconds. It now deletes
    `batch_rows` at a time and stops when the budget is spent, which makes the
    cost of a prune a property of this function rather than of how long the
    machine was switched off.

    `unfinished_prune()` reports whether anything was left; `_maybe_prune` reads
    it and rearms so the next write continues rather than waiting a day. A
    caller that genuinely wants the whole thing in one go — a test, a migration —
    passes `budget_seconds=0`, which means *no budget*, not *no work*.
    """
    global _prune_unfinished
    days = _retention_days() if days is None else days
    auth_days = _auth_retention_days(days) if auth_days is None else auth_days
    # `B2414`. The label audit keeps its own window, row by row; `B2553` the
    # access audit keeps its own too.
    removed_total = prune_label_audit(budget_seconds=budget_seconds)
    removed_total += prune_access_audit()
    removed_total += prune_admin_audit()
    if days <= 0 and auth_days <= 0:
        return removed_total
    try:
        from sqlalchemy import and_, or_, select
        from core.database import SessionLocal, Event, utcnow_naive
        from src import audit_chain
        now = utcnow_naive()
        started = time.monotonic()
        db = SessionLocal()
        try:
            expired = []
            if days > 0:
                expired.append(and_(Event.kind.notin_(audit_chain.KINDS),
                                    Event.ts < now - timedelta(days=days)))
            if auth_days > 0:
                # `B2745`. Only the oldest end of the chain, and only what every
                # audit destination already has.
                expired.append(audit_chain.prunable(db, AUTH_EVENT_KIND,
                                                    now - timedelta(days=auth_days)))
            is_expired = or_(*expired) if len(expired) > 1 else expired[0]
            while True:
                # Delete by id, in batches. `LIMIT` on a DELETE is not portable
                # (SQLite needs a compile-time option, and this runs on whatever
                # `DATABASE_URL` points at), so the batch is selected first and
                # deleted by primary key.
                ids = [row[0] for row in db.execute(
                    select(Event.id).where(is_expired).order_by(Event.id).limit(max(1, batch_rows))
                ).all()]
                if not ids:
                    _prune_unfinished = False
                    break
                removed = db.query(Event).filter(Event.id.in_(ids)).delete(
                    synchronize_session=False)
                db.commit()
                removed_total += int(removed or 0)
                if budget_seconds and (time.monotonic() - started) >= budget_seconds:
                    # More to go. Say so rather than leaving the caller to
                    # assume the window is now clean — the whole point of a
                    # budget is that it stops early, and a silent early stop is
                    # indistinguishable from a finished job.
                    _prune_unfinished = True
                    logger.info(
                        "Prune budget spent after %d event(s); more remain older "
                        "than %d days and the next write will continue",
                        removed_total, days)
                    break
            if removed_total and not _prune_unfinished:
                logger.info("Pruned %d event(s) older than %d days", removed_total, days)
            return removed_total
        finally:
            db.close()
    except Exception as e:
        logger.debug("event prune skipped: %s: %s", type(e).__name__, e)
        return removed_total


def unfinished_prune() -> bool:
    """True when the last prune stopped on its budget with rows still expired."""
    return _prune_unfinished


def _maybe_prune() -> None:
    """Time-gated, so the check costs a float compare on the hot path."""
    global _last_prune
    now = time.monotonic()
    if (_last_prune is not None and not _prune_unfinished
            and now - _last_prune < _PRUNE_INTERVAL_SECONDS):
        return
    with _prune_lock:
        if (_last_prune is not None and not _prune_unfinished
                and time.monotonic() - _last_prune < _PRUNE_INTERVAL_SECONDS):
            return
        _last_prune = time.monotonic()
    prune_events()


def store_status() -> Dict[str, Any]:
    """How big the store has got, against the size the decision was made at.

    `P14-06` / `D-2026-09-18-01`. The decision is *SQLite stays*, and it was made
    on a measurement — 730,000 rows draws a 30-day chart in 195 ms. A decision
    like that is only honest while somebody can tell where they are against it,
    and nothing in the product could say how big this table had become. This is
    that reading, and `src/self_checks.py` is what puts it in front of a person
    rather than waiting to be asked.

    `pressure` is `ok`, `watch` or `over` against `STORE_WATCH_ROWS` /
    `STORE_OVER_ROWS`. `db_bytes` is the whole database file when the store is a
    file-backed SQLite one — it holds thirty other tables, so it is reported as
    what it is and never as the events table's own size, which is what
    `est_bytes` estimates from the measured per-row cost.

    Never raises: it is read by a health surface, and a diagnostic that can take
    a page down is a diagnostic nobody leaves switched on.
    """
    out: Dict[str, Any] = {
        "rows": 0, "oldest": None, "newest": None,
        "retention_days": _retention_days(),
        "est_bytes": 0, "db_bytes": None,
        "watch_rows": STORE_WATCH_ROWS, "over_rows": STORE_OVER_ROWS,
        "pressure": "ok", "unfinished_prune": _prune_unfinished,
    }
    try:
        import os
        from sqlalchemy import func
        from core.database import SessionLocal, Event, engine, _sqlite_db_path

        db = SessionLocal()
        try:
            rows, oldest, newest = db.query(
                func.count(Event.id), func.min(Event.ts), func.max(Event.ts)).one()
        finally:
            db.close()
        out["rows"] = int(rows or 0)
        out["oldest"] = oldest.isoformat() if oldest else None
        out["newest"] = newest.isoformat() if newest else None
        out["est_bytes"] = out["rows"] * MEASURED_BYTES_PER_ROW
        if out["rows"] >= STORE_OVER_ROWS:
            out["pressure"] = "over"
        elif out["rows"] >= STORE_WATCH_ROWS:
            out["pressure"] = "watch"
        try:
            path = _sqlite_db_path(engine.url)
            if path and os.path.exists(path):
                out["db_bytes"] = os.path.getsize(path)
        except Exception:
            pass
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def usage_over_time(days: int = 30, owner: Optional[str] = None) -> Dict[str, Any]:
    """The question that started `P14` (`P14-05`): what has been used, over time.

    Daily buckets, split by model and by owner, aggregated in SQL. `usage_summary`
    answers *how much in total*; this answers *when*, which is the whole reason
    the events table exists — `Session` already knew the total and had thrown the
    timestamp away.

    **Buckets are UTC days**, because `Event.ts` is naive UTC (`utcnow_naive`) and
    inventing a local timezone here would put the boundary in a different place
    than every other timestamp in the product. The caller renders; the caller
    knows where it is.

    **Empty days are filled in.** A series that simply omits a quiet Tuesday
    draws a line straight from Monday to Wednesday, and a gap that reads as
    continuity is the one way a usage chart actively misleads.
    """
    from datetime import date, timedelta as _td
    out: Dict[str, Any] = {"days": days, "owner": owner, "buckets": [],
                           "models": [], "owners": []}
    try:
        from sqlalchemy import func
        from core.database import SessionLocal, Event, utcnow_naive

        days = max(1, min(int(days), 365))
        out["days"] = days
        start_day = (utcnow_naive() - _td(days=days - 1)).date()
        cutoff = utcnow_naive() - _td(days=days)

        db = SessionLocal()
        try:
            day = func.date(Event.ts)

            def scoped(q):
                q = q.filter(Event.kind == "llm_round", Event.ts >= cutoff)
                return q.filter(Event.owner == owner) if owner else q

            rows = scoped(db.query(
                day, Event.model,
                func.count(Event.id),
                func.coalesce(func.sum(Event.input_tokens), 0),
                func.coalesce(func.sum(Event.output_tokens), 0),
                func.coalesce(func.avg(Event.duration_ms), 0),
            )).group_by(day, Event.model).all()

            per_day: Dict[str, Dict[str, Any]] = {}
            models: Dict[str, Dict[str, int]] = {}
            for d, model, n, in_t, out_t, avg_ms in rows:
                key = str(d)
                name = model or "unknown"
                bucket = per_day.setdefault(key, {"day": key, "rounds": 0,
                                                  "input_tokens": 0,
                                                  "output_tokens": 0,
                                                  "by_model": {}})
                bucket["rounds"] += int(n or 0)
                bucket["input_tokens"] += int(in_t or 0)
                bucket["output_tokens"] += int(out_t or 0)
                bucket["by_model"][name] = int(n or 0)
                m = models.setdefault(name, {"rounds": 0, "input_tokens": 0,
                                             "output_tokens": 0, "avg_ms": 0})
                m["rounds"] += int(n or 0)
                m["input_tokens"] += int(in_t or 0)
                m["output_tokens"] += int(out_t or 0)
                m["avg_ms"] = int(avg_ms or 0)

            # Every day in the window, including the quiet ones.
            for i in range(days):
                key = str(start_day + _td(days=i))
                out["buckets"].append(per_day.get(key, {
                    "day": key, "rounds": 0, "input_tokens": 0,
                    "output_tokens": 0, "by_model": {}}))

            out["models"] = [{"model": k, **v} for k, v in
                             sorted(models.items(),
                                    key=lambda kv: -kv[1]["input_tokens"])]

            owner_rows = (db.query(Event.owner, func.count(Event.id),
                                   func.coalesce(func.sum(Event.input_tokens), 0),
                                   func.coalesce(func.sum(Event.output_tokens), 0))
                            .filter(Event.kind == "llm_round", Event.ts >= cutoff)
                            .group_by(Event.owner).all())
            out["owners"] = [
                {"owner": o or "(unattributed)", "rounds": int(n or 0),
                 "input_tokens": int(i or 0), "output_tokens": int(t2 or 0)}
                for o, n, i, t2 in
                sorted(owner_rows, key=lambda r: -(r[2] or 0))
            ]
        finally:
            db.close()
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


def usage_summary(days: int = 30, owner: Optional[str] = None) -> Dict[str, Any]:
    """The question that started the phase: what has this cost, over time.

    Deliberately small. `P14-05` builds the real per-model, per-owner views; this
    is here so `P14-01` ships with a reader rather than a write-only table —
    finished work with no door is the `H` rows, and this phase should not add
    another one.
    """
    out: Dict[str, Any] = {"days": days, "rounds": 0, "input_tokens": 0,
                           "output_tokens": 0, "errors": 0, "by_model": {}}
    try:
        from sqlalchemy import func
        from core.database import SessionLocal, Event, utcnow_naive
        cutoff = utcnow_naive() - timedelta(days=max(1, days))
        db = SessionLocal()
        try:
            # Aggregated in SQL, one row per model, never one per event.
            #
            # The first version of this did `for e in q.all()` — pulling every
            # event in the window into Python to add integers. On a table whose
            # entire design is "this accumulates", that is a memory bomb waiting
            # for a heavy user: 90 days at a few thousand rounds a day is
            # hundreds of thousands of ORM objects to compute six numbers.
            def scoped(q):
                q = q.filter(Event.ts >= cutoff, Event.kind == "llm_round")
                return q.filter(Event.owner == owner) if owner else q

            totals = scoped(db.query(
                func.count(Event.id),
                func.coalesce(func.sum(Event.input_tokens), 0),
                func.coalesce(func.sum(Event.output_tokens), 0),
            )).one()
            out["rounds"] = int(totals[0] or 0)
            out["input_tokens"] = int(totals[1] or 0)
            out["output_tokens"] = int(totals[2] or 0)

            out["errors"] = int(scoped(
                db.query(func.count(Event.id))
            ).filter(func.coalesce(Event.outcome, "ok") != "ok").scalar() or 0)

            rows = scoped(db.query(
                Event.model,
                func.count(Event.id),
                func.coalesce(func.sum(Event.input_tokens), 0),
                func.coalesce(func.sum(Event.output_tokens), 0),
            )).group_by(Event.model).all()
            for model, rounds, in_t, out_t in rows:
                out["by_model"][model or "unknown"] = {
                    "rounds": int(rounds or 0),
                    "input_tokens": int(in_t or 0),
                    "output_tokens": int(out_t or 0),
                }
        finally:
            db.close()
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


# ---------------------------------------------------------------------------
# P4-25 — the receipt
# ---------------------------------------------------------------------------

def record_run_config(*, sampling: Optional[Dict[str, Any]] = None,
                      tools: Optional[Iterable[Any]] = None,
                      fenced: Optional[Iterable[str]] = None,
                      skills: Optional[Iterable[Dict[str, Any]]] = None,
                      suite: Optional[Dict[str, Any]] = None,
                      session_id: Optional[str] = None,
                      owner: Optional[str] = None) -> bool:
    """The three things a run did that nothing kept (`P4-25`).

    Five of the eight items `P4-25` asks for already persisted, and `P14-02`
    added a sixth and seventh — approvals and tool outcomes. These are the
    remainder: **what sampling parameters were resolved, which tool schemas the
    model was actually shown, and which skills were injected at what
    confidence.** Between them they are most of the reason two runs of "the same
    thing" differ, and none of them was written down anywhere.

    **Tool schemas are stored as names plus a hash, not in full.** The point of
    recording them is to make a CHANGE visible — a tool added, removed, or its
    schema edited between two runs. Full schemas are kilobytes each and dozens
    per turn; a stable hash answers the same question at a hundredth of the size,
    and `P4-28`'s diff reads a changed hash exactly as well as a changed blob.
    """
    payload: Dict[str, Any] = {}
    if sampling:
        # Only the knobs that change an answer. A whole request payload would
        # drag the prompt in with it, and a receipt that contains the
        # conversation is a receipt nobody can share.
        keep = ("temperature", "top_p", "top_k", "max_tokens", "presence_penalty",
                "frequency_penalty", "repetition_penalty", "seed", "stop",
                "reasoning_effort", "num_ctx")
        payload["sampling"] = {k: sampling[k] for k in keep if k in sampling}
    if tools is not None:
        payload["tools"] = _tool_fingerprints(tools)
    if fenced is not None:
        # `P17-12`. **The other tool channel**, and names only — a fenced tool
        # is reached by writing its name in a code fence, so there is no schema
        # to hash and nothing a fingerprint would add. `[]` is meaningful and is
        # written: an empty fenced list says the channel was deliberately shut
        # for this turn (the compact prompt forbids tool syntax in chat), which
        # is a different fact from `None`, meaning nobody looked.
        payload["fenced"] = sorted({str(n) for n in fenced if n})
    if suite is not None:
        # `B1368` (fx9-suite). **What this turn did NOT offer, and why.** The
        # three keys above say what the model was shown; none of them could say
        # whether that was everything the person's privileges allow. A turn
        # offering eleven of seventy-four and a turn offering seventy-four of
        # seventy-four looked identical here, so "the model said it had no such
        # tool" was unanswerable from the record. Names, not hashes: a withheld
        # tool has no schema in this request to fingerprint.
        payload["suite"] = {
            "offered": int(suite.get("offered") or 0),
            "candidates": int(suite.get("candidates") or 0),
            "withheld": sorted({str(n) for n in (suite.get("withheld") or []) if n}),
            # `B1353` (agent:`fx11-order`). **The two are different facts and
            # the field names say which.** `withheld` is what this route held
            # back from the tools the turn could call; `capped_after_plan` is
            # what the turn's own cap withheld *after* the suite was planned —
            # a `pantheon-qwen3` general-no-tool turn is planned against a cap
            # of 2 and answered against one of 85. Folding the second into the
            # first is how `candidates: 81, withheld: 81` came to be stored for
            # a turn on which the person could call two tools (`Law 10`). Empty
            # on every turn where nothing writes to the cap across the planner.
            "capped_after_plan": sorted(
                {str(n) for n in (suite.get("capped_after_plan") or []) if n}),
            # `B1396`. **`offered` is the route's selection; `prompt_listed` is
            # what the prompt and the request carried**, which adds the loop's
            # primitives and, on an admin-intent turn, the management
            # force-include — the number the prompt's *"You have N of your M
            # tools"* states. Both are true and they differ by design (19
            # against 5 on an admin's notes turn); one key for each, so neither
            # is read as the other (`Law 10`). `0` on a receipt written before
            # the key existed.
            "prompt_listed": int(suite.get("prompt_listed") or 0),
            "reason": str(suite.get("reason") or ""),
            "room_tokens": int(suite.get("room_tokens") or 0),
            "cost_tokens": int(suite.get("cost_tokens") or 0),
            "window": int(suite.get("window") or 0),
            "window_known": bool(suite.get("window_known")),
            # `B1369`. Which of the two things `window_known` used to mean —
            # `reported`, `known_table` or `fallback`. Empty on a receipt
            # written before the basis existed, which is a different statement
            # from `fallback` and deliberately not folded into it.
            "basis": str(suite.get("basis") or ""),
            "over_room": bool(suite.get("over_room")),
        }
    if skills is not None:
        payload["skills"] = [
            {"name": str(s.get("name") or "")[:200],
             "confidence": s.get("confidence"),
             "source": s.get("source")}
            for s in skills if isinstance(s, dict)
        ]
    if not payload:
        return False
    return record_event("run_config", session_id=session_id, owner=owner,
                        detail=payload)


def recent_runs(limit: int = 30) -> Dict[str, Any]:
    """The newest runs a receipt exists for — what an eval case is made of (`B490`).

    A case is a `run_id` (`src/evals.py`), and nothing on any page showed one,
    so building a suite meant reading the database for ids. This is the list the
    Evals panel picks from: one row per run, newest first, with what a person
    recognises it by — when, which chat (its name), which model — and never its
    content, which the events table does not hold (`P4-25`).
    """
    out: Dict[str, Any] = {"runs": [], "error": None}
    try:
        limit = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        limit = 30
    try:
        from core.database import SessionLocal, Event, Session as ChatSession

        db = SessionLocal()
        try:
            rows = (db.query(Event.run_id, Event.ts, Event.session_id, Event.owner)
                      .filter(Event.kind == "run_config", Event.run_id.isnot(None))
                      .order_by(Event.ts.desc(), Event.id.desc()).limit(limit).all())
            ids = [r[0] for r in rows]
            models = dict(db.query(Event.run_id, Event.model)
                            .filter(Event.kind == "llm_round", Event.run_id.in_(ids),
                                    Event.model.isnot(None)).all()) if ids else {}
            sids = {r[2] for r in rows if r[2]}
            names = dict(db.query(ChatSession.id, ChatSession.name)
                           .filter(ChatSession.id.in_(sids)).all()) if sids else {}
        finally:
            db.close()
    except Exception as e:
        out["error"] = f"Recent runs could not be read: {type(e).__name__}: {e}"
        return out
    seen = set()
    for run_id, ts, sid, owner in rows:
        if run_id in seen:
            continue
        seen.add(run_id)
        out["runs"].append({"run_id": run_id, "ts": ts.isoformat() + "Z" if ts else None,
                            "chat": names.get(sid) or "", "model": models.get(run_id) or "",
                            "owner": owner or ""})
    return out


def _tool_fingerprints(tools: Iterable[Any]) -> List[Dict[str, str]]:
    """`[{name, sha}]` for the schemas as sent. Order-independent per tool."""
    import hashlib
    out: List[Dict[str, str]] = []
    for tool in tools or []:
        try:
            spec = tool if isinstance(tool, dict) else {"name": str(tool)}
            fn = spec.get("function") if isinstance(spec.get("function"), dict) else spec
            name = str(fn.get("name") or spec.get("name") or "?")[:200]
            blob = json.dumps(spec, sort_keys=True, default=str)
            out.append({"name": name,
                        "sha": hashlib.sha256(blob.encode()).hexdigest()[:16]})
        except Exception:
            continue
    out.sort(key=lambda d: d["name"])
    return out


def receipt(run_id: str) -> Dict[str, Any]:
    """Everything one turn did, assembled from the rows it already wrote.

    Not a new store (`Law 14`): a receipt is a range scan on `run_id`. The
    config row carries what `P4-25` had to add; the rounds, tool calls,
    retrievals and approvals were already being written by `P14-01`/`P14-02`.
    """
    out: Dict[str, Any] = {"run_id": run_id, "config": None, "rounds": [],
                           "tools": [], "retrievals": [], "approvals": [],
                           "replays": [], "totals": {}}
    if not run_id:
        out["error"] = "no run_id"
        return out
    try:
        from core.database import SessionLocal, Event
        db = SessionLocal()
        try:
            rows = (db.query(Event).filter(Event.run_id == run_id)
                      .order_by(Event.ts.asc(), Event.id.asc()).all())
            for e in rows:
                detail = None
                if e.detail:
                    try:
                        detail = json.loads(e.detail)
                    except Exception:
                        detail = {"raw": e.detail}
                item = {"ts": e.ts.isoformat() if e.ts else None,
                        "name": e.name, "outcome": e.outcome,
                        "duration_ms": e.duration_ms, "detail": detail}
                if e.kind == "run_config":
                    # `P17-12`. **Merged, not replaced**, and this was a real
                    # loss. A run writes its config from more than one place —
                    # sampling and schemas from `stream_llm`, skills and the
                    # fenced list from the prompt builder — because each is
                    # resolved somewhere different. Assigning meant the last row
                    # won and every field only the earlier rows carried
                    # vanished from the receipt: a turn that injected skills
                    # *and* sent schemas could show one or the other, never
                    # both, depending purely on which wrote last.
                    #
                    # Later keys still win, so `P17-08`'s supersede — a second
                    # row carrying a tool list the first did not have —
                    # continues to work, and now without taking the first row's
                    # other fields down with it.
                    if isinstance(detail, dict):
                        out["config"] = {**(out["config"] or {}), **detail}
                    elif detail is not None:
                        out["config"] = detail
                elif e.kind == "llm_round":
                    out["rounds"].append({**item, "model": e.model,
                                          "endpoint": e.endpoint,
                                          "input_tokens": e.input_tokens,
                                          "output_tokens": e.output_tokens})
                elif e.kind == "tool_call":
                    out["tools"].append(item)
                elif e.kind == "retrieval":
                    out["retrievals"].append(item)
                elif e.kind == "approval":
                    out["approvals"].append(item)
                elif e.kind == "tool_interrupted":
                    # `B2500`. A step a stop cut off, closed at the next start.
                    out.setdefault("interrupted", []).append(item)
                elif e.kind == "replay":
                    # `P4-26` writes these and `P4-28` reads them: without this
                    # branch the link back to the original run was recorded and
                    # then dropped on the way out — stored, and unreadable
                    # through the only API that reads receipts.
                    out["replays"].append(item)
                if e.session_id and not out.get("session_id"):
                    out["session_id"] = e.session_id
                if e.owner and not out.get("owner"):
                    out["owner"] = e.owner
            out["totals"] = {
                "rounds": len(out["rounds"]),
                "input_tokens": sum(r.get("input_tokens") or 0 for r in out["rounds"]),
                "output_tokens": sum(r.get("output_tokens") or 0 for r in out["rounds"]),
                "tool_calls": len(out["tools"]),
                "tool_failures": sum(1 for x in out["tools"]
                                     if (x.get("outcome") or "ok") != "ok"),
                "approvals": len(out["approvals"]),
            }
        finally:
            db.close()
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    return out


# ── `B2414`. The label audit ────────────────────────────────────────────────
#
# Every open, send, export, label change, key rotation and admin wipe touching
# a labeled chat is one row of kind `label_audit` in this same table (plan
# decision 7): no second store. Each row's detail carries the chat's full
# label set, the action, who did it, how long the row is kept
# (`retain_days`, the longest audit retention of its labels: six years by
# default) and two hashes: `prev_hash`, the previous audit row's hash, and
# `row_hash`, SHA-256 over this row's own fields and `prev_hash`. Editing or
# deleting a row in the middle breaks the chain where it happened, and
# `verify_label_audit` says where. No message text is ever written here:
# detail keys that could carry it are dropped.

LABEL_AUDIT_KIND = "label_audit"
LABEL_AUDIT_ACTIONS = (
    "create", "open", "send", "reply", "export", "share", "delete",
    "label_raise", "label_lower", "compartment_move", "disclosure_ack",
    "cloud_send", "local_only_refused", "retention_purge", "retention_conflict",
    "admin_wipe", "key_rotate", "key_missing", "key_restored", "backup",
    "restore_check", "apollo_read", "apollo_write", "audit_export",
    "catalog_change", "recovery_copy", "recovery_confirm", "quarantine_delete",
)
_TEXTISH = ("content", "text", "message", "body", "prompt", "reply", "title",
            "name", "summary", "query")


def _audit_retention_for(labels: List[str]) -> int:
    try:
        from core.database import SessionLocal
        from src.label_policy import effective_policy, rows_for, DEFAULT_AUDIT_DAYS
        db = SessionLocal()
        try:
            rows = rows_for(db, labels)
            return effective_policy(rows).audit_retention_days if rows else DEFAULT_AUDIT_DAYS
        finally:
            db.close()
    except Exception:
        return 2190


def _label_audit_value(value: Any, depth: int = 0) -> Any:
    """A detail value the label audit may keep: numbers, flags, short strings,
    and small lists or maps of those. Anything else is dropped as `None`."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:200]
    if depth < 2 and isinstance(value, (list, tuple, set)):
        return [_label_audit_value(v, depth + 1) for v in list(value)[:50]]
    if depth < 2 and isinstance(value, dict):
        return {str(k)[:80]: _label_audit_value(v, depth + 1)
                for k, v in list(value.items())[:50]
                if not _label_audit_key_dropped(str(k))}
    return None


def _label_audit_key_dropped(key: str) -> bool:
    low = key.lower()
    return any(w in low for w in _SECRETISH) or any(w in low for w in _TEXTISH)


def _label_audit_detail(detail: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`detail` for a hash-chained label row. Its own cleaner, not
    `_audit_detail`: a credential-shaped or text-shaped key is dropped outright
    rather than kept as `[redacted]`, so nothing that held a secret or a message
    ever reaches the row or its hash (`B2411`)."""
    if not isinstance(detail, dict):
        return {}
    return {str(k)[:80]: _label_audit_value(v) for k, v in detail.items()
            if not _label_audit_key_dropped(str(k))}


def record_label_audit(action: str, *, owner: Optional[str] = None,
                       session_id: Optional[str] = None,
                       labels: Optional[Iterable[str]] = None,
                       actor: Optional[str] = None,
                       detail: Optional[Dict[str, Any]] = None,
                       retain_days: Optional[int] = None) -> bool:
    """Write one hash-chained `label_audit` row. Never raises; returns
    whether it was written. *detail* is cleaned of anything credential- or
    text-shaped, so a caller cannot put a message in the audit by mistake."""
    try:
        from src import audit_chain, audit_context
        label_list = sorted({str(x) for x in (labels or []) if x})
        audit_chain.append(
            LABEL_AUDIT_KIND,
            {"action": str(action), "labels": label_list, "actor": actor or (owner or "system"),
             "retain_days": int(retain_days or _audit_retention_for(label_list)),
             "detail": _label_audit_detail(detail)},
            name=_safe_label(action), owner=owner, session_id=session_id)
        audit_context.mark_recorded()
        return True
    except Exception as e:
        logger.warning("label audit not recorded: %s", type(e).__name__)
        return False


def _audit_row(ev) -> Dict[str, Any]:
    try:
        d = json.loads(ev.detail or "{}")
    except (TypeError, ValueError):
        d = {}
    return {"id": ev.id, "ts": ev.ts.isoformat() + "Z" if ev.ts else None,
            "owner": ev.owner, "session_id": ev.session_id,
            "action": d.get("action") or ev.name, "labels": d.get("labels") or [],
            "actor": d.get("actor"), "detail": d.get("detail") or {},
            "retain_days": d.get("retain_days"),
            "prev_hash": d.get("prev_hash"), "row_hash": d.get("row_hash")}


def label_audit_rows(*, limit: int = 200, owner: Optional[str] = None,
                     action: Optional[str] = None, label: Optional[str] = None,
                     session_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The newest label audit rows, filtered, for the admin viewer."""
    from core.database import SessionLocal, Event
    db = SessionLocal()
    try:
        q = db.query(Event).filter(Event.kind == LABEL_AUDIT_KIND)
        if owner:
            q = q.filter(Event.owner == owner)
        if action:
            q = q.filter(Event.name == action)
        if session_id:
            q = q.filter(Event.session_id == session_id)
        rows = [_audit_row(e) for e in q.order_by(Event.id.desc())
                .limit(max(1, min(int(limit), 5000))).all()]
    finally:
        db.close()
    if label:
        rows = [r for r in rows if label in r["labels"]]
    return rows


def verify_label_audit() -> Dict[str, Any]:
    """Walk the whole chain, oldest first (`audit_chain.verify`). A row whose
    hash does not match its fields, or whose `prev_hash` is not the row before
    it, is where the chain breaks."""
    from src import audit_chain
    return audit_chain.brief(LABEL_AUDIT_KIND)


def label_audit_head() -> Dict[str, Any]:
    """`B2427`. The newest label audit row's id and hash: the chain's head,
    which each compartment and each compartment backup keeps a copy of."""
    from core.database import SessionLocal, Event
    db = SessionLocal()
    try:
        ev = (db.query(Event).filter(Event.kind == LABEL_AUDIT_KIND)
              .order_by(Event.id.desc()).first())
        if ev is None:
            return {"id": None, "row_hash": None}
        try:
            row_hash = json.loads(ev.detail or "{}").get("row_hash")
        except (TypeError, ValueError):
            row_hash = None
        return {"id": ev.id, "row_hash": row_hash}
    finally:
        db.close()


def label_audit_contains(row_hash: str) -> bool:
    """`B2427`. Whether a row with *row_hash* is still in the label audit: a
    head copied out earlier that is gone means the audit was rewritten (or
    pruned past it, which the retention window rules out for a recent one)."""
    from core.database import SessionLocal, Event
    if not row_hash:
        return False
    db = SessionLocal()
    try:
        needle = f'"row_hash": "{row_hash}"'
        return db.query(Event.id).filter(Event.kind == LABEL_AUDIT_KIND,
                                          Event.detail.contains(needle)).first() is not None
    finally:
        db.close()


def prune_label_audit(*, budget_seconds: float = _PRUNE_BUDGET_SECONDS,
                      batch_rows: int = _PRUNE_BATCH_ROWS) -> int:
    """Delete label audit rows past their own `retain_days`. Rows are only
    looked at once they are older than the shortest window any label has, so
    a young audit costs nothing to keep.

    `B2745`. A row is taken out only at the oldest end of the chain; one whose
    window ended behind a row kept longer is blanked in place instead
    (`audit_chain.expire_label_rows`), so a short label beside a long one no
    longer reads as tampering. A row no audit destination has yet waits."""
    removed = 0
    try:
        from core.database import SessionLocal, Event, SensitivityLabel, utcnow_naive
        from src import audit_chain
        from src.audit_forward import sent_floor
        db = SessionLocal()
        try:
            from sqlalchemy import func
            sent = sent_floor(LABEL_AUDIT_KIND)
            floor = db.query(func.min(SensitivityLabel.audit_retention_days)).scalar() or 2190
            now = utcnow_naive()
            started = time.monotonic()
            last_id = 0
            while True:
                q = (db.query(Event.id, Event.ts, Event.detail)
                     .filter(Event.kind == LABEL_AUDIT_KIND, Event.id > last_id,
                             Event.ts < now - timedelta(days=int(floor))))
                if sent is not None:
                    q = q.filter(Event.id <= sent)
                rows = q.order_by(Event.id.asc()).limit(max(1, batch_rows)).all()
                if not rows:
                    break
                doomed = []
                for rid, ts, raw in rows:
                    last_id = rid
                    try:
                        kept = json.loads(raw or "{}")
                        keep = int(kept.get("retain_days") or 2190)
                    except (TypeError, ValueError, AttributeError):
                        keep = 2190
                    if ts < now - timedelta(days=keep):
                        doomed.append(rid)
                if doomed:
                    with audit_chain.writing(db, LABEL_AUDIT_KIND):
                        removed += audit_chain.expire_label_rows(db, doomed)
                        db.commit()
                if budget_seconds and (time.monotonic() - started) >= budget_seconds:
                    break
        finally:
            db.close()
    except Exception as e:
        logger.debug("label audit prune skipped: %s: %s", type(e).__name__, e)
    return removed


# ── `B2553`. The access audit ───────────────────────────────────────────────
#
# Team collaboration plan, control C33: who could reach whose work, and who
# changed that. Phase 2 starts it with groups: every group made, renamed,
# archived or restored, every person added, removed, leaving or given a new
# role is one row of kind `access_audit` in this same table, hash-chained like
# the label audit (`prev_hash`, `row_hash`) so a row changed or taken out in
# the middle shows where. Each row names the actor and the person it was done
# to by name and by account id, since a name can change. Kept six years, like
# the label audit's default; the general retention window never reaches it.
# The row's `owner` column stays empty on purpose: erasing an account erases
# what is filed under its name, and a record of who changed access is kept
# through that, as an audit log may be (GDPR Art. 17(3)(b)). `B2554` adds the
# grants: every share given, changed, given an end date or taken back.

ACCESS_AUDIT_KIND = "access_audit"
ACCESS_AUDIT_ACTIONS = (
    "group_create", "group_rename", "group_archive", "group_restore",
    "group_join", "group_leave", "group_remove", "group_role",
    "grant", "grant_role", "grant_expiry", "revoke",  # `B2554`
    "group_budget",  # `B2556`: an admin set or cleared a group's monthly budget
    "goal_handed", "goal_taken_back",  # `B2567`: a group space's goal handed to a member, or back
    "library_proposed", "library_approved", "library_declined", "library_removed",  # `B2568`: a group's library
    # `B2570`: a workstation's pair view, and an admin watching someone's screen
    "pair_invite", "pair_join", "pair_decline", "pair_control", "pair_end", "admin_watch",
)
ACCESS_AUDIT_DAYS = 2190
_ACCESS_FIELDS = ("action", "actor", "actor_id", "subject", "subject_id",
                  "group_id", "group", "detail")


def record_access_audit(action: str, *, actor: Optional[str], actor_id: Optional[str] = None,
                        subject: Optional[str] = None, subject_id: Optional[str] = None,
                        group_id: Optional[str] = None, group: Optional[str] = None,
                        detail: Optional[Dict[str, Any]] = None) -> bool:
    """Write one hash-chained `access_audit` row. Never raises; returns
    whether it was written. *detail* is cleaned like the label audit's."""
    try:
        from src import audit_chain, audit_context
        audit_chain.append(
            ACCESS_AUDIT_KIND,
            {"action": str(action), "actor": actor or "system", "actor_id": actor_id,
             "subject": subject, "subject_id": subject_id, "group_id": group_id,
             "group": (group or "")[:80] or None, "detail": _label_audit_detail(detail),
             "retain_days": ACCESS_AUDIT_DAYS},
            name=_safe_label(action))
        audit_context.mark_recorded()
        return True
    except Exception as e:
        logger.warning("access audit not recorded: %s", type(e).__name__)
        return False


def access_audit_rows(*, limit: int = 200, group_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """The newest access audit rows, optionally for one group."""
    from core.database import SessionLocal, Event
    db = SessionLocal()
    try:
        q = db.query(Event).filter(Event.kind == ACCESS_AUDIT_KIND)
        if group_id:
            q = q.filter(Event.detail.contains(f'"group_id": "{group_id}"'))
        out = []
        for ev in q.order_by(Event.id.desc()).limit(max(1, min(int(limit), 5000))).all():
            try:
                d = json.loads(ev.detail or "{}")
            except (TypeError, ValueError):
                d = {}
            out.append({"id": ev.id, "ts": ev.ts.isoformat() + "Z" if ev.ts else None,
                        **{k: d.get(k) for k in _ACCESS_FIELDS},
                        "row_hash": d.get("row_hash")})
        return out
    finally:
        db.close()


def verify_access_audit() -> Dict[str, Any]:
    """Walk the access audit oldest first; where a row's hash or link to the
    row before it doesn't hold is where it was changed."""
    from src import audit_chain
    return audit_chain.brief(ACCESS_AUDIT_KIND)


def _prune_chain(kind: str, days: int) -> int:
    """Delete `kind`'s rows older than `days`, from the oldest end only."""
    try:
        from core.database import SessionLocal, Event, utcnow_naive
        from src import audit_chain
        db = SessionLocal()
        try:
            n = (db.query(Event)
                 .filter(audit_chain.prunable(db, kind, utcnow_naive() - timedelta(days=days)))
                 .delete(synchronize_session=False))
            db.commit()
            return int(n or 0)
        finally:
            db.close()
    except Exception as e:
        logger.debug("%s prune skipped: %s: %s", kind, type(e).__name__, e)
        return 0


def prune_access_audit() -> int:
    """Delete access audit rows older than their six years."""
    return _prune_chain(ACCESS_AUDIT_KIND, ACCESS_AUDIT_DAYS)


# ── `B2745`, `B2746`. The admin audit ───────────────────────────────────────
#
# What an admin, or whoever an admin let run the instance, changed: one row of
# kind `admin_audit` for every request that changes something and stood behind
# an admin gate, let through or refused, one for every settings save naming the
# keys that changed, and one for every admin tool the assistant ran. The first
# is written by the request path itself (`src/audit_middleware.py`), so a route
# added tomorrow is covered by standing behind `require_admin`, not by someone
# remembering this file. A handler that records its own row (an account made, a
# share ended) is not recorded twice.
#
# Hash-chained and kept six years like the access audit. The `owner` column is
# empty for the same reason: a record of what an admin changed outlives the
# account. Never a request's body and never a secret's value.

ADMIN_AUDIT_KIND = "admin_audit"
ADMIN_AUDIT_DAYS = 2190


def record_admin_audit(action: str, *, actor: Optional[str], subject: Optional[str] = None,
                       outcome: str = "ok", via: Optional[str] = None,
                       detail: Optional[Dict[str, Any]] = None) -> bool:
    """Write one hash-chained `admin_audit` row. Never raises; returns whether
    it was written. *outcome* is `ok`, `refused` or `error`; *via* is
    `browser`, `token`, `assistant` or `system`. *detail* is cleaned like the
    label audit's: a credential- or text-shaped key is dropped."""
    try:
        from src import audit_chain
        audit_chain.append(
            ADMIN_AUDIT_KIND,
            {"action": str(action)[:200], "actor": (str(actor)[:200] if actor else "system"),
             "subject": str(subject)[:200] if subject else None, "outcome": outcome,
             "via": via, "detail": _label_audit_detail(detail), "retain_days": ADMIN_AUDIT_DAYS},
            name=_safe_label(action), outcome=outcome)
        return True
    except Exception as e:  # noqa: BLE001 — said, never raised into what it records
        logger.warning("admin audit not recorded: %s", type(e).__name__)
        return False


def prune_admin_audit() -> int:
    """Delete admin audit rows older than their six years."""
    return _prune_chain(ADMIN_AUDIT_KIND, ADMIN_AUDIT_DAYS)


# ── `B2747`. All four trails, read as one ───────────────────────────────────

def names_in(kind: str, ev, d: Dict[str, Any]) -> Dict[str, Any]:
    """Who, whom and the detail of a row of any audit kind, in one shape."""
    from src import audit_chain
    if "erased" in d:
        return {"actor": None, "subject": None, "detail": {"erased": d["erased"]}}
    if kind == AUTH_EVENT_KIND:
        detail = audit_chain.recorded(d)
        subject = detail.pop("subject", None)
        return {"actor": audit_chain.hashed_owner(ev.owner, d), "subject": subject, "detail": detail}
    detail = dict(d.get("detail") or {})
    if kind == ACCESS_AUDIT_KIND and d.get("group"):
        detail["group"] = d["group"]
    if kind == LABEL_AUDIT_KIND:
        if d.get("labels"):
            detail["labels"] = d["labels"]
        if ev.session_id:
            detail["chat"] = ev.session_id
        subject = audit_chain.hashed_owner(ev.owner, d)
        return {"actor": d.get("actor"), "subject": subject if subject != d.get("actor") else None,
                "detail": detail}
    if d.get("via"):
        detail["via"] = d["via"]
    return {"actor": d.get("actor"), "subject": d.get("subject"), "detail": detail}


def audit_trail(*, kinds: Optional[Iterable[str]] = None, outcome: str = "all",
                party: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    """The newest rows of the audit trails together, for the admin's Audit
    trail page and its CSV. `party` matches who acted or whom it was done to."""
    from core.database import SessionLocal, Event
    from src import audit_chain
    wanted = [k for k in (kinds or audit_chain.KINDS) if k in audit_chain.KINDS]
    limit = max(1, min(int(limit), 100_000))
    who = (party or "").strip().lower()
    out: List[Dict[str, Any]] = []
    db = SessionLocal()
    try:
        q = db.query(Event).filter(Event.kind.in_(wanted))
        if outcome == "failures":
            q = q.filter(Event.outcome != "ok")
        q = q.order_by(Event.id.desc())
        for ev in q.limit(max(limit, 100_000) if who else limit).yield_per(1000):
            try:
                d = json.loads(ev.detail or "{}")
            except (TypeError, ValueError):
                d = {}
            row = {"id": ev.id, "ts": ev.ts.isoformat() + "Z" if ev.ts else None, "kind": ev.kind,
                   "action": ev.name or "", "outcome": ev.outcome or "ok", **names_in(ev.kind, ev, d),
                   "row_hash": d.get("row_hash")}
            if who and who not in (str(row["actor"] or "").lower(), str(row["subject"] or "").lower()):
                continue
            out.append(row)
            if len(out) >= limit:
                break
    finally:
        db.close()
    return out
