# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2681`–`B2684`. Autopilot: a window in which Apollo runs a host's
playbooks without asking (phase H8 of the host-access plan).

The owner, 2026-12-19: *"and can even be selected into an "Autopilot mode"
where it automatically acts because the user is, say, on vacation etc.."*;
his go, 2026-12-22: *"Knock them out"*. The plan he approved, as built:

  * **A window over a set of hosts:** start, end (at most 14 days), and which
    hosts. It ends itself. It is never install-wide, never a default, and a
    host added later is not in it.
  * **Playbooks, not shell.** Under a window Apollo may only `play` a
    playbook that removes nothing (`host_playbooks`); a model-written `fix`,
    or a playbook that removes things, waits for its card as always.
  * **Limits:** one change in flight per host, at most 3 an hour per host,
    and one host per run (an incident is fixed on one host, checked, then
    the next run may take the next).
  * **Verify or stop:** a step that fails, a check that fails, or a host that
    refuses (its hold file, its guard) stops Autopilot on that host and pages
    the person; two failed fixes on a host in a window do the same. It stays
    stopped there until someone turns it back on.
  * **Who:** a person holding `can_auto_approve` and `can_autopilot_hosts`,
    for hosts they may fix, after accepting a warning that names what it
    lifts (`D-2026-10-30-01`'s pattern: an `AutoApproveAcceptance` row with
    `subject = "autopilot"`). On a group's host, the group's owner. Never a
    bearer token. **Off:** anyone who may fix a host in it, or an admin
    (every window at once); turning off never asks.
  * **Record:** each action is a row here and in the hash-chained access
    audit (approved by Autopilot, its window and playbook named), a notice to
    the person (and the backup they named), and a daily digest.
  * **One copy acts:** only the copy of Pantheon holding the `duties` lease.

When a limit is reached, Autopilot does not refuse the fix: it steps aside,
and the fix is asked as a card, as it would be without a window.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PRIVILEGE = "can_autopilot_hosts"
SUBJECT = "autopilot"
MAX_DAYS = 14
PER_HOUR = 3
FAILURES_HALT = 2
TICK_SECONDS = 300
DIGEST_HOURS = 24

WARNING = (
    "Autopilot runs this window's hosts' playbooks without asking you, until it ends. Apollo will "
    "pick a playbook and its settings from what it reads in alerts and on the hosts, which is "
    "outside content, and run it as root where the playbook says so. It never runs a playbook "
    "that removes things, or commands it wrote itself, and it stops on a host after a failed check "
    "or two failed fixes. You are told of every change. Anyone who may fix these hosts, or an "
    "admin, can turn it off at any time, and so can a host's hold file."
)


class AutopilotRefused(ValueError):
    """A sentence: why a window cannot be opened or changed."""

    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def warning() -> Dict[str, str]:
    from src.approval_mode import warning_id
    return {"text": WARNING, "id": warning_id(WARNING)}


def _now() -> datetime:
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


def _db():
    from core.database import SessionLocal
    return SessionLocal()


def _json(raw: Any, default: Any) -> Any:
    try:
        value = json.loads(raw or "null")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _view(row) -> Dict[str, Any]:
    now = _now()
    return {"id": row.id, "created_by": row.created_by, "host_ids": _json(row.host_ids, []),
            "starts_at": row.starts_at.isoformat() + "Z", "ends_at": row.ends_at.isoformat() + "Z",
            "backup": row.backup or "", "state": _json(row.state, {}),
            "ended_at": row.ended_at.isoformat() + "Z" if row.ended_at else None,
            "ended_by": row.ended_by or "", "end_reason": row.end_reason or "",
            "open": row.ended_at is None and row.starts_at <= now < row.ends_at}


# ── who ──────────────────────────────────────────────────────────────────────

def may_turn_on(user: Optional[str]) -> bool:
    """Both privileges: Auto's (`can_auto_approve`) and this one."""
    from src import hosts as H
    from src.approval_mode import may_use_auto
    return bool(user) and may_use_auto(user) and H.may_use(user, PRIVILEGE)


def _may_cover(host: Dict[str, Any], user: str, *, admin: bool) -> bool:
    from src import hosts as H
    if host.get("local"):
        return False
    if host.get("group_id"):
        return H.runs_group(host["group_id"], user, admin=admin) and H.may_change(host, user, admin=admin)
    return H.may_change(host, user, admin=admin)


# ── windows ──────────────────────────────────────────────────────────────────

