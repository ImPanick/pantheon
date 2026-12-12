# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2570` · The pair view of a workstation, and the banner while anyone else
looks at it.

Team collaboration plan, phase 10, part 2 (the owner, 2026-12-11: *"This is
good. Let's pass back and execute."*). The plan: "No shared desktops in v1.
Add a pair view: the owner invites a group member to watch, and can hand
control for a session. Admin watching gets an audit row and a visible banner.
Android stays one per person."

* **Inviting.** The owner of a workstation invites one person who is in a
  group with them now (`src.groups.share_a_group`). Nobody else can be named,
  and nobody can invite themselves into someone else's screen. The guest hears
  of it in their inbox (`notifications`, kind `pair`).
* **Consent.** The guest joins or declines. Until they join, nothing of the
  screen reaches them; once joined, they watch it as an admin always could
  (`routes/workstation_routes._watched`): pictures, the live desktop as a
  `watch` viewer, the agent's hand.
* **Control, for a session.** While joined, the owner may hand the guest the
  mouse and keyboard and take them back at any moment. With control the guest
  types and clicks on the owner's screen as the owner would (`holder`
  `person`), and their live view drives. Taking control back, or ending the
  pair, cuts the guest's live stream on every copy of Pantheon (the line
  between copies, `src/bus.py`, topic `pairs`); pictures and input are
  checked against the table on every request, so nothing waits for that.
* **Ending.** Either of them ends it. A pair ends too when either account is
  erased, or when the two no longer share a group (checked on every look, so a
  person who leaves the group stops seeing at once). One screen has at most
  `MAX_GUESTS` joined or invited guests.
* **Admin watching.** An admin may still watch anyone's screen (`B1424`), but
  now each watch is a row of the access audit (`admin_watch`) as it starts,
  and the person sees a banner naming the admin for as long as they look.
* **The banner.** Every look at a screen not one's own leaves a mark
  (`WorkstationWatch`), moved on at most every `MARK_EVERY_S`; the owner's
  page reads who marked their screen in the last `LAPSE_S` and shows them by
  name (`static/js/workstationPair.js`).
* **Android stays one per person.** Nothing here reaches the phone: its routes
  take no `person`.

Every step of a pair is a row of the access audit: `pair_invite`, `pair_join`,
`pair_decline`, `pair_control`, `pair_end`. The person's export lists their
pairs (`export_for`); an erasure ends them and takes the marks
(`forget_account`).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATES = ("invited", "joined", "declined", "ended")
OPEN = ("invited", "joined")
MAX_GUESTS = 5
#: A mark older than this is nobody looking.
LAPSE_S = 30
#: A look moves its mark on at most this often.
MARK_EVERY_S = 10
#: An admin's look after a gap this long is a new watch, and a new audit row.
WATCH_GAP_S = 600
TOPIC = "pairs"
KINDS = ("admin", "pair")


class PairRefused(Exception):
    """A step refused, with the HTTP status and the sentence to show."""

    def __init__(self, status: int, sentence: str):
        super().__init__(sentence)
        self.status = status
        self.sentence = sentence


def _db():
    from core.database import SessionLocal
    return SessionLocal()


def _now():
    from core.database import utcnow_naive
    return utcnow_naive()


def _iso(when) -> Optional[str]:
    return when.isoformat() + "Z" if when else None


