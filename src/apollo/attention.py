# SPDX-License-Identifier: AGPL-3.0-or-later
"""What needs the person most right now, in order, for the orb's tour.

When the person asks Apollo "what's demanding my attention?", the orb hops to
each place on the page that waits on them and says in a line or two what it is
and what to expect (`static/js/apolloOrbTour.js`). This module is the server
half: it reads what already waits on the person and ranks it, most pressing
first. It reads the same records the pane draws (Needs you, the approvals a
lead is parked on, "just do it" offers, open loops, a locked space with
something inside) and the person's boards, so every stop the orb makes is a
row the person can see and act on.

The words are built here, from the records, never by a model: the tour is the
same on every model, a small local one included, and it starts the moment the
question is asked. They are plain sentences. No label leads them ("BLUF:",
"Summary:"); the person reads what it is and what happens next.

Nothing here changes anything. Each stop carries an `anchor` the browser turns
into a place on the page: `{"place": "approval" | "task" | "locked_space" |
"offer" | "loop" | "board", "id": ...}`.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: The most stops one tour makes; the rest are counted (`more`).
LIMIT = 5
#: How long one sentence of a stop may run before it is cut at a word.
WHAT_MAX = 110

# How pressing each kind is. A run parked on the person's OK holds work that
# is already under way, so it leads; a question that guards something that
# can't be undone comes next; an open loop or an offer can wait.
WEIGHT = {
    "approval": 100,
    "ask:destructive": 95,
    "ask:run_stopped": 90,
    "ask:design_shift": 85,
    "ask:needs_info": 80,
    "ask": 80,
    "locked_space": 70,
    "board": 60,
    "offer": 30,
    "loop": 20,
}

# What the person can expect, by kind: what happens when they act, or why it
# waits. One short sentence each.
EXPECT = {
    "approval": "The run is paused until you allow or deny it.",
    "ask:destructive": "It can't be undone, so nothing moves until you answer.",
    "ask:run_stopped": "Its run stopped. Answer and it starts again.",
    "ask:design_shift": "The plan would change direction, so the lead waits for your call.",
    "ask:needs_info": "Answer here and the lead picks it back up.",
    "ask": "Answer here and the lead picks it back up.",
    "locked_space": "It's airgapped, so go in to see what it is.",
    "offer": "Say yes and Apollo stops asking for this kind of work. You can take it back.",
    "loop": "It's still open in your notebook. Mark it settled or drop it once it's handled.",
}


def cut(text: Any, limit: int = WHAT_MAX) -> str:
    """`text` on one line, cut at a word to `limit` characters with an
    ellipsis when it runs over."""
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    head = s[: limit - 1]
    at = head.rfind(" ")
    if at >= limit // 2:
        head = head[:at]
    return head.rstrip(" ,.;:-") + "…"


def _iso(d) -> str:
    return d.isoformat() + "Z" if d else ""


def _stop(kind: str, anchor: Dict[str, Any], what: str, *, expect: Optional[str] = None,
          title: str = "", since: str = "") -> Dict[str, Any]:
    return {"kind": kind.split(":")[0], "weight": WEIGHT.get(kind, 10), "anchor": anchor,
            "title": cut(title, 80), "what": cut(what), "expect": expect or EXPECT.get(kind, ""),
            "since": since}


def rank(stops: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Most pressing first; within a kind, what has waited longest first."""
    return sorted(stops, key=lambda s: (-int(s.get("weight") or 0), s.get("since") or "~"))


# ── what waits on the person ─────────────────────────────────────────────────

def _approvals(db, owner: str, view: Any) -> List[Dict[str, Any]]:
    from src.apollo import chat
    from core.database import ApolloTask
    out = []
    for a in chat.waiting_approvals(db, owner, space=view):
        row = db.query(ApolloTask.updated_at).filter(ApolloTask.id == a["task_id"]).first()
        lead = a.get("lead") or "The lead"
        lead = lead[:1].upper() + lead[1:]
        out.append(_stop("approval", {"place": "approval", "id": a["approval_id"], "task": a["task_id"]},
                         f"{lead} is waiting on your OK to run {a.get('tool') or 'an action'} for "
                         f"“{cut(a.get('title'), 48)}”.",
                         title=a.get("title") or "", since=_iso(row[0]) if row else ""))
    return out


def _asks(db, owner: str, view: Any) -> List[Dict[str, Any]]:
    from src.apollo import tasks as T
    out = []
    for t in T.list_for(db, owner, state="needs_you", space=view, cleared="*", limit=50):
        kind = f"ask:{t.ask_kind}" if t.ask_kind in T.ASK_KINDS else "ask"
        title = cut(t.title, 48)
        what = (f"“{title}” asks: {t.question}" if t.question
                else f"“{title}” is waiting on you.")
        out.append(_stop(kind, {"place": "task", "id": t.id}, what, title=t.title, since=_iso(t.updated_at)))
    return out