def open_window(user: str, host_ids: Any, *, hours: Any, accepted_warning: Any, admin: bool,
                backup: Any = None, delegated: bool = False) -> Dict[str, Any]:
    """Open a window, recording the acceptance first. `AutopilotRefused`
    says why not."""
    from core.database import HostAutopilotWindow, record_auto_approve_acceptance
    from src import hosts as H
    from src.approval_mode import AutoRefused, check_acceptance
    if delegated:
        raise AutopilotRefused("Autopilot is turned on by a signed-in person, not a token.", 403)
    if not may_turn_on(user):
        raise AutopilotRefused("Turning Autopilot on needs both “Auto-approve” and “Autopilot hosts” in "
                               "Settings → Users.", 403)
    try:
        check_acceptance(accepted_warning, warning())
    except AutoRefused as no:
        raise AutopilotRefused(no.sentence, no.status) from None
    try:
        hours = float(hours)
    except (TypeError, ValueError):
        raise AutopilotRefused("Say how long, in hours.") from None
    if not 0 < hours <= MAX_DAYS * 24:
        raise AutopilotRefused(f"A window is at most {MAX_DAYS} days; turn it on again for longer.")
    ids = [str(h) for h in (host_ids or []) if str(h or "").strip()] if isinstance(host_ids, list) else []
    if not ids:
        raise AutopilotRefused("Pick the hosts it covers.")
    for hid in ids:
        host = H.load(hid)
        if host is None:
            raise AutopilotRefused("A host it was to cover is not here any more.")
        if not _may_cover(host, user, admin=admin):
            raise AutopilotRefused(f"You may not turn Autopilot on for “{host['name']}”: its owner may, "
                                   "and on a group's host its group's owner.", 403)
    who = str(backup or "").strip() or None
    if who and not H.may_use(who, H.PRIVILEGE):
        raise AutopilotRefused(f"“{who}” cannot reach hosts, so cannot be the backup.")
    now = _now()
    row = HostAutopilotWindow(id=uuid.uuid4().hex, created_by=user, host_ids=json.dumps(ids),
                              starts_at=now, ends_at=now + timedelta(hours=hours), backup=who,
                              state="{}", created_at=now)
    text = warning()
    try:
        record_auto_approve_acceptance(SUBJECT, row.id, user, text["id"], text["text"])
    except Exception as exc:  # noqa: BLE001 — never on with nothing on record
        logger.warning("could not record the Autopilot acceptance: %s", exc)
        raise AutopilotRefused("That did not save. Try again.", 500) from None
    db = _db()
    try:
        db.add(row)
        db.commit()
        db.refresh(row)
        view = _view(row)
    finally:
        db.close()
    _audit("autopilot_on", user, view, detail={"hosts": [H.load(h)["name"] for h in ids if H.load(h)],
                                                "ends_at": view["ends_at"], "backup": who})
    return view


def _row(db, window_id: str):
    from core.database import HostAutopilotWindow
    return db.query(HostAutopilotWindow).filter(HostAutopilotWindow.id == str(window_id or "")).first()


def may_turn_off(view: Dict[str, Any], user: Optional[str], *, admin: bool) -> bool:
    """Its maker, anyone who may fix a host in it, or an admin."""
    if admin or (user and view["created_by"].lower() == str(user).lower()):
        return True
    from src import hosts as H
    for hid in view["host_ids"]:
        host = H.load(hid)
        if host and H.may_change(host, user, admin=False):
            return True
    return False


def end_window(window_id: str, user: str, *, admin: bool, reason: str = "turned off") -> Dict[str, Any]:
    """Turn a window off. Never asks; refused only to someone with no say."""
    from core.database import withdraw_auto_approve_acceptance
    db = _db()
    try:
        row = _row(db, window_id)
        if row is None:
            raise AutopilotRefused("That Autopilot window is not here.", 404)
        view = _view(row)
        if not may_turn_off(view, user, admin=admin):
            raise AutopilotRefused("That Autopilot window is not here.", 404)
        if row.ended_at is None:
            row.ended_at, row.ended_by, row.end_reason = _now(), user, reason
            db.commit()
        view = _view(row)
    finally:
        db.close()
    try:
        withdraw_auto_approve_acceptance(SUBJECT, view["id"])
    except Exception:  # noqa: BLE001 — the window is off either way
        logger.warning("could not withdraw the Autopilot acceptance of %s", view["id"])
    _audit("autopilot_off", user, view, detail={"reason": reason})
    return view


