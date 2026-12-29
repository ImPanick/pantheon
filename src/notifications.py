# SPDX-License-Identifier: AGPL-3.0-or-later
"""One inbox for each person: mentions, shares, and what comes after them.

`B2555`. Team collaboration plan, phase 4 (the owner, 2026-12-11: *"Team
collaboration is going to be imperative."*). Before this, someone named in a
card comment or given a board had no way to know but to look. A notification
is one row (`core.database.Notification`) filed under its recipient's account
id. It shows in the inbox (the bell, `static/js/inbox.js`), and it is pushed
to the person's own devices (`src/web_push.py`) and, if they asked, mailed to
them through their own mail account, both of which wait while their quiet
hours last.

What decides who hears:

* Nobody hears about their own act.
* A kind the person muted is not filed at all.
* A producer names only people who can open the thing (`src/mentions.py`
  checks that for a mention; a share reaches its own principal), so a
  notification never says more than its reader could already see.

Rows are queued on the producer's session and written when it commits, the
way the access audit is (`src/access.py`), so a refused change leaves no
notification behind. An erasure takes every row filed under the person and
their settings (`forget_account`); the export lists both (`export_for`).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

KINDS = ("mention", "share", "assigned", "comment", "review", "goal", "library", "pair", "autopilot",
         "infra", "vm")
KIND_WORDS = {"mention": "Mentions", "share": "Shares", "assigned": "Cards handed to you",
              "comment": "Comments on cards you watch and on your documents",   # the last two `B2556`; `B2557`
              "review": "Code reviews asked of you, and answers to yours",      # `B2566`
              "goal": "Apollo goals handed to you in a group space",           # `B2567`
              "library": "Offers to your groups' libraries, and what was decided on yours",   # `B2568`
              "pair": "Invitations to watch someone's workstation screen",   # `B2570`
              "autopilot": "What Autopilot did on your hosts, when it stopped, and its daily digest",   # `B2681`
              "infra": "What Apollo put on your infrastructure map from a chat",   # `B2722`
              "vm": "Your VM turned on, off or restarted by an agent"}   # `B2762`
INBOX_MAX = 100
#: Read rows older than this go; unread ones stay until they are read.
KEEP_READ_DAYS = 90
DELIVER_EVERY_SECONDS = 60
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _now() -> datetime:
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


def _auth():
    from core import auth
    return getattr(auth, "_SHARED_AUTH_MANAGER", None)


def _db():
    from core.database import SessionLocal
    return SessionLocal()


def name_of(account_id: Optional[str]) -> Optional[str]:
    manager = _auth()
    try:
        return manager.username_for_id(account_id) if manager and account_id else None
    except Exception:  # noqa: BLE001 — no account, no name
        return None


# ── settings ────────────────────────────────────────────────────────────────

def _settings_row(db, account_id: str):
    from core.database import NotificationSettings
    return db.query(NotificationSettings).filter(NotificationSettings.account_id == account_id).first()


def _public_settings(row) -> Dict[str, Any]:
    muted = []
    if row is not None:
        try:
            muted = [k for k in json.loads(row.muted or "[]") if k in KINDS]
        except ValueError:
            muted = []
    return {
        "push": True if row is None else bool(row.push),
        "mail": False if row is None else bool(row.mail),
        "quiet_from": row.quiet_from if row is not None else None,
        "quiet_to": row.quiet_to if row is not None else None,
        "muted": muted,
        "kinds": [{"kind": k, "label": KIND_WORDS[k]} for k in KINDS],
    }


def settings_for(account_id: Optional[str]) -> Dict[str, Any]:
    if not account_id:
        return _public_settings(None)
    db = _db()
    try:
        return _public_settings(_settings_row(db, account_id))
    finally:
        db.close()


class SettingsRefused(ValueError):
    pass


def _clock(raw: Any, what: str) -> Optional[str]:
    text = str(raw or "").strip()
    if not text:
        return None
    if not _HHMM.match(text):
        raise SettingsRefused(f"{what} is a time like 22:00.")
    return text


def save_settings(account_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Change what was sent and keep the rest."""
    from core.database import NotificationSettings
    db = _db()
    try:
        row = _settings_row(db, account_id)
        if row is None:
            row = NotificationSettings(account_id=account_id, push=True, mail=False, muted="[]")
            db.add(row)
        if "push" in body:
            row.push = bool(body["push"])
        if "mail" in body:
            row.mail = bool(body["mail"])
        if "quiet_from" in body or "quiet_to" in body:
            start = _clock(body.get("quiet_from", row.quiet_from), "The start of quiet hours")
            end = _clock(body.get("quiet_to", row.quiet_to), "The end of quiet hours")
            if bool(start) != bool(end):
                raise SettingsRefused("Quiet hours need a start and an end, or neither.")
            if start and start == end:
                raise SettingsRefused("Quiet hours start and end at different times.")
            row.quiet_from, row.quiet_to = start, end
        if "muted" in body:
            raw = body["muted"] if isinstance(body["muted"], list) else []
            unknown = [k for k in raw if k not in KINDS]
            if unknown:
                raise SettingsRefused("That isn't a kind of notification.")
            row.muted = json.dumps(sorted(set(raw)))
        row.updated_at = _now()
        db.commit()
        return _public_settings(row)
    finally:
        db.close()