def _locked(db, owner: str, here: Optional[str]) -> List[Dict[str, Any]]:
    """A sealed space with something inside that needs the person, unless the
    person is in it or above it already (`apolloPaneModel.lockedNeeds`).
    `here` is where the person is (None for the top layer), whichever view
    the rest is read in, as the pane does."""
    from src.apollo import spaces as S
    rows = S.tree(db, owner)
    if not rows:
        return []
    kids: Dict[str, Any] = {}
    for parent in {r["parent_id"] for r in rows}:
        kids.update({k["id"]: k for k in S.children(db, owner, parent)})
    by_id = {r["id"]: r for r in rows}

    def chain(sid):
        out, at = [], by_id.get(sid)
        while at is not None and len(out) <= len(rows):
            out.append(at["id"])
            at = by_id.get(at["parent_id"])
        return out
    current = here
    above = set(chain(current)) if current else set()
    out = []
    for r in rows:
        if not r.get("sealed") or not (kids.get(r["id"]) or {}).get("needs_you"):
            continue
        if r["id"] in above or (current and current in chain(r["id"])):
            continue
        out.append(_stop("locked_space", {"place": "locked_space", "id": r["id"]},
                         f"Something in {cut(r['name'], 40)} needs you.", title=r["name"]))
    return out


def _offers(db, owner: str, view: Any) -> List[Dict[str, Any]]:
    from src.apollo import trust
    return [_stop("offer", {"place": "offer", "id": o["id"]},
                  f"Apollo offers to stop asking before {o['tool']} for {o['kind']}.",
                  title=f"{o['tool']} for {o['kind']}")
            for o in trust.list_for(db, owner, space=view, state="offered")]


def _loops(db, owner: str, view: Any) -> List[Dict[str, Any]]:
    from src.apollo import notebook
    return [_stop("loop", {"place": "loop", "id": n.id}, str(n.text),
                  title=n.text, since=_iso(getattr(n, "created_at", None)))
            for n in notebook.list_for(db, owner, kind="open_loop", state="open", limit=20, space=view)]


def _boards(db, owner: str, asked_goals: set) -> List[Dict[str, Any]]:
    """A board with cards waiting on the person that no stop above covers: a
    stalled card, a card Apollo planned that waits for the press that starts
    it, or a question from a goal that isn't in the person's own Needs you (a
    shared board's)."""
    from core.database import Card
    from src.boards import planning as BP
    from src.boards import service as BS
    out = []
    for b in BS.boards_for(db, owner):
        done = [c.id for c in BS.columns_of(db, b) if c.kind == "done"]
        q = db.query(Card).filter(Card.board_id == b.id, Card.archived == False)  # noqa: E712
        stuck = q.filter(Card.flag == "stuck").count()
        planned = q.filter(Card.proposal.isnot(None), Card.goal_id.is_(None),
                           Card.column_id.notin_(done)).count() + BP.plans_waiting(db, b)
        due = BP.waits(db, b)           # `B2710`: a sprint that is over, a phase ready to close
        asked = [c for (c,) in q.filter(Card.flag == "needs_you").with_entities(Card.goal_id).all()
                 if c not in asked_goals]
        n = stuck + planned + len(asked)
        if not n and due:
            out.append(_stop("board", {"place": "board", "id": b.id}, due[0]["words"],
                             expect="Open the board to finish it.", title=b.name or ""))
            continue
        if not n:
            continue
        bits = []
        if stuck:
            bits.append(f"{stuck} stalled")
        if planned:
            bits.append(f"{planned} planned and waiting for your start")
        if asked:
            bits.append(f"{len(asked)} with a question")
        name = cut(b.name or b.key or "A board", 40)
        what = (f"{n} card{'s' if n != 1 else ''} on {name} wait{'s' if n == 1 else ''} on you, "
                f"{_and(bits)}.")
        expect = ("Open the board to nudge the stalled ones." if stuck and not planned and not asked
                  else "Open the board to start or answer them.")
        out.append(_stop("board", {"place": "board", "id": b.id}, what, expect=expect, title=b.name or ""))
    return out


def _and(bits: List[str]) -> str:
    if len(bits) <= 1:
        return "".join(bits)
    return ", ".join(bits[:-1]) + " and " + bits[-1]


def gather(db, owner: str, view: Any, *, here: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every stop for `owner` in `view` (a space, the top layer or the All
    view, as the pane reads it), ranked. `here` is the space the person is
    in, for the locked spaces. A source that fails is left out; the rest
    still come."""
    stops: List[Dict[str, Any]] = []
    for read, where in ((_approvals, view), (_asks, view), (_locked, here), (_offers, view), (_loops, view)):
        try:
            stops.extend(read(db, owner, where))
        except Exception as err:  # noqa: BLE001 — one unreadable source never hides the rest
            logger.info("attention: %s left out: %s", read.__name__, err)
    asked = {s["anchor"]["id"] for s in stops if s["anchor"]["place"] == "task"}
    try:
        stops.extend(_boards(db, owner, asked))
    except Exception as err:  # noqa: BLE001
        logger.info("attention: boards left out: %s", err)
    return rank(stops)


def tour(db, owner: str, view: Any, *, here: Optional[str] = None, limit: int = LIMIT) -> Dict[str, Any]:
    """The stops for one tour: at most `limit`, most pressing first, and how
    many more there are. `empty` is the one line for when nothing waits."""
    ranked = gather(db, owner, view, here=here)
    shown = ranked[: max(1, int(limit))]
    out: Dict[str, Any] = {"stops": shown, "total": len(ranked), "more": max(0, len(ranked) - len(shown))}
    if not ranked:
        from src.apollo import tasks as T
        try:
            working = int(T.status(db, owner, space=view)["counts"].get("working", 0))
        except Exception:  # noqa: BLE001
            working = 0
        out["empty"] = {
            "what": "Nothing needs you right now.",
            "expect": (f"Apollo is working on {working} goal{'s' if working != 1 else ''}, and the orb "
                       "turns amber when one needs you." if working
                       else "The orb turns amber when something does."),
        }
    return out