def end_all(user: str) -> int:
    """The admin's switch: every open window off."""
    from core.database import HostAutopilotWindow
    db = _db()
    try:
        ids = [r.id for r in db.query(HostAutopilotWindow).filter(HostAutopilotWindow.ended_at.is_(None)).all()]
    finally:
        db.close()
    for wid in ids:
        end_window(wid, user, admin=True, reason="every window turned off by an admin")
    return len(ids)


def _change_state(db, window_id: str, change) -> None:
    """Change what a window keeps about its hosts, onto what it says at the
    write: a fix that ends and a person turning a host off write the same
    column at the same moment, and neither may undo the other. Not committed."""
    from core.database import HostAutopilotWindow as W
    for _ in range(20):
        raw = db.query(W.state).filter(W.id == window_id).scalar()
        state = _json(raw, {})
        change(state)
        held = W.state.is_(None) if raw is None else W.state == raw
        if db.query(W).filter(W.id == window_id, held).update({W.state: json.dumps(state)},
                                                              synchronize_session=False):
            return
    raise RuntimeError("the window kept changing under this write")


def set_host(window_id: str, host_id: str, on: bool, user: str, *, admin: bool) -> Dict[str, Any]:
    """Stop Autopilot on one host of a window, or turn it back on there after
    it stopped itself (which needs whoever could turn the window on)."""
    from src import hosts as H
    db = _db()
    try:
        row = _row(db, window_id)
        if row is None:
            raise AutopilotRefused("That Autopilot window is not here.", 404)
        view = _view(row)
        host = H.load(host_id)
        if host is None or host_id not in view["host_ids"]:
            raise AutopilotRefused("That host is not in this window.", 404)
        if on:
            if not (may_turn_on(user) and _may_cover(host, user, admin=admin)):
                raise AutopilotRefused("Turning Autopilot back on for a host needs whoever could turn it "
                                       "on for it.", 403)
        elif not (admin or H.may_change(host, user, admin=False)
                  or view["created_by"].lower() == user.lower()):
            raise AutopilotRefused("That Autopilot window is not here.", 404)

        def change(state):
            if on:
                state[host_id] = {"failures": 0}
            else:
                state[host_id] = dict(state.get(host_id) or {}, halted=f"turned off by {user}")
        _change_state(db, row.id, change)
        db.commit()
        db.refresh(row)
        view = _view(row)
    finally:
        db.close()
    _audit("autopilot_host_on" if on else "autopilot_host_off", user, view, detail={"host": host["name"]})
    return view


def windows_for(user: Optional[str], *, admin: bool, include_ended: bool = True) -> List[Dict[str, Any]]:
    """The windows this person made or may turn off, newest first."""
    from core.database import HostAutopilotWindow
    db = _db()
    try:
        rows = db.query(HostAutopilotWindow).order_by(HostAutopilotWindow.created_at.desc()).limit(200).all()
        views = [_view(r) for r in rows]
    finally:
        db.close()
    out = [v for v in views if (include_ended or v["open"]) and may_turn_off(v, user, admin=admin)]
    return out


def _covering(host_id: str) -> Optional[Dict[str, Any]]:
    """The open window that covers this host and has not stopped on it."""
    from src.approval_mode import acceptance_for
    for view in windows_for(None, admin=True, include_ended=False):
        if host_id not in view["host_ids"] or (view["state"].get(host_id) or {}).get("halted"):
            continue
        # Lifts nothing once its maker lost either privilege, or with no
        # acceptance of the warning as it reads now on record.
        record = acceptance_for(SUBJECT, view["id"], view["created_by"])
        if record is None or record.get("warning_id") != warning()["id"] \
                or not may_turn_on(view["created_by"]):
            continue
        return view
    return None


# ── acting ───────────────────────────────────────────────────────────────────

#: The claim a run's `play` holds while it runs, read by the `host` tool to
#: record it as Autopilot's and to report how it ended.
current_claim: contextvars.ContextVar = contextvars.ContextVar("host_autopilot_claim", default=None)


_claiming = threading.Lock()


def claim(owner: Optional[str], content: Any, *, run_key: Optional[str],
          delegated: bool = False) -> Optional[Dict[str, Any]]:
    """Whether this `play` runs without a card now, and if so a claim on one
    of the host's slots. `None` is "ask as always", never a refusal."""
    try:
        # One at a time: what a claim reads (is a fix running there, how many
        # this hour) has to hold until it is written. Only the leading copy
        # claims, so a lock in this process is the whole of it.
        with _claiming:
            return _claim(owner, content, run_key=run_key, delegated=delegated)
    except Exception:  # noqa: BLE001 — Autopilot that cannot answer steps aside
        logger.exception("Autopilot could not decide; the fix is asked as a card")
        return None