def _id(auth, name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    try:
        return auth.account_id(name)
    except Exception:  # noqa: BLE001 — no account, no id
        return None


def _name(auth, account_id: Optional[str]) -> Optional[str]:
    try:
        return auth.username_for_id(account_id) if account_id else None
    except Exception:  # noqa: BLE001
        return None


def _display(auth, account_id: Optional[str]) -> str:
    from src.groups import _person
    return _person(auth, account_id)["display_name"]


def _audit(action: str, auth, actor: str, pair, *, detail: Optional[Dict[str, Any]] = None) -> None:
    from src.events import record_access_audit
    other = pair.guest_id if _id(auth, actor) == pair.owner_id else pair.owner_id
    record_access_audit(action, actor=actor, actor_id=_id(auth, actor),
                        subject=_name(auth, other), subject_id=other,
                        group_id=pair.group_id, detail={"pair": pair.id, **(detail or {})})


def _shared_group(a: str, b: str) -> Optional[str]:
    """One group the two accounts are in together now, or None."""
    from src.groups import groups_of
    theirs = set(groups_of(b))
    for gid in groups_of(a):
        if gid in theirs:
            return gid
    return None


def public(auth, pair, me: Optional[str]) -> Dict[str, Any]:
    return {"id": pair.id, "state": pair.state, "control": bool(pair.control),
            "owner": _name(auth, pair.owner_id), "owner_display": _display(auth, pair.owner_id),
            "guest": _name(auth, pair.guest_id), "guest_display": _display(auth, pair.guest_id),
            "mine": me == pair.owner_id,
            "invited_at": _iso(pair.invited_at), "joined_at": _iso(pair.joined_at),
            "control_since": _iso(pair.control_since), "ended_at": _iso(pair.ended_at)}


# ── the steps ───────────────────────────────────────────────────────────────

def invite(auth, owner: str, guest: Any) -> Dict[str, Any]:
    """The owner invites `guest` to watch their screen. An open pair between
    the two is answered as it is."""
    from core.database import WorkstationPair
    owner_id = _id(auth, owner)
    name = str(guest or "").strip().lower()
    guest_id = _id(auth, name)
    if not owner_id or not guest_id:
        raise PairRefused(404, f"There is no person called {name or 'that'}.")
    if guest_id == owner_id:
        raise PairRefused(400, "Your own screen is yours already.")
    group_id = _shared_group(owner_id, guest_id)
    if not group_id:
        raise PairRefused(403, "You can invite only someone who is in a group with you.")
    db = _db()
    try:
        same = (db.query(WorkstationPair)
                .filter(WorkstationPair.owner_id == owner_id, WorkstationPair.guest_id == guest_id,
                        WorkstationPair.state.in_(OPEN)).first())
        if same is not None:
            return public(auth, same, owner_id)
        count = (db.query(WorkstationPair)
                 .filter(WorkstationPair.owner_id == owner_id, WorkstationPair.state.in_(OPEN)).count())
        if count >= MAX_GUESTS:
            raise PairRefused(409, f"Your screen has {MAX_GUESTS} guests already. End one first.")
        pair = WorkstationPair(owner_id=owner_id, guest_id=guest_id, group_id=group_id,
                               state="invited", control=False, invited_at=_now())
        db.add(pair)
        db.commit()
        db.refresh(pair)
        out = public(auth, pair, owner_id)
    finally:
        db.close()
    _audit_by_id("pair_invite", auth, owner, out["id"])
    from src import notifications
    try:
        notifications.file([guest_id], kind="pair", actor_id=owner_id,
                           title=f"{_display(auth, owner_id)} invites you to watch their workstation screen",
                           body="Open the workstation screen to join or decline.",
                           link="#workstation-pair")
    except Exception:  # noqa: BLE001 — the invitation stands without the note
        logger.exception("The pair invitation's notification could not be filed")
    return out


def _audit_by_id(action: str, auth, actor: str, pair_id: str,
                 detail: Optional[Dict[str, Any]] = None) -> None:
    """The audit row for a pair, written after its change committed (an audit
    row takes its own session)."""
    from core.database import WorkstationPair
    db = _db()
    try:
        pair = db.get(WorkstationPair, pair_id)
        if pair is not None:
            db.expunge(pair)
    finally:
        db.close()
    if pair is not None:
        _audit(action, auth, actor, pair, detail=detail)


def _pair_for(db, pair_id: str, who: str, *, as_owner: Optional[bool] = None):
    from core.database import WorkstationPair
    pair = db.get(WorkstationPair, str(pair_id or ""))
    if pair is None or who not in (pair.owner_id, pair.guest_id):
        raise PairRefused(404, "There is no such invitation.")
    if as_owner is True and who != pair.owner_id:
        raise PairRefused(403, "Only the screen's owner can do that.")
    if as_owner is False and who != pair.guest_id:
        raise PairRefused(403, "Only the person invited can answer.")
    return pair


def answer(auth, guest: str, pair_id: str, join: bool) -> Dict[str, Any]:
    """The guest joins (their consent) or declines."""
    guest_id = _id(auth, guest)
    db = _db()
    try:
        pair = _pair_for(db, pair_id, guest_id, as_owner=False)
        if pair.state != "invited":
            raise PairRefused(409, "This invitation was already answered or ended.")
        if join and not _shared_group(pair.owner_id, guest_id):
            raise PairRefused(403, "You are no longer in a group together.")
        pair.state = "joined" if join else "declined"
        if join:
            pair.joined_at = _now()
        else:
            pair.ended_at = _now()
        db.commit()
        out = public(auth, pair, guest_id)
    finally:
        db.close()
    _audit_by_id("pair_join" if join else "pair_decline", auth, guest, pair_id)
    return out


def hand_control(auth, owner: str, pair_id: str, on: bool) -> Dict[str, Any]:
    """The owner hands the guest the mouse and keyboard, or takes them back."""
    owner_id = _id(auth, owner)
    db = _db()
    try:
        pair = _pair_for(db, pair_id, owner_id, as_owner=True)
        if pair.state != "joined":
            raise PairRefused(409, "They have not joined yet.")
        changed = bool(pair.control) != bool(on)
        pair.control = bool(on)
        pair.control_since = _now() if on else None
        db.commit()
        out = public(auth, pair, owner_id)
    finally:
        db.close()
    if changed:
        _audit_by_id("pair_control", auth, owner, pair_id, {"control": bool(on)})
        if not on:
            cut(pair_id)
    return out


def end(auth, user: str, pair_id: str) -> Dict[str, Any]:
    """Either of them ends the pair."""
    me = _id(auth, user)
    db = _db()
    try:
        pair = _pair_for(db, pair_id, me)
        if pair.state not in OPEN:
            return public(auth, pair, me)
        pair.state = "ended"
        pair.control = False
        pair.control_since = None
        pair.ended_at = _now()
        db.commit()
        out = public(auth, pair, me)
    finally:
        db.close()
    _audit_by_id("pair_end", auth, user, pair_id)
    cut(pair_id)
    return out


def list_for(auth, user: str) -> Dict[str, Any]:
    """The caller's pairs: the guests of their own screen, the screens they
    were invited to, and the people they may invite."""
    from core.database import WorkstationPair
    from src.groups import mates_of
    me = _id(auth, user)
    if not me:
        return {"mine": [], "theirs": [], "mates": []}
    db = _db()
    try:
        rows = (db.query(WorkstationPair)
                .filter((WorkstationPair.owner_id == me) | (WorkstationPair.guest_id == me),
                        WorkstationPair.state.in_(OPEN))
                .order_by(WorkstationPair.invited_at.asc()).all())
        out = [public(auth, r, me) for r in rows]
    finally:
        db.close()
    mates = []
    for aid in mates_of(me):
        if aid == me:
            continue
        name = _name(auth, aid)
        if name:
            mates.append({"username": name, "display_name": _display(auth, aid)})
    mates.sort(key=lambda m: m["display_name"].lower())
    return {"mine": [p for p in out if p["mine"]], "theirs": [p for p in out if not p["mine"]],
            "mates": mates}


def access(auth, caller: str, person: str) -> Optional[Dict[str, Any]]:
    """The joined pair that lets `caller` look at `person`'s screen, or None.
    A pair whose two no longer share a group ends here."""
    from core.database import WorkstationPair
    me, owner = _id(auth, caller), _id(auth, person)
    if not me or not owner or me == owner:
        return None
    db = _db()
    try:
        pair = (db.query(WorkstationPair)
                .filter(WorkstationPair.owner_id == owner, WorkstationPair.guest_id == me,
                        WorkstationPair.state == "joined").first())
        if pair is None:
            return None
        pair_id = pair.id
        control = bool(pair.control)
    finally:
        db.close()
    if not _shared_group(owner, me):
        end(auth, caller, pair_id)
        return None
    return {"id": pair_id, "control": control}


# ── who is looking: the marks behind the banner ─────────────────────────────

_marked: Dict[Tuple[str, str, str], float] = {}
_mark_lock = threading.Lock()


def seen(auth, account: str, watcher: str, kind: str) -> None:
    """`watcher` looked at `account`'s screen just now. An admin's look after a
    gap of `WATCH_GAP_S` starts a new watch, and writes its audit row."""
    from core.database import WorkstationWatch
    if kind not in KINDS:
        raise ValueError(kind)
    aid, wid = _id(auth, account), _id(auth, watcher)
    if not aid or not wid or aid == wid:
        return
    key = (aid, wid, kind)
    now_m = time.monotonic()
    with _mark_lock:
        last = _marked.get(key)
        if last is not None and now_m - last < MARK_EVERY_S:
            return
        _marked[key] = now_m
    started = False
    db = _db()
    try:
        now = _now()
        row = (db.query(WorkstationWatch)
               .filter(WorkstationWatch.account_id == aid, WorkstationWatch.watcher_id == wid,
                       WorkstationWatch.kind == kind).first())
        if row is None:
            row = WorkstationWatch(account_id=aid, watcher_id=wid, kind=kind, first_seen=now, last_seen=now)
            db.add(row)
            started = True
        else:
            if now - row.last_seen > timedelta(seconds=WATCH_GAP_S):
                row.first_seen = now
                started = True
            row.last_seen = now
        db.commit()
    except Exception:  # noqa: BLE001 — two looks at once: the other wrote the mark
        db.rollback()
        logger.debug("A watch mark for %s was not moved on", account, exc_info=True)
    finally:
        db.close()
    if started and kind == "admin":
        from src.events import record_access_audit
        record_access_audit("admin_watch", actor=watcher, actor_id=wid,
                            subject=account, subject_id=aid, detail={"screen": "workstation"})


def watchers(auth, account: str) -> List[Dict[str, Any]]:
    """Who has looked at `account`'s screen in the last `LAPSE_S`: an admin, or
    a pair guest, by name, and since when."""
    from core.database import WorkstationWatch
    aid = _id(auth, account)
    if not aid:
        return []
    since = _now() - timedelta(seconds=LAPSE_S)
    db = _db()
    try:
        rows = (db.query(WorkstationWatch)
                .filter(WorkstationWatch.account_id == aid, WorkstationWatch.last_seen >= since)
                .order_by(WorkstationWatch.first_seen.asc()).all())
        return [{"username": _name(auth, r.watcher_id), "display_name": _display(auth, r.watcher_id),
                 "kind": r.kind, "since": _iso(r.first_seen)} for r in rows]
    finally:
        db.close()


# ── cutting a guest's live view, on every copy ──────────────────────────────

_cutters: List[Callable[[str], None]] = []


def on_cut(fn: Callable[[str], None]) -> None:
    """`fn(pair_id)` closes the live views this copy holds for that pair."""
    if fn not in _cutters:
        _cutters.append(fn)


def _cut_here(pair_id: str) -> None:
    for fn in list(_cutters):
        try:
            fn(pair_id)
        except Exception:  # noqa: BLE001 — one closer failing leaves the others
            logger.exception("Closing a pair guest's live view failed")


def cut(pair_id: str) -> None:
    """The guest of `pair_id` lost control or the pair ended: their live view
    closes here and on every other copy."""
    _cut_here(pair_id)
    from src import bus
    bus.publish(TOPIC, {"cut": pair_id})


def _heard(body: Any, _origin: str = "") -> None:
    if isinstance(body, dict) and isinstance(body.get("cut"), str):
        _cut_here(body["cut"])


def _listen() -> None:
    from src import bus
    bus.on(TOPIC, _heard)


_listen()


# ── an erasure, an export ───────────────────────────────────────────────────

def forget_account(account_id: Optional[str]) -> int:
    """An erased account's pairs end, and every mark it left or was given goes."""
    from core.database import WorkstationPair, WorkstationWatch
    if not account_id:
        return 0
    db = _db()
    try:
        rows = (db.query(WorkstationPair)
                .filter((WorkstationPair.owner_id == account_id) | (WorkstationPair.guest_id == account_id),
                        WorkstationPair.state.in_(OPEN)).all())
        ids = [r.id for r in rows]
        now = _now()
        for r in rows:
            r.state, r.control, r.control_since, r.ended_at = "ended", False, None, now
        db.query(WorkstationWatch).filter((WorkstationWatch.account_id == account_id)
                                          | (WorkstationWatch.watcher_id == account_id)
                                          ).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    for pid in ids:
        cut(pid)
    return len(ids)


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """For a person's own export: every pair they were in, either side."""
    from core.database import WorkstationPair
    from src.notifications import name_of
    if not account_id:
        return []
    db = _db()
    try:
        rows = (db.query(WorkstationPair)
                .filter((WorkstationPair.owner_id == account_id) | (WorkstationPair.guest_id == account_id))
                .order_by(WorkstationPair.invited_at.asc()).all())
        return [{"my_screen": r.owner_id == account_id,
                 "with": name_of(r.guest_id if r.owner_id == account_id else r.owner_id) or "Former member",
                 "state": r.state, "invited_at": _iso(r.invited_at), "joined_at": _iso(r.joined_at),
                 "ended_at": _iso(r.ended_at)} for r in rows]
    finally:
        db.close()


def _reset_for_tests() -> None:
    with _mark_lock:
        _marked.clear()