def _zone(account_id: str):
    """The person's profile time zone, else UTC."""
    from zoneinfo import ZoneInfo
    name = name_of(account_id)
    tz = ""
    try:
        tz = (_auth().get_profile(name) or {}).get("time_zone") or "" if name else ""
    except Exception:  # noqa: BLE001
        tz = ""
    try:
        return ZoneInfo(tz) if tz else timezone.utc
    except Exception:  # noqa: BLE001 — an unknown zone reads as UTC
        return timezone.utc


def quiet_until(settings: Dict[str, Any], zone, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the person's quiet hours end (naive UTC), if they are in them now;
    else None. A window may run over midnight (22:00 to 07:00)."""
    start, end = settings.get("quiet_from"), settings.get("quiet_to")
    if not start or not end:
        return None
    now = now or _now()
    local = now.replace(tzinfo=timezone.utc).astimezone(zone)
    sh, sm = (int(x) for x in start.split(":"))
    eh, em = (int(x) for x in end.split(":"))
    minute = local.hour * 60 + local.minute
    a, b = sh * 60 + sm, eh * 60 + em
    inside = a <= minute < b if a < b else (minute >= a or minute < b)
    if not inside:
        return None
    ends = local.replace(hour=eh, minute=em, second=0, microsecond=0)
    if ends <= local:
        ends += timedelta(days=1)
    return ends.astimezone(timezone.utc).replace(tzinfo=None)


# ── filing ──────────────────────────────────────────────────────────────────

def _clean(text: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def file(recipients: Iterable[str], *, kind: str, actor_id: Optional[str], title: Any,
         body: Any = "", link: Any = "", subject: Any = "") -> List[str]:
    """Write one row per recipient now, in its own session; returns their ids.
    The actor, and anyone who muted the kind, get none."""
    from core.database import Notification
    if kind not in KINDS:
        raise ValueError(f"unknown notification kind {kind!r}")
    wanted = [r for r in dict.fromkeys(recipients) if r and r != actor_id]
    if not wanted:
        return []
    db = _db()
    made: List[str] = []
    send_now = False
    try:
        now = _now()
        for rid in wanted:
            prefs = _public_settings(_settings_row(db, rid))
            if kind in prefs["muted"]:
                continue
            wait = quiet_until(prefs, _zone(rid), now)
            row = Notification(id=uuid.uuid4().hex, recipient_id=rid, kind=kind, actor_id=actor_id,
                               title=_clean(title, 200), body=_clean(body, 500),
                               link=_clean(link, 500), subject=_clean(subject, 300), created_at=now,
                               deliver_after=wait)
            if not _reachable(rid, prefs):
                row.delivered_at = now      # the inbox is the only place it goes
            elif wait is None:
                send_now = True
            db.add(row)
            made.append(row.id)
        db.commit()
    finally:
        db.close()
    if send_now:
        deliver_soon()
    return made


def _reachable(account_id: str, prefs: Dict[str, Any]) -> bool:
    """Whether a push or a mail could reach this person at all."""
    if prefs["mail"]:
        return True
    if not prefs["push"]:
        return False
    from src import web_push
    name = name_of(account_id)
    return bool(name) and web_push.has_devices(name)


def queue(db, recipients: Iterable[str], **kw: Any) -> None:
    """File on `db`'s commit, drop on its rollback."""
    from sqlalchemy import event
    pending = db.info.setdefault("notifications", [])
    pending.append((list(recipients), kw))
    if db.info.get("notifications_hooked"):
        return
    db.info["notifications_hooked"] = True

    def flush(session):
        rows, session.info["notifications"] = session.info.get("notifications", []), []
        for who, args in rows:
            try:
                file(who, **args)
            except Exception:  # noqa: BLE001 — a notification never undoes the act
                logger.exception("A notification could not be filed")

    def drop(session):
        session.info["notifications"] = []

    event.listen(db, "after_commit", flush)
    event.listen(db, "after_rollback", drop)


# ── the inbox ───────────────────────────────────────────────────────────────

def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() + "Z" if when else None


def public(row) -> Dict[str, Any]:
    actor = name_of(row.actor_id) if row.actor_id else None
    return {"id": row.id, "kind": row.kind, "title": row.title, "body": row.body,
            "link": row.link, "at": _iso(row.created_at), "read": row.read_at is not None,
            "actor": actor or ("Former member" if row.actor_id else None)}


def inbox(account_id: Optional[str], *, unread_only: bool = False, limit: int = INBOX_MAX) -> Dict[str, Any]:
    from core.database import Notification
    if not account_id:
        return {"items": [], "unread": 0}
    db = _db()
    try:
        q = db.query(Notification).filter(Notification.recipient_id == account_id)
        unread = q.filter(Notification.read_at.is_(None)).count()
        if unread_only:
            q = q.filter(Notification.read_at.is_(None))
        rows = q.order_by(Notification.created_at.desc()).limit(max(1, min(int(limit), INBOX_MAX))).all()
        return {"items": [public(r) for r in rows], "unread": unread}
    finally:
        db.close()


def mark_read(account_id: str, ids: Optional[Iterable[str]] = None) -> int:
    """Mark these of the person's own rows read, or every unread one."""
    from core.database import Notification
    db = _db()
    try:
        q = db.query(Notification).filter(Notification.recipient_id == account_id,
                                          Notification.read_at.is_(None))
        if ids is not None:
            q = q.filter(Notification.id.in_([str(i) for i in ids]))
        n = q.update({Notification.read_at: _now()}, synchronize_session=False)
        db.commit()
        return n
    finally:
        db.close()


# ── delivery ────────────────────────────────────────────────────────────────

#: `B3300`. What a push or a mail says in place of a notification's own words
#: when it is about a labeled chat or goal. The inbox keeps the words.
QUIET_TITLE = "Something in a labeled chat is waiting for you"
QUIET_BODY = "Open Pantheon to read it."


def labeled_subject(db, subject: Any) -> bool:
    """`B3300`. Whether a notification's subject is a chat, a chat's snapshot,
    what a chat changed on the network, or an Apollo goal that carries a
    sensitivity label. Push goes out through
    the browser's push service sealed with P-256 (RFC 8291), which has no
    post-quantum option, and mail crosses servers nobody here chose, so a
    labeled thing's words go by neither (the owner, 2026-12-22: "Knock them
    out", on pushes and mails without their text)."""
    from core.database import ApolloTask, ChatSnapshot, HostLongJob, InfraPlan, Session
    kind, _, ref = str(subject or "").partition(":")
    if kind and not ref:
        # A plan on the network, or a job of one on its machine, is named by its id alone:
        # it says what the chat that asked for it said.
        for made in (InfraPlan, HostLongJob):
            row = db.query(made.session_id).filter(made.id == kind).first()
            if row:
                kind, ref = "chat", row[0] or ""
                break
    if not ref:
        return False
    if kind == "snapshot":
        snap = db.query(ChatSnapshot.session_id).filter(ChatSnapshot.id == ref).first()
        kind, ref = "chat", (snap[0] if snap else "")
    if kind == "chat":
        row = db.query(Session.label_set).filter(Session.id == ref).first()
        return row is None or bool(row[0])
    if kind == "goal":
        row = db.query(ApolloTask.label_set).filter(ApolloTask.id == ref).first()
        return row is None or bool(row[0])
    return False


def _outbound_words(db, row) -> Tuple[str, str]:
    """The title and body a push or a mail carries for *row*."""
    if labeled_subject(db, row.subject):
        return QUIET_TITLE, QUIET_BODY
    return row.title or "Pantheon", row.body


def _push_message(row, words: Optional[Tuple[str, str]] = None) -> Dict[str, Any]:
    title, body = words or (row.title or "Pantheon", row.body)
    return {"type": "inbox", "title": title, "body": body,
            "tag": f"inbox-{row.id}", "link": row.link or ""}


def _mail(account_id: str, row, words: Optional[Tuple[str, str]] = None) -> bool:
    """Send one notification from the person's own mail account to their
    profile's work email (else that account's own address)."""
    name = name_of(account_id)
    if not name:
        return False
    from email.mime.text import MIMEText
    from routes.email_helpers import _get_email_config, _send_smtp_message
    from src import mail_auth
    cfg = _get_email_config(owner=name)
    if not mail_auth.can_send(cfg):
        return False
    sender = (cfg.get("from_address") or cfg.get("smtp_user") or "").strip()
    try:
        to = (_auth().get_profile(name) or {}).get("email") or sender
    except Exception:  # noqa: BLE001
        to = sender
    if not sender or not to:
        return False
    title, body = words or (row.title, row.body)
    msg = MIMEText("\n\n".join(x for x in (title, body) if x), "plain", "utf-8")
    msg["From"], msg["To"] = sender, to
    msg["Subject"] = f"Pantheon: {title}"
    msg["X-Pantheon-Kind"] = "notification"
    _send_smtp_message(cfg, sender, [to], msg.as_string())
    return True


async def _deliver_row(row_id: str) -> None:
    from core.database import Notification
    from src import web_push
    db = _db()
    try:
        # Claim it first: the loop and a just-filed row's send can meet here,
        # and a row goes out once.
        claimed = db.query(Notification).filter(
            Notification.id == row_id, Notification.delivered_at.is_(None),
        ).update({Notification.delivered_at: _now()}, synchronize_session=False)
        db.commit()
        if not claimed:
            return
        row = db.query(Notification).filter(Notification.id == row_id).first()
        prefs = _public_settings(_settings_row(db, row.recipient_id))
        name = name_of(row.recipient_id)
        if not name or row.read_at is not None:
            return
        words = _outbound_words(db, row)
        if prefs["push"] and web_push.has_devices(name):
            try:
                await web_push.send_to_owner(name, _push_message(row, words))
            except Exception:  # noqa: BLE001
                logger.warning("Push for a notification did not go through")
        if prefs["mail"]:
            import asyncio
            try:
                await asyncio.to_thread(_mail, row.recipient_id, row, words)
            except Exception as e:  # noqa: BLE001
                logger.warning("Mail for a notification did not go through: %s", type(e).__name__)
    finally:
        db.close()


def due(now: Optional[datetime] = None) -> List[str]:
    """Rows not yet delivered whose quiet hours, if any, are over."""
    from sqlalchemy import or_
    from core.database import Notification
    now = now or _now()
    db = _db()
    try:
        return [r[0] for r in db.query(Notification.id).filter(
            Notification.delivered_at.is_(None),
            or_(Notification.deliver_after.is_(None), Notification.deliver_after <= now)).all()]
    finally:
        db.close()


async def deliver_due() -> int:
    ids = due()
    for rid in ids:
        await _deliver_row(rid)
    return len(ids)


def deliver_soon() -> None:
    from src.web_push import _run_soon
    _run_soon(deliver_due())


def prune(now: Optional[datetime] = None) -> int:
    from core.database import Notification
    cutoff = (now or _now()) - timedelta(days=KEEP_READ_DAYS)
    db = _db()
    try:
        n = db.query(Notification).filter(Notification.read_at.isnot(None),
                                          Notification.read_at < cutoff).delete(synchronize_session=False)
        db.commit()
        return n
    finally:
        db.close()


async def delivery_loop() -> None:
    """Sends what waited out someone's quiet hours, and clears old read rows.
    One copy runs it (`src/leader.py`)."""
    import asyncio
    from src.jitter import sleep_jittered
    while True:
        try:
            await deliver_due()
            await asyncio.to_thread(prune)
        except Exception as e:  # noqa: BLE001
            logger.warning("Notification delivery skipped: %s", type(e).__name__)
        await sleep_jittered(DELIVER_EVERY_SECONDS)


# ── an account's own ────────────────────────────────────────────────────────

def forget_account(account_id: Optional[str]) -> int:
    """An erasure: every row filed under them and their settings go."""
    from core.database import Notification, NotificationSettings
    if not account_id:
        return 0
    db = _db()
    try:
        n = db.query(Notification).filter(Notification.recipient_id == account_id).delete(
            synchronize_session=False)
        db.query(NotificationSettings).filter(NotificationSettings.account_id == account_id).delete(
            synchronize_session=False)
        db.commit()
        return n
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> Dict[str, Any]:
    from core.database import Notification
    if not account_id:
        return {"notifications": [], "settings": settings_for(None)}
    db = _db()
    try:
        rows = (db.query(Notification).filter(Notification.recipient_id == account_id)
                .order_by(Notification.created_at).all())
        return {"notifications": [public(r) for r in rows], "settings": settings_for(account_id)}
    finally:
        db.close()