def _claim(owner, content, *, run_key, delegated):
    from core.database import HostAutopilotAction
    from src import hosts as H
    from src import leader
    from src.agent_tools import hosts_tools as HT
    if delegated or not owner:
        return None
    args, problem = HT.parse_args(content)
    if problem or args.get("action") != "play":
        return None
    if not leader.is_leader():
        return None
    from src.tool_execution import _owner_is_admin
    try:
        host = H.pick(args.get("host"), owner, admin=bool(_owner_is_admin(owner)))
    except H.HostError:
        return None
    window = _covering(host["id"]) if host else None
    if window is None or not H.may_change(host, owner, admin=bool(_owner_is_admin(owner))):
        return None
    full, problem = HT.rendered(args, host)
    if problem or full.get("destructive"):
        return None
    now = _now()
    db = _db()
    try:
        recent = (db.query(HostAutopilotAction)
                  .filter(HostAutopilotAction.window_id == window["id"],
                          HostAutopilotAction.started_at >= now - timedelta(hours=1)).all())
        on_host = [a for a in recent if a.host_id == host["id"]]
        if any(a.finished_at is None for a in on_host) or len(on_host) >= PER_HOUR:
            return None
        if run_key:
            mine = (db.query(HostAutopilotAction)
                    .filter(HostAutopilotAction.window_id == window["id"],
                            HostAutopilotAction.run_key == run_key).all())
            if any(a.host_id != host["id"] for a in mine):
                return None
        row = HostAutopilotAction(id=uuid.uuid4().hex, window_id=window["id"], host_id=host["id"],
                                  host_name=host["name"], playbook=full["playbook_id"],
                                  params=json.dumps(full.get("params") or {}), run_key=run_key,
                                  owner=owner, started_at=now)
        db.add(row)
        db.commit()
        return {"action_id": row.id, "window_id": window["id"], "host_id": host["id"],
                "host": host["name"], "playbook": full["playbook_id"], "title": full["title"],
                "created_by": window["created_by"], "backup": window["backup"]}
    finally:
        db.close()


def finish(held: Dict[str, Any], *, outcome: str, why: str = "") -> None:
    """How a claimed play ended: `fixed`, `failed` (a step failed), `refused`
    (the host would not run it) or `unverified` (its check failed). Anything
    but `fixed` stops Autopilot on that host and pages; two failures do too."""
    from core.database import HostAutopilotAction, HostAutopilotWindow
    held["done"] = True
    halted = None
    db = _db()
    try:
        action = db.query(HostAutopilotAction).filter(HostAutopilotAction.id == held["action_id"]).first()
        if action is not None:
            action.finished_at, action.outcome = _now(), outcome
        window = db.query(HostAutopilotWindow).filter(HostAutopilotWindow.id == held["window_id"]).first()

        def change(state):
            nonlocal halted
            entry = dict(state.get(held["host_id"]) or {})
            entry["failures"] = int(entry.get("failures") or 0) + (1 if outcome == "failed" else 0)
            if outcome in ("refused", "unverified") or entry["failures"] >= FAILURES_HALT:
                halted = entry["halted"] = {
                    "refused": "the host refused it", "unverified": "its check did not pass",
                }.get(outcome, f"{entry['failures']} fixes failed")
            state[held["host_id"]] = entry
        if window is not None and outcome not in ("fixed", "not_run"):
            _change_state(db, window.id, change)
        db.commit()
    finally:
        db.close()
    if outcome == "not_run":
        return
    title = f"Autopilot ran {held['title']} on {held['host']}"
    if outcome == "fixed":
        _notify(held, title, "It ran and its check passed. Nothing is needed from you.")
    elif halted:
        _notify(held, f"Autopilot stopped on {held['host']}",
                f"{held['title']}: {halted}. {why}".strip()
                + " It will not act there again until someone turns it back on. The alert's goal "
                  "is waiting for you.", page=True)
    else:
        _notify(held, f"Autopilot's fix on {held['host']} failed",
                f"{held['title']}: {why or 'a step failed'}. One more failure stops it there.", page=True)


# ── telling ──────────────────────────────────────────────────────────────────

def _account(user: Optional[str]) -> Optional[str]:
    from src import hosts as H
    return H._account(user)


def _notify(held: Dict[str, Any], title: str, body: str, *, page: bool = False) -> None:
    """A notice to the window's maker, and on a page to its backup too, in
    their inbox and as a push, with Turn off on it."""
    try:
        from src import notifications as N
        who = [held.get("created_by")] + ([held.get("backup")] if page and held.get("backup") else [])
        ids = [a for a in (_account(w) for w in who if w) if a]
        N.file(ids, kind="autopilot", actor_id=None, title=title, body=body,
               link=f"#/autopilot/{held['window_id']}")
    except Exception:  # noqa: BLE001 — the act stands; the gap is logged
        logger.exception("Autopilot notice not filed: %s", title)


def _audit(action: str, actor: Optional[str], view: Dict[str, Any], *,
           detail: Optional[Dict[str, Any]] = None) -> None:
    try:
        from src.events import record_access_audit
        record_access_audit(action, actor=actor or "autopilot", actor_id=_account(actor),
                            subject="autopilot", subject_id=view.get("id"),
                            detail=dict(detail or {}, window=view.get("id")))
    except Exception:  # noqa: BLE001
        logger.exception("access audit for Autopilot not recorded")


def digest_text(view: Dict[str, Any], since: datetime) -> str:
    from core.database import HostAutopilotAction
    db = _db()
    try:
        rows = (db.query(HostAutopilotAction).filter(HostAutopilotAction.window_id == view["id"],
                                                     HostAutopilotAction.started_at >= since)
                .order_by(HostAutopilotAction.started_at).all())
        acted = [(r.host_name, r.playbook, r.outcome or "running") for r in rows]
    finally:
        db.close()
    stopped = [hid for hid, s in view["state"].items() if s.get("halted")]
    if not acted and not stopped:
        return "Nothing needed fixing in the last day."
    lines = [f"{h}: {p.split('#')[0]} ({o})" for h, p, o in acted]
    if stopped:
        from src import hosts as H
        names = [(H.load(h) or {}).get("name", h) for h in stopped]
        lines.append("Stopped on: " + ", ".join(names))
    return "; ".join(lines)


def tick(now: Optional[datetime] = None) -> Dict[str, int]:
    """End windows whose time is up, and send each open one's daily digest.
    The leader's alone."""
    from core.database import HostAutopilotWindow
    from src import leader
    if not leader.is_leader():
        return {"ended": 0, "digests": 0}
    now = now or _now()
    ended = digests = 0
    db = _db()
    try:
        rows = db.query(HostAutopilotWindow).filter(HostAutopilotWindow.ended_at.is_(None)).all()
        due_end = [r.id for r in rows if r.ends_at <= now]
        due_digest = [r.id for r in rows if r.ends_at > now
                      and (r.digest_at or r.starts_at) <= now - timedelta(hours=DIGEST_HOURS)]
    finally:
        db.close()
    for wid in due_end:
        db = _db()
        try:
            row = _row(db, wid)
            row.ended_at, row.ended_by, row.end_reason = now, "", "its time was up"
            db.commit()
            view = _view(row)
        finally:
            db.close()
        from core.database import withdraw_auto_approve_acceptance
        try:
            withdraw_auto_approve_acceptance(SUBJECT, wid)
        except Exception:  # noqa: BLE001
            logger.warning("could not withdraw the Autopilot acceptance of %s", wid)
        _audit("autopilot_off", None, view, detail={"reason": "its time was up"})
        _notify({"window_id": wid, "created_by": view["created_by"], "backup": view["backup"]},
                "Autopilot has ended", "Its window's time was up. Fixes ask you again. "
                + digest_text(view, now - timedelta(hours=DIGEST_HOURS)))
        ended += 1
    for wid in due_digest:
        db = _db()
        try:
            row = _row(db, wid)
            since = row.digest_at or row.starts_at
            row.digest_at = now
            db.commit()
            view = _view(row)
        finally:
            db.close()
        _notify({"window_id": wid, "created_by": view["created_by"]}, "Autopilot today",
                digest_text(view, since))
        digests += 1
    return {"ended": ended, "digests": digests}


_task: Optional[asyncio.Task] = None


async def _loop() -> None:
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001 — the next tick tries again
            logger.exception("Autopilot tick failed")
        from src.jitter import sleep_jittered
        await sleep_jittered(TICK_SECONDS)


def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(_loop())


async def stop() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass  # the cancel just asked for: the loop has stopped
        _task = None
