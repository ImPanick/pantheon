# SPDX-License-Identifier: AGPL-3.0-or-later
"""Boards, columns, cards, comments, links and the board's event feed (`B2465`).

Every function takes an `Actor`: the person whose privileges apply, and, when
a model is acting, which agent it is (`apollo` for Apollo itself). An agent
acts as the person it works for, under that person's role on the board, and
under rules of its own that hold here, on the server, whatever its prompt
says (the plan's guardrails):

  * a card an agent files lands in the Inbox, at most `AGENT_CARDS_PER_HOUR`
    an hour per agent per board, and never as a copy of an open card;
  * an agent moves only a card handed to it (its `delegate`), and never past
    Review; Apollo also sorts what comes in, between Inbox, Backlog and Ready;
  * Done needs a person; agents can't archive a card or change a board;
  * a column's WIP limit holds on every move into it, for people too.

Another person's board is "not found", never "forbidden", as Apollo's tasks
are, so whether it exists isn't told either. A board shared with a person
answers them as a viewer, a commenter, an editor or an admin: since `B2554`
a share is a grant (`src/access.py`, kind "board"), and a board's "admin" is
a grant's "manager".

`B2556` (team collaboration phase 5): a board is shared with people or whole
groups; a commenter reads it and comments; a card's assignee is someone the
board is shared with; a card's watchers hear of its comments and who it is
handed to; and the board can spend a group's budget (`src/group_budget.py`).

`B2710`: a board is worked on Flow, in sprints or in phases, and a big goal is
an epic with stories under it. What that means is `src/boards/planning.py`;
the hooks into it here are marked.
"""

from __future__ import annotations

from src import access as grants  # `B2554`: a board's members are grants
from src.owner_ids import account_id_of, owned as _owned, owns as _owns  # `B2551`: account id first
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.boards import planning as P
from src.boards.errors import BoardRefused
from src.utc_clock import utcnow_naive

COLUMN_KINDS = ("inbox", "backlog", "ready", "in_progress", "review", "done")
COLUMN_WORDS = {"inbox": "Inbox", "backlog": "Backlog", "ready": "Ready",
                "in_progress": "In progress", "review": "Review", "done": "Done"}
#: Where a card may be when an agent works it, in order; Done is a person's.
AGENT_REACH = ("ready", "in_progress", "review")
#: Where Apollo sorts what comes in.
TRIAGE_REACH = ("inbox", "backlog", "ready")
CARD_KINDS = ("task", "bug", "feature", "chore", "idea", "research", "seo", "crm", "ops", "docs",
              "story", "epic")      # `B2710`
PRIORITIES = ("none", "low", "medium", "high", "urgent")
ROLES = ("viewer", "commenter", "editor", "admin")
AUTOPILOT = ("off", "suggest", "auto")
LINK_KINDS = ("blocks", "duplicates", "relates")
FLAGS = ("working", "needs_you", "waiting", "stuck")
SOURCES = ("person", "agent", "apollo", "chat", "ci", "error_report", "ide", "issue", "qa",
           "epic")                  # `B2710`: a story an epic's plan filed

NAME_MAX = 80
KEY_MAX = 6
TITLE_MAX = 160
BODY_MAX = 20000
TEXT_MAX = 12000
LABEL_MAX = 40
LABELS_MAX = 12
ACCEPT_MAX = 30
ACCEPT_LINE_MAX = 300
COMMENT_MAX = 8000
MEMBERS_MAX = 50
AGENT_CARDS_PER_HOUR = 20
RANK_STEP = 1024.0
RANK_MIN_GAP = 1e-6


@dataclass(frozen=True)
class Actor:
    """Who is acting. `person` is whose board rights apply; `agent` is the
    model acting for them (`apollo`, a saved agent's id, a goal's lead), or
    None for the person themselves. `system` is Pantheon itself moving a card
    after its goal (`src.boards.goals.follow`), never a caller."""
    person: str
    agent: Optional[str] = None
    system: bool = False

    @property
    def name(self) -> str:
        if self.system:
            return "pantheon"
        return f"agent:{self.agent}" if self.agent else self.person

    @property
    def is_agent(self) -> bool:
        return bool(self.agent) and not self.system

    @property
    def is_apollo(self) -> bool:
        return self.agent == "apollo"


# ── small readers ────────────────────────────────────────────────────────────

def _line(value: Any, limit: int, what: str, *, required: bool = False) -> Optional[str]:
    words = " ".join(str(value if value is not None else "").split())
    if not words:
        if required:
            raise BoardRefused(f"{what} needs some words.")
        return None
    if len(words) > limit:
        raise BoardRefused(f"{what} is {limit} characters at most.")
    return words


def _text(value: Any, limit: int, what: str) -> Optional[str]:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if len(text) > limit:
        raise BoardRefused(f"{what} is {limit} characters at most.")
    return text


def _one_of(value: Any, allowed: Iterable[str], what: str, default: Optional[str] = None) -> str:
    v = str(value if value is not None else "").strip().lower().replace(" ", "_").replace("-", "_")
    if not v and default is not None:
        return default
    allowed = tuple(allowed)
    if v not in allowed:
        raise BoardRefused(f"{what} is one of: {', '.join(allowed)}.")
    return v


def _json_list(raw: Any) -> list:
    try:
        got = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return got if isinstance(got, list) else []


def _labels(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [v for v in value.split(",")]
    if not isinstance(value, (list, tuple)):
        raise BoardRefused("Labels are a list of words.")
    out: List[str] = []
    for v in value:
        word = _line(v, LABEL_MAX, "A label")
        if word and word.lower() not in {o.lower() for o in out}:
            out.append(word)
    if len(out) > LABELS_MAX:
        raise BoardRefused(f"A card carries {LABELS_MAX} labels at most.")
    return out


def _acceptance(value: Any) -> List[Dict[str, Any]]:
    """A checklist: a list of lines or of {text, done}, or markdown `- [ ]`."""
    if value is None:
        return []
    if isinstance(value, str):
        from src.apollo.progress import steps
        got = steps(value)
        value = [{"text": s.get("text"), "done": bool(s.get("done"))} for s in got]
    if not isinstance(value, (list, tuple)):
        raise BoardRefused("Acceptance is a checklist: a list of lines.")
    out = []
    for item in value:
        if isinstance(item, dict):
            text, done = item.get("text"), bool(item.get("done"))
        else:
            text, done = item, False
        line = _line(text, ACCEPT_LINE_MAX, "An acceptance line")
        if line:
            out.append({"text": line, "done": done})
    if len(out) > ACCEPT_MAX:
        raise BoardRefused(f"A card's acceptance is {ACCEPT_MAX} lines at most.")
    return out


def _merged_ticks(want: List[Dict[str, Any]], was: Any, now: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The checklist after an edit made on `was`: what the edit changed is
    changed, and a line somebody else ticked, added or took off meanwhile stays
    as they left it. With no `was`, the list as sent."""
    if was is None:
        return want

    def keyed(items):
        seen: Dict[str, int] = {}
        out = {}
        for i in items:
            seen[i["text"]] = seen.get(i["text"], 0) + 1
            out[(i["text"], seen[i["text"]])] = bool(i.get("done"))
        return out
    want_by, was_by, now_by = keyed(want), keyed(_acceptance(was)), keyed(now)
    out = []
    for key, done in now_by.items():
        if key in was_by and key not in want_by:
            continue                                # this edit took it off
        if key in want_by and want_by[key] != was_by.get(key, done):
            done = want_by[key]
        out.append({"text": key[0], "done": done})
    out += [{"text": k[0], "done": d} for k, d in want_by.items() if k not in was_by and k not in now_by]
    return out


def _due(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise BoardRefused("A due date is a date, like 2026-12-24.")


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() + "Z" if when else None


def _key_from(name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", name)
    if not words:
        return "BRD"
    if len(words) == 1:
        return words[0][:3].upper()
    return "".join(w[0] for w in words)[:KEY_MAX].upper()


# ── access ───────────────────────────────────────────────────────────────────

#: A grant's role as a board says it, and back.
_BOARD_ROLE = {"viewer": "viewer", "commenter": "commenter", "editor": "editor", "manager": "admin"}
_GRANT_ROLE = {"viewer": "viewer", "commenter": "commenter", "editor": "editor", "admin": "manager"}


def _board_owner_id(board) -> Optional[str]:
    return getattr(board, "owner_id", None) or account_id_of(board.owner)


def _session(board):
    from sqlalchemy.orm import object_session
    return object_session(board)


def _grants_on(board) -> List[Any]:
    db = _session(board)
    return grants.on(db, "board", board.id, owner_id=_board_owner_id(board)) if db is not None else []


def _group_name(db, group_id: str) -> Optional[str]:
    from core.database import Group
    row = db.query(Group.name).filter(Group.id == group_id).first() if db is not None else None
    return row[0] if row else None


def members_of(board) -> List[Dict[str, str]]:
    """The people and groups the board is shared with, in the order they
    came: `{"name", "role"}` for a person, and `{"group", "name", "role"}`
    for a group (`B2556`)."""
    out = []
    db = _session(board)
    for g in _grants_on(board):
        role = _BOARD_ROLE.get(g.role, "viewer")
        if g.principal_kind == "account":
            name = grants.name_of(g.principal_id)
            if name:
                out.append({"name": name, "role": role})
        elif g.principal_kind == "group":
            out.append({"group": g.principal_id, "name": _group_name(db, g.principal_id) or "A group",
                        "role": role})
    return out


def role_of(board, person: str) -> Optional[str]:
    if not person:
        return None
    if _owns(board, person):
        return "owner"
    db = _session(board)
    if db is None:
        return None
    role = grants.resolve(db, account_id_of(person), "board", board.id, owner_id=_board_owner_id(board))
    return None if role in (None, "owner") else _BOARD_ROLE.get(role)


_RANK = {"viewer": 0, "commenter": 1, "editor": 2, "admin": 3, "owner": 4}


def _hold(db, board, *read) -> None:
    """Take the board for the rest of this transaction, and read it and what was
    read before (`read`) again: whoever changes it at the same moment waits, then
    sees what this one did. Once per transaction; a row lock where the database
    has them, the file's write lock on SQLite. Without it two people pressing the
    same button both found it unpressed."""
    from sqlalchemy import inspect
    if not inspect(board).persistent:
        return
    now = (db.get_transaction(), db.get_nested_transaction())
    held = db.info.setdefault("boards_held", {})
    root, nested = held.get(board.id, (None, None))
    if root is not None and root is now[0] and nested in (None, now[1]):
        return
    table = type(board).__table__
    db.connection().execute(table.update().where(table.c.id == board.id)
                            .values(seq=table.c.seq, updated_at=table.c.updated_at))
    held[board.id] = (db.get_transaction(), now[1])
    for row in (board, *read):
        if inspect(row).persistent and not inspect(row).modified:
            db.refresh(row)


def board_for(db, actor: Actor, board_id: Any, *, need: str = "viewer", read: tuple = (),
              hold: bool = True):
    """The board, if the actor's person may `need` on it; else "not found"
    (no access) or a refusal naming the role it needs. To change it is to hold it
    (`_hold`), with what was `read` of it already. `hold=False` asks only whether
    they may, for a caller that waits on a server before it changes anything and
    then asks again, holding."""
    from core.database import Board
    board = db.query(Board).filter(Board.id == str(board_id or "")).first()
    role = role_of(board, actor.person) if board is not None else None
    if board is None or role is None:
        raise BoardRefused("That board isn't one of yours.", 404)
    if _RANK[role] < _RANK[need]:
        words = {"commenter": "comment on it", "editor": "edit it", "admin": "change its settings",
                 "owner": "do that"}[need]
        raise BoardRefused(f"You can see this board but not {words}; its owner can share more.", 403)
    if need != "viewer" and hold:
        _hold(db, board, *read)
    return board


def boards_for(db, person: str, *, include_archived: bool = False) -> List[Any]:
    """The boards the person owns, then those shared with them."""
    from core.database import Board
    q = db.query(Board)
    if not include_archived:
        q = q.filter(Board.archived == False)  # noqa: E712
    own = q.filter(_owned(Board, person)).order_by(Board.created_at).all()
    refs = {g.ref for g in grants.reaching(db, account_id_of(person), ("board",))}
    shared = [b for b in q.filter(Board.id.in_(list(refs))).order_by(Board.created_at).all()
              if b not in own and role_of(b, person)] if refs else []
    return own + shared


def columns_of(db, board) -> List[Any]:
    from core.database import BoardColumn
    return (db.query(BoardColumn).filter(BoardColumn.board_id == board.id)
            .order_by(BoardColumn.position, BoardColumn.name).all())


def column_for(db, board, which: Any, *, default: Optional[str] = None):
    """A column by id, by kind (`ready`) or by name (`In progress`)."""
    cols = columns_of(db, board)
    want = str(which or default or "").strip()
    if not want:
        raise BoardRefused("Which column? Name one, or its kind: " + ", ".join(COLUMN_KINDS) + ".")
    for c in cols:
        if c.id == want:
            return c
    norm = want.lower().replace("-", "_").replace(" ", "_")
    for c in cols:
        if c.kind == norm:
            return c
    for c in cols:
        if c.name.lower() == want.lower():
            return c
    raise BoardRefused(f"This board has no column “{want}”.", 404)


def card_for(db, actor: Actor, card_id: Any, *, need: str = "viewer", hold: bool = True):
    """A card by id, or by its number (`PAN-42`) on a board the actor sees
    (`hold`: `board_for`)."""
    from core.database import Board, Card
    ref = str(card_id or "").strip()
    card = db.query(Card).filter(Card.id == ref).first()
    if card is None:
        m = re.fullmatch(r"([A-Za-z0-9]{1,%d})-(\d{1,7})" % KEY_MAX, ref)
        if m:
            for b in db.query(Board).filter(Board.key == m.group(1).upper()).all():
                if role_of(b, actor.person):
                    card = db.query(Card).filter(Card.board_id == b.id,
                                                 Card.number == int(m.group(2))).first()
                    if card is not None:
                        break
    if card is None:
        raise BoardRefused("That card isn't on one of your boards.", 404)
    board = board_for(db, actor, card.board_id, need=need, read=(card,), hold=hold)
    return card, board


# ── the feed ─────────────────────────────────────────────────────────────────

def _next(db, board, counter: str) -> int:
    """The board's next number of one kind, taken in the database in one step:
    two changes at the same moment each get their own, where counting up from
    what each had read gave both the same one and refused the second. Said to
    the connection, because a goal's change is followed while a flush runs."""
    from sqlalchemy import func, inspect, select
    from sqlalchemy.orm.attributes import set_committed_value
    if not inspect(board).persistent:       # it is being made, so nobody else has it
        setattr(board, counter, int(getattr(board, counter) or 0) + 1)
        return getattr(board, counter)
    table, conn = type(board).__table__, db.connection()
    count = table.c[counter]
    conn.execute(table.update().where(table.c.id == board.id).values({counter: func.coalesce(count, 0) + 1}))
    number = int(conn.execute(select(count).where(table.c.id == board.id)).scalar_one())
    set_committed_value(board, counter, number)
    return number


def record(db, board, card, kind: str, actor: Actor, /, **data) -> Any:
    """One event on the board's feed: its activity tab, audit trail and live
    feed. `seq` counts per board, so a watcher asks for what came after."""
    from core.database import CardEvent
    _next(db, board, "seq")
    ev = CardEvent(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner,
                   card_id=getattr(card, "id", None), seq=board.seq, kind=kind,
                   actor=actor.name, data=json.dumps(data, default=str) if data else None)
    db.add(ev)
    return ev


def events_since(db, actor: Actor, board_id: Any, since: Any = 0, *, card_id: Any = None,
                 limit: int = 200) -> Dict[str, Any]:
    from core.database import CardEvent
    board = board_for(db, actor, board_id)
    try:
        after = max(0, int(since or 0))
    except (TypeError, ValueError):
        after = 0
    q = db.query(CardEvent).filter(CardEvent.board_id == board.id, CardEvent.seq > after)
    if card_id:
        q = q.filter(CardEvent.card_id == str(card_id))
    rows = q.order_by(CardEvent.seq).limit(max(1, min(int(limit), 500))).all()
    return {"seq": int(board.seq or 0),
            "events": [{"seq": e.seq, "card_id": e.card_id, "kind": e.kind, "actor": e.actor,
                        "data": json.loads(e.data) if e.data else {},
                        "at": _iso(e.created_at)} for e in rows]}


# ── boards ───────────────────────────────────────────────────────────────────

def _no_agents(actor: Actor, what: str) -> None:
    if actor.is_agent:
        raise BoardRefused(f"Only a person {what}.", 403)


def _unique_key(db, owner: str, key: str, *, skip: Optional[str] = None) -> str:
    from core.database import Board
    base = re.sub(r"[^A-Z0-9]", "", key.upper())[:KEY_MAX] or "BRD"
    taken = {b.key for b in db.query(Board.key, Board.id).filter(_owned(Board, owner)).all()
             if b.id != skip}
    if base not in taken:
        return base
    for n in range(2, 100):
        k = f"{base[:KEY_MAX - len(str(n))]}{n}"
        if k not in taken:
            return k
    raise BoardRefused("Pick a different short key for this board.")


def create_board(db, actor: Actor, *, name: Any, key: Any = None, project_path: Any = None,
                 guidance: Any = None, autopilot: Any = None, budget_tokens: Any = None,
                 method: Any = None, sprint_days: Any = None):
    """A board with the six standard columns. An agent may make one for its
    person (a new project's board), always on Suggest."""
    from core.database import Board, BoardColumn
    if not actor.person:
        raise BoardRefused("Boards belong to a signed-in person.", 403)
    name = _line(name, NAME_MAX, "A board's name", required=True)
    key = _unique_key(db, actor.person, _line(key, KEY_MAX, "A board's key") or _key_from(name))
    mode = "suggest" if actor.is_agent else _one_of(autopilot, AUTOPILOT, "Auto-start", "suggest")
    budget = None if actor.is_agent else _budget(budget_tokens)
    board = Board(id=str(uuid.uuid4()), owner=actor.person, key=key, name=name,
                  project_path=_line(project_path, 400, "A project"),
                  guidance=_text(guidance, TEXT_MAX, "A board's guidance"),
                  autopilot=mode, budget_tokens=budget, members="[]", next_number=1, seq=0,
                  sprint_days=P._days(sprint_days, P.SPRINT_DAYS, "A sprint") if sprint_days else None)
    db.add(board)
    for i, kind in enumerate(COLUMN_KINDS):
        db.add(BoardColumn(id=str(uuid.uuid4()), board_id=board.id, owner=actor.person,
                           name=COLUMN_WORDS[kind], kind=kind, position=i,
                           wip_limit=None))
    record(db, board, None, "board_created", actor, name=name)
    db.flush()
    if method:
        P.set_method(db, actor, board, method)      # `B2710`
    return board


def _budget(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    from src.apollo import budget as B
    return B.check_person_budget(value)


def update_board(db, actor: Actor, board_id: Any, fields: Dict[str, Any]):
    _no_agents(actor, "changes a board's settings")
    fields = fields if isinstance(fields, dict) else {}
    unknown = set(fields) - {"name", "key", "project_path", "guidance", "autopilot",
                             "budget_tokens", "members", "archived", "group_id",
                             "method", "sprint_days"}
    if unknown:
        raise BoardRefused(f"A board has no {sorted(unknown)[0]} to change.")
    need = "owner" if ({"members", "archived", "group_id"} & set(fields)) else "admin"
    board = board_for(db, actor, board_id, need=need)
    changed = {}
    if "name" in fields:
        board.name = changed["name"] = _line(fields["name"], NAME_MAX, "A board's name", required=True)
    if "key" in fields:
        board.key = changed["key"] = _unique_key(
            db, board.owner, _line(fields["key"], KEY_MAX, "A board's key", required=True), skip=board.id)
    if "project_path" in fields:
        board.project_path = changed["project_path"] = _line(fields["project_path"], 400, "A project")
    if "guidance" in fields:
        board.guidance = _text(fields["guidance"], TEXT_MAX, "A board's guidance")
        changed["guidance"] = True
    if "autopilot" in fields:
        board.autopilot = changed["autopilot"] = _one_of(fields["autopilot"], AUTOPILOT, "Auto-start")
    if "budget_tokens" in fields:
        board.budget_tokens = changed["budget_tokens"] = _budget(fields["budget_tokens"])
    if "members" in fields:
        _set_members(db, actor, board, _members(fields["members"], board.owner))
        changed["members"] = [m["name"] for m in members_of(board)]
    if "archived" in fields:
        board.archived = changed["archived"] = bool(fields["archived"])
    if "group_id" in fields:
        board.group_id = changed["group_id"] = _own_group(db, actor, fields["group_id"])
    if "sprint_days" in fields:
        board.sprint_days = changed["sprint_days"] = P._days(fields["sprint_days"], P.SPRINT_DAYS, "A sprint")
    if "method" in fields:
        changed["method"] = P.set_method(db, actor, board, fields["method"])     # `B2710`
    board.updated_at = utcnow_naive()
    record(db, board, None, "board_changed", actor, **changed)
    return board


def _own_group(db, actor: Actor, group_id: Any) -> Optional[str]:
    """A group the acting person is in now and that is open, by id; None for
    none. Anyone else's group is "not found", as a group is to outsiders."""
    if group_id in (None, ""):
        return None
    from src.groups import groups_of
    gid = str(group_id)
    if gid not in groups_of(account_id_of(actor.person)):
        raise BoardRefused("That isn't a group you're in.", 404)
    return gid


def _set_members(db, actor: Actor, board, wanted: List[Dict[str, str]]) -> None:
    """Make the board's grants match `wanted`: give or change each, revoke the
    rest. A member is an account (a name with none is refused) or a group
    the owner is in (`B2556`)."""
    owner_id = _board_owner_id(board)
    who = []
    for m in wanted:
        if m.get("group"):
            who.append(("group", _own_group(db, actor, m["group"]), m["role"]))
            continue
        aid = account_id_of(m["name"])
        if not aid:
            raise BoardRefused(f"There is no account named “{m['name'][:60]}” on this Pantheon.")
        who.append(("account", aid, m["role"]))
    keep = set()
    for kind, pid, role in who:
        try:
            row = grants.give(db, kind="board", ref=board.id, owner_id=owner_id, principal_id=pid,
                              principal_kind=kind, role=_GRANT_ROLE[role], by=actor.person,
                              label=board.name, cap=MEMBERS_MAX)
        except grants.GrantRefused as e:
            raise BoardRefused(e.sentence, e.status)
        keep.add(row.id)
    for g in grants.on(db, "board", board.id, owner_id=owner_id):
        if g.id not in keep:
            grants.take_back(db, g, by=actor.person)
    db.flush()


def _members(value: Any, owner: str) -> List[Dict[str, str]]:
    if not isinstance(value, (list, tuple)):
        raise BoardRefused("Members are a list of {name, role}.")
    out, seen = [], set()
    for m in value:
        if not isinstance(m, dict):
            raise BoardRefused("Each member is {name, role}, or {group, role} for a group.")
        role = _one_of(m.get("role"), ROLES, "A member's role", "editor")
        if m.get("group"):
            gid = _line(m.get("group"), 64, "A group", required=True)
            if ("group", gid) not in seen:
                seen.add(("group", gid))
                out.append({"group": gid, "role": role})
            continue
        name = _line(m.get("name"), 120, "A member's name", required=True)
        if name == owner or name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "role": role})
    if len(out) > MEMBERS_MAX:
        raise BoardRefused(f"A board is shared with {MEMBERS_MAX} people at most.")
    return out


def add_column(db, actor: Actor, board_id: Any, *, name: Any, kind: Any = None,
               wip_limit: Any = None, after: Any = None):
    from core.database import BoardColumn
    _no_agents(actor, "changes a board's columns")
    board = board_for(db, actor, board_id, need="admin")
    name = _line(name, 40, "A column's name", required=True)
    kind = _one_of(kind, COLUMN_KINDS, "A column's kind", "backlog")
    cols = columns_of(db, board)
    pos = len(cols)
    if after:
        anchor = column_for(db, board, after)
        pos = anchor.position + 1
        for c in cols:
            if c.position >= pos:
                c.position += 1
    col = BoardColumn(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner, name=name,
                      kind=kind, wip_limit=_wip(wip_limit), position=pos)
    db.add(col)
    record(db, board, None, "column_added", actor, column=name, kind=kind)
    db.flush()
    return col


def _wip(value: Any) -> Optional[int]:
    if value in (None, "", 0, "0"):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise BoardRefused("A WIP limit is a whole number.")
    if n < 1 or n > 999:
        raise BoardRefused("A WIP limit is between 1 and 999, or none.")
    return n


def update_column(db, actor: Actor, board_id: Any, column_id: Any, fields: Dict[str, Any]):
    _no_agents(actor, "changes a board's columns")
    board = board_for(db, actor, board_id, need="admin")
    col = column_for(db, board, column_id)
    fields = fields if isinstance(fields, dict) else {}
    unknown = set(fields) - {"name", "kind", "wip_limit", "position"}
    if unknown:
        raise BoardRefused(f"A column has no {sorted(unknown)[0]} to change.")
    if "name" in fields:
        col.name = _line(fields["name"], 40, "A column's name", required=True)
    if "kind" in fields:
        kind = _one_of(fields["kind"], COLUMN_KINDS, "A column's kind")
        if col.kind != kind and sum(1 for c in columns_of(db, board) if c.kind == col.kind) < 2:
            raise BoardRefused(f"This is the board's only {COLUMN_WORDS[col.kind]} column, "
                               "so it keeps its kind.", 409)
        col.kind = kind
    if "wip_limit" in fields:
        col.wip_limit = _wip(fields["wip_limit"])
    if "position" in fields:
        cols = [c for c in columns_of(db, board) if c.id != col.id]
        try:
            at = max(0, min(int(fields["position"]), len(cols)))
        except (TypeError, ValueError):
            raise BoardRefused("A position is a whole number.")
        cols.insert(at, col)
        for i, c in enumerate(cols):
            c.position = i
    record(db, board, None, "column_changed", actor, column=col.name)
    return col


def remove_column(db, actor: Actor, board_id: Any, column_id: Any) -> None:
    """Only an empty column goes, and never the last of its kind."""
    from core.database import Card
    _no_agents(actor, "changes a board's columns")
    board = board_for(db, actor, board_id, need="admin")
    col = column_for(db, board, column_id)
    if db.query(Card).filter(Card.column_id == col.id, Card.archived == False).count():  # noqa: E712
        raise BoardRefused("Move this column's cards out first.", 409)
    if sum(1 for c in columns_of(db, board) if c.kind == col.kind) < 2:
        raise BoardRefused(f"A board keeps one {COLUMN_WORDS[col.kind]} column.", 409)
    db.delete(col)
    record(db, board, None, "column_removed", actor, column=col.name)


# ── cards ────────────────────────────────────────────────────────────────────

def _open_in(db, col) -> int:
    """Cards in a column. An epic isn't in one: its stories are (`B2710`)."""
    from core.database import Card
    return db.query(Card).filter(Card.column_id == col.id, Card.archived == False,  # noqa: E712
                                 Card.kind != "epic").count()


def _check_wip(db, col, *, moving_in: bool = True) -> None:
    if moving_in and col.wip_limit and _open_in(db, col) >= col.wip_limit:
        raise BoardRefused(f"{col.name} is at its limit of {col.wip_limit}. Finish or move a card "
                           "out of it first, or raise its limit.", 409)


def _bottom_rank(db, col) -> float:
    from core.database import Card
    from sqlalchemy import func
    top = db.query(func.max(Card.rank)).filter(Card.column_id == col.id).scalar()
    return float(top or 0.0) + RANK_STEP


def _title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))


def duplicate_of(db, board, title: str, *, skip: Optional[str] = None):
    """An open card on the board with the same title, in its words."""
    from core.database import Card
    want = _title_key(title)
    if not want:
        return None
    done = {c.id for c in columns_of(db, board) if c.kind == "done"}
    for c in (db.query(Card).filter(Card.board_id == board.id, Card.archived == False)  # noqa: E712
              .all()):
        if c.id != skip and c.column_id not in done and _title_key(c.title) == want:
            return c
    return None


def _agent_rate(db, board, actor: Actor) -> None:
    from core.database import Card
    since = utcnow_naive() - timedelta(hours=1)
    n = (db.query(Card).filter(Card.board_id == board.id, Card.created_by == actor.name,
                               Card.created_at >= since).count())
    if n >= AGENT_CARDS_PER_HOUR:
        raise BoardRefused(f"You've filed {n} cards on this board in the last hour, the most an "
                           "agent may. Put the rest in one card's notes.", 429)


def add_card(db, actor: Actor, board_id: Any, *, title: Any, body: Any = None, kind: Any = None,
             priority: Any = None, labels: Any = None, column: Any = None, parent: Any = None,
             acceptance: Any = None, source: Any = None, source_ref: Any = None, due: Any = None,
             assignee: Any = None, stage: Any = None, points: Any = None, starts: Any = None,
             planned: bool = False):
    """A new card. A person's lands where they say (Backlog by default); an
    agent's always lands in the Inbox, for a person or Apollo to sort.
    `planned` is `planning.plan_epic` filing one of an epic's stories: the
    plan was counted once for all of them, and its `stage` is an id it read."""
    from core.database import Card
    board = board_for(db, actor, board_id, need="editor")
    title = _line(title, TITLE_MAX, "A card's title", required=True)
    dup = duplicate_of(db, board, title)
    if actor.is_agent:
        if dup is not None:
            raise BoardRefused(f"{board.key}-{dup.number} is already open with that title. "
                               "Comment on it instead of filing it again.", 409)
        if not planned:
            _agent_rate(db, board, actor)
        col = column_for(db, board, "inbox")
        origin = "apollo" if actor.is_apollo else "agent"
    else:
        col = column_for(db, board, column, default="backlog")
        if col.kind == "done":
            raise BoardRefused("A new card starts before Done.")
        origin = "person"
    if source:
        origin = _one_of(source, SOURCES, "A card's source")
        if actor.is_agent and origin == "person":
            origin = "agent"
    kind = _one_of(kind, CARD_KINDS, "A card's kind", "task")
    if kind != "epic":
        _check_wip(db, col)
    parent_card = None
    if parent:
        parent_card, pboard = card_for(db, actor, parent)
        if pboard.id != board.id:
            raise BoardRefused("A sub-card lives on its parent's board.", 409)
        if kind == "epic":
            raise BoardRefused("An epic isn't inside another card.", 409)
    number = _next(db, board, "next_number") - 1
    card = Card(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner, number=number,
                title=title, body=_text(body, BODY_MAX, "A card's description"),
                kind=kind,
                priority=_one_of(priority, PRIORITIES, "A priority", "none"),
                labels=json.dumps(_labels(labels)), due=_due(due), column_id=col.id,
                rank=_bottom_rank(db, col),
                assignee=None if actor.is_agent else _assignee(board, assignee),
                parent_id=parent_card.id if parent_card else None,
                acceptance=json.dumps(_acceptance(acceptance)), source=origin,
                source_ref=_line(source_ref, 400, "Where a card came from"),
                created_by=actor.name, points=P.points(points), starts=_due(starts))
    _check_dates(card)
    db.add(card)
    db.flush()
    if stage and planned:
        card.stage_id = stage
    elif stage:
        P.place(db, actor, board, card, stage)
    elif parent_card is not None and not P.is_epic(parent_card):
        card.stage_id = parent_card.stage_id        # part of a card, so in its sprint or phase
    record(db, board, card, "created", actor, number=number, title=title, column=col.kind)
    if not actor.is_agent:
        _watch(db, card, account_id_of(actor.person))
        _handed(db, actor, board, card)
    card._possible_duplicate = dup  # a person is told, not refused
    return card


def _check_dates(card) -> None:
    if card.starts and card.due and card.starts > card.due:
        raise BoardRefused("This card would start after it is due.")


EDIT_FIELDS = frozenset({"title", "body", "kind", "priority", "labels", "due", "assignee",
                         "acceptance", "plan", "notes", "parent_id", "branch", "pr_url", "archived",
                         "stage_id", "points", "starts"})      # `B2710`
#: What an agent writes on a card handed to it: its own working record.
WORK_FIELDS = frozenset({"acceptance", "plan", "notes", "branch", "pr_url"})
#: What Apollo sets while sorting a card that has not been handed on yet.
TRIAGE_FIELDS = frozenset({"kind", "priority", "labels", "parent_id",
                           "stage_id", "points", "starts"})    # `B2710`: planning is sorting too


def _may_work(actor: Actor, card) -> bool:
    return actor.is_agent and bool(card.delegate) and card.delegate == actor.agent


def _column_kind(db, card) -> str:
    from core.database import BoardColumn
    col = db.query(BoardColumn).filter(BoardColumn.id == card.column_id).first()
    return col.kind if col is not None else "backlog"


def update_card(db, actor: Actor, card_id: Any, fields: Dict[str, Any]):
    card, board = card_for(db, actor, card_id, need="editor")
    fields = dict(fields) if isinstance(fields, dict) else {}
    ticks_were = fields.pop("acceptance_was", None)     # the checklist the edit was made on
    unknown = set(fields) - EDIT_FIELDS
    if unknown:
        raise BoardRefused(f"A card has no {sorted(unknown)[0]} to change.")
    if actor.is_agent:
        allowed = set()
        if _may_work(actor, card):
            allowed |= WORK_FIELDS
        if actor.is_apollo and _column_kind(db, card) in TRIAGE_REACH and not card.goal_id:
            allowed |= TRIAGE_FIELDS
        barred = set(fields) - allowed
        if barred:
            raise BoardRefused(
                "An agent writes only the plan, notes, acceptance, branch and PR of a card handed "
                "to it" + (", and Apollo sorts a card that hasn't been handed on" if actor.is_apollo
                           else "") + f". {sorted(barred)[0]} is the person's.", 403)
    changed: Dict[str, Any] = {}
    if "title" in fields:
        card.title = changed["title"] = _line(fields["title"], TITLE_MAX, "A card's title", required=True)
    if "body" in fields:
        card.body = _text(fields["body"], BODY_MAX, "A card's description")
        changed["body"] = True
    if "kind" in fields:
        kind = _one_of(fields["kind"], CARD_KINDS, "A card's kind")
        P.check_kind(db, card, kind)
        card.kind = changed["kind"] = kind
    if "priority" in fields:
        card.priority = changed["priority"] = _one_of(fields["priority"], PRIORITIES, "A priority")
    if "labels" in fields:
        card.labels = json.dumps(_labels(fields["labels"]))
        changed["labels"] = _json_list(card.labels)
    if "due" in fields:
        card.due = _due(fields["due"])
        changed["due"] = _iso(card.due)
    if "starts" in fields:
        card.starts = _due(fields["starts"])
        changed["starts"] = _iso(card.starts)
    if {"due", "starts"} & set(fields):
        _check_dates(card)
    if "points" in fields:
        card.points = changed["points"] = P.points(fields["points"])
    if "assignee" in fields:
        was = card.assignee
        name = _line(fields["assignee"], 120, "An assignee")
        # Checked only when it changes, so a card held by someone the board
        # was later unshared from still saves.
        card.assignee = changed["assignee"] = name if name == was else _assignee(board, name)
        if card.assignee and card.assignee != was:
            _handed(db, actor, board, card)
    if "acceptance" in fields:
        card.acceptance = json.dumps(_acceptance(_merged_ticks(
            _acceptance(fields["acceptance"]), ticks_were, _json_list(card.acceptance))))
        changed["acceptance"] = sum(1 for a in _json_list(card.acceptance) if a.get("done"))
    if "plan" in fields:
        card.plan = _text(fields["plan"], TEXT_MAX, "A plan")
        changed["plan"] = True
    if "notes" in fields:
        card.notes = _text(fields["notes"], TEXT_MAX, "Notes")
        changed["notes"] = True
    if "parent_id" in fields:
        if fields["parent_id"]:
            parent, pboard = card_for(db, actor, fields["parent_id"])
            if pboard.id != board.id or parent.id == card.id:
                raise BoardRefused("A sub-card lives under another card on its own board.", 409)
            if P.is_epic(card):
                raise BoardRefused("An epic isn't inside another card.", 409)
            card.parent_id = parent.id
        else:
            card.parent_id = None
        changed["parent_id"] = card.parent_id
    if "branch" in fields:
        card.branch = changed["branch"] = _line(fields["branch"], 200, "A branch")
    if "pr_url" in fields:
        url = _line(fields["pr_url"], 400, "A pull request's address")
        if url and not re.match(r"^https?://", url):
            raise BoardRefused("A pull request's address starts with https://.")
        card.pr_url = changed["pr_url"] = url
    if "archived" in fields:
        card.archived = changed["archived"] = bool(fields["archived"])
    if "stage_id" in fields:
        changed["stage"] = P.place(db, actor, board, card, fields["stage_id"])     # `B2710`
    card.updated_at = utcnow_naive()
    record(db, board, card, "edited", actor, **changed)
    if changed.get("stage"):
        running = P.active_stage(db, board)
        if running is not None and running.id == card.stage_id:
            db.flush()
            P.feed(db, board, actor, running, [card])       # it joined a running one, so it is Ready
    return card


def _rank_between(db, col, before: Any, after: Any, moving) -> float:
    """A rank that puts the card above `before` or below `after` in `col`."""
    from core.database import Card
    rows = (db.query(Card).filter(Card.column_id == col.id, Card.archived == False,  # noqa: E712
                                  Card.id != moving.id).order_by(Card.rank).all())
    if not rows:
        return RANK_STEP
    idx = len(rows)
    ref = str(before or after or "")
    for i, r in enumerate(rows):
        if r.id == ref or f"{r.number}" == ref:
            idx = i if before else i + 1
            break
    lo = rows[idx - 1].rank if idx > 0 else rows[0].rank - 2 * RANK_STEP
    hi = rows[idx].rank if idx < len(rows) else rows[-1].rank + 2 * RANK_STEP
    if hi - lo < RANK_MIN_GAP:
        for i, r in enumerate(rows):
            r.rank = (i + 1) * RANK_STEP
        return _rank_between(db, col, before, after, moving)
    return (lo + hi) / 2.0


def move_card(db, actor: Actor, card_id: Any, column: Any, *, before: Any = None, after: Any = None):
    card, board = card_for(db, actor, card_id, need="editor")
    col = column_for(db, board, column)
    here = _column_kind(db, card)
    if actor.is_agent:
        if _may_work(actor, card):
            if col.kind not in AGENT_REACH:
                raise BoardRefused("An agent moves its card between Ready, In progress and Review. "
                                   "Done is the person's call.", 403)
        elif actor.is_apollo and not card.goal_id and here in TRIAGE_REACH and col.kind in TRIAGE_REACH:
            pass
        else:
            raise BoardRefused("An agent moves only the cards handed to it.", 403)
    if col.kind == "done" and actor.is_agent:
        raise BoardRefused("Done is the person's call.", 403)
    P.check_close(db, card, col.kind)                       # `B2710`
    if col.kind in ("in_progress", "review", "done") and col.id != card.column_id:
        why = P.shut(db, board, card)
        if why:
            raise BoardRefused(why, 409)
    _check_wip(db, col, moving_in=col.id != card.column_id and not P.is_epic(card))
    from_name = here
    card.rank = _rank_between(db, col, before, after, card)
    card.column_id = col.id
    if col.kind == "done":
        card.done_at = utcnow_naive()
        card.flag = None
    elif card.done_at is not None:
        card.done_at = None
    card.updated_at = utcnow_naive()
    record(db, board, card, "moved", actor, **{"from": from_name, "to": col.kind, "column": col.name})
    return card


def comment(db, actor: Actor, card_id: Any, body: Any, *, reply_to: Any = None):
    from core.database import CardComment
    card, board = card_for(db, actor, card_id, need="commenter")   # `B2556`
    text = _text(body, COMMENT_MAX, "A comment")
    if not text:
        raise BoardRefused("A comment needs some words.")
    row = CardComment(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner, card_id=card.id,
                      author=actor.name, body=text,
                      reply_to=str(reply_to) if reply_to else None)
    db.add(row)
    record(db, board, card, "commented", actor, comment=row.id)
    told = _tell_mentioned(db, actor, board, card, text)
    me = account_id_of(actor.person)
    if not actor.is_agent:
        _watch(db, card, me)
    _tell_watchers(db, actor, board, card, text, skip=set(told) | ({me} if not actor.is_agent else set()))
    return row


def _who_acts(actor: Actor) -> str:
    return f"{actor.agent} for {actor.person}" if actor.is_agent else actor.person


def _tell_mentioned(db, actor: Actor, board, card, text: str) -> List[str]:
    """`B2555`. Each person named with `@` who can open the board hears of it.
    Returns who was told."""
    from src import mentions, notifications
    ids = mentions.mentioned(text, can_open=lambda name: role_of(board, name) is not None)
    if not ids:
        return []
    ref = f"{board.key}-{card.number}"
    notifications.queue(db, ids, kind="mention", actor_id=account_id_of(actor.person),
                        title=f"{_who_acts(actor)} mentioned you on {ref}: {card.title}"[:200], body=text,
                        link=f"#/boards/{board.id}/{ref}", subject=f"board:{board.id}:{card.id}")
    return list(ids)


# ── who hears of a card (`B2556`) ───────────────────────────────────────────

def _assignee(board, value: Any) -> Optional[str]:
    """A card's assignee: someone the board is shared with, or nobody."""
    name = _line(value, 120, "An assignee")
    if name and role_of(board, name) is None:
        raise BoardRefused(f"“{name[:60]}” isn't on this board. Share it with them first, "
                           "then hand them the card.", 409)
    return name


def watcher_ids(db, card) -> List[str]:
    from core.database import CardWatcher
    return [r[0] for r in db.query(CardWatcher.account_id).filter(CardWatcher.card_id == card.id)
            .order_by(CardWatcher.id).all()]


def _watch(db, card, account_id: Optional[str]) -> None:
    from core.database import CardWatcher
    if not account_id:
        return
    pending = any(isinstance(o, CardWatcher) and o.card_id == card.id and o.account_id == account_id
                  for o in db.new)
    if pending or (db.query(CardWatcher.id).filter(CardWatcher.card_id == card.id,
                                                   CardWatcher.account_id == account_id).first()):
        return
    db.add(CardWatcher(card_id=card.id, board_id=card.board_id, account_id=account_id))


def watch(db, actor: Actor, card_id: Any, on: bool = True):
    """Start or stop hearing about a card. Anyone who can open it may."""
    from core.database import CardWatcher
    _no_agents(actor, "watches a card")
    card, board = card_for(db, actor, card_id)
    me = account_id_of(actor.person)
    if on:
        _watch(db, card, me)
    else:
        db.query(CardWatcher).filter(CardWatcher.card_id == card.id,
                                     CardWatcher.account_id == me).delete(synchronize_session=False)
    return card


def forget_watching(account_id: Optional[str]) -> int:
    """An account was erased: it watches nothing any more."""
    from core.database import CardWatcher, SessionLocal
    if not account_id:
        return 0
    db = SessionLocal()
    try:
        n = db.query(CardWatcher).filter(CardWatcher.account_id == account_id).delete(synchronize_session=False)
        db.commit()
        return int(n or 0)
    finally:
        db.close()


def watching_export(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """The cards this account watches, for its data export."""
    from core.database import Board, Card, CardWatcher, SessionLocal
    if not account_id:
        return []
    db = SessionLocal()
    try:
        rows = (db.query(CardWatcher, Card, Board).join(Card, Card.id == CardWatcher.card_id)
                .join(Board, Board.id == CardWatcher.board_id)
                .filter(CardWatcher.account_id == account_id).order_by(CardWatcher.id).all())
        return [{"card": f"{b.key}-{c.number}", "title": c.title, "board": b.name,
                 "since": _iso(w.created_at)} for w, c, b in rows]
    finally:
        db.close()


def _can_open(db, board, account_id: str) -> bool:
    return grants.resolve(db, account_id, "board", board.id, owner_id=_board_owner_id(board)) is not None


def _tell_watchers(db, actor: Actor, board, card, text: str, *, skip: set) -> None:
    """Everyone watching the card who can still open the board hears of a
    comment, but not twice (a mention said it) and not the one who wrote it."""
    from src import notifications
    ids = [a for a in watcher_ids(db, card) if a not in skip and _can_open(db, board, a)]
    if not ids:
        return
    ref = f"{board.key}-{card.number}"
    notifications.queue(db, ids, kind="comment", actor_id=account_id_of(actor.person),
                        title=f"{_who_acts(actor)} commented on {ref}: {card.title}"[:200], body=text,
                        link=f"#/boards/{board.id}/{ref}", subject=f"board:{board.id}:{card.id}")


def _handed(db, actor: Actor, board, card) -> None:
    """The card's new assignee watches it, and hears of it unless they took
    it themselves."""
    from src import notifications
    them = account_id_of(card.assignee) if card.assignee else None
    if not them:
        return
    _watch(db, card, them)
    if card.assignee == actor.person and not actor.is_agent:
        return
    ref = f"{board.key}-{card.number}"
    notifications.queue(db, [them], kind="assigned", actor_id=account_id_of(actor.person),
                        title=f"{_who_acts(actor)} handed you {ref}: {card.title}"[:200],
                        link=f"#/boards/{board.id}/{ref}", subject=f"board:{board.id}:{card.id}")


def link(db, actor: Actor, card_id: Any, other_id: Any, kind: Any = "relates"):
    from core.database import CardLink
    card, board = card_for(db, actor, card_id, need="editor")
    other, oboard = card_for(db, actor, other_id)
    if oboard.id != board.id:
        raise BoardRefused("Cards are linked on one board.", 409)
    if other.id == card.id:
        raise BoardRefused("A card can't be linked to itself.")
    kind = _one_of(kind, LINK_KINDS, "A link")
    exists = (db.query(CardLink).filter(CardLink.card_id == card.id, CardLink.other_id == other.id,
                                        CardLink.kind == kind).first())
    if exists is None:
        exists = CardLink(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner,
                          card_id=card.id, other_id=other.id, kind=kind)
        db.add(exists)
        record(db, board, card, "linked", actor, other=other.id, kind=kind)
    return exists


def claim(db, actor: Actor, card_id: Any):
    """An agent takes a Ready card no one holds; a person makes it theirs."""
    card, board = card_for(db, actor, card_id, need="editor")
    if actor.is_agent:
        if P.is_epic(card):
            raise BoardRefused("An epic is worked through its stories; claim one of those.", 409)
        why = P.shut(db, board, card)
        if why:
            raise BoardRefused(why, 409)
        if card.delegate and card.delegate != actor.agent:
            raise BoardRefused("Another agent holds this card.", 409)
        if card.goal_id:
            raise BoardRefused("This card is an Apollo goal's; its lead works it.", 409)
        if _column_kind(db, card) not in ("ready", "backlog"):
            raise BoardRefused("An agent claims a card from Ready or Backlog.", 409)
        card.delegate = actor.agent
    else:
        card.assignee = actor.person
        _watch(db, card, account_id_of(actor.person))
    record(db, board, card, "claimed", actor)
    return card


def release(db, actor: Actor, card_id: Any):
    card, board = card_for(db, actor, card_id, need="editor")
    if actor.is_agent:
        if card.delegate != actor.agent:
            raise BoardRefused("You don't hold this card.", 409)
        card.delegate = None
        card.flag = None
        if _column_kind(db, card) == "in_progress":
            ready = column_for(db, board, "ready")
            card.column_id = ready.id
            card.rank = _bottom_rank(db, ready)
    else:
        card.assignee = None
    record(db, board, card, "released", actor)
    return card


# ── reading ──────────────────────────────────────────────────────────────────

def card_dict(card, board, *, column=None, goal=None, progress=None,
              comments: Optional[list] = None, links: Optional[list] = None) -> Dict[str, Any]:
    acc = _json_list(card.acceptance)
    out = {
        "id": card.id, "board_id": card.board_id, "ref": f"{board.key}-{card.number}",
        "number": card.number, "title": card.title, "body": card.body, "kind": card.kind,
        "priority": card.priority, "labels": _json_list(card.labels), "due": _iso(card.due),
        "column_id": card.column_id, "column": getattr(column, "kind", None), "rank": card.rank,
        "assignee": card.assignee, "delegate": card.delegate, "parent_id": card.parent_id,
        "acceptance": acc, "acceptance_done": sum(1 for a in acc if a.get("done")),
        "plan": card.plan, "notes": card.notes,
        "proposal": json.loads(card.proposal) if card.proposal else None,
        "source": card.source, "source_ref": card.source_ref, "goal_id": card.goal_id,
        "branch": card.branch, "pr_url": card.pr_url, "flag": card.flag,
        "created_by": card.created_by, "archived": bool(card.archived),
        "created_at": _iso(card.created_at), "updated_at": _iso(card.updated_at),
        "done_at": _iso(card.done_at),
        "stage_id": card.stage_id, "points": card.points, "starts": _iso(card.starts),     # `B2710`
    }
    if goal is not None:
        from src.apollo.tasks import STATE_WORDS, ASK_KINDS
        p = progress or {}
        out["goal"] = {"id": goal.id, "state": goal.state, "state_words": STATE_WORDS.get(goal.state),
                       "question": None if goal.sealed else goal.question,
                       "ask_kind": goal.ask_kind, "ask_words": ASK_KINDS.get(goal.ask_kind or ""),
                       "next_step": None if goal.sealed else goal.next_step,
                       "outcome": None if goal.sealed else goal.outcome,
                       "lead_agent": goal.lead_agent, "sealed": bool(goal.sealed),
                       "plan": None if goal.sealed else p.get("plan"),
                       "steps": [] if goal.sealed else p.get("steps") or [],
                       "tokens": int((p.get("tokens_in") or 0) + (p.get("tokens_out") or 0)),
                       "spent_tokens": int(goal.spent_tokens or 0)}
    if comments is not None:
        out["comments"] = [{"id": c.id, "author": c.author, "body": c.body, "reply_to": c.reply_to,
                            "at": _iso(c.created_at)} for c in comments]
    if links is not None:
        out["links"] = links
    return out


def board_dict(board, actor: Actor, columns: list, counts: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    role = role_of(board, actor.person)
    return {"id": board.id, "key": board.key, "name": board.name, "owner": board.owner,
            "role": role, "project_path": board.project_path, "guidance": board.guidance,
            "autopilot": board.autopilot, "budget_tokens": board.budget_tokens,
            "members": members_of(board) if role in ("owner", "admin") else [],
            "group": _group_ref(board) if role in ("owner", "admin") else None,
            "seq": int(board.seq or 0), "archived": bool(board.archived),
            "method": P.method_of(board), "sprint_days": P.sprint_days(board),       # `B2710`
            "columns": [{"id": c.id, "name": c.name, "kind": c.kind, "wip_limit": c.wip_limit,
                         "position": c.position, "count": (counts or {}).get(c.id, 0)}
                        for c in columns],
            "created_at": _iso(board.created_at), "updated_at": _iso(board.updated_at)}


def _group_ref(board) -> Optional[Dict[str, Any]]:
    """The group whose budget the board spends, as its owner and admins see
    it (`B2556`): its id, its name, and whether it is spending it now."""
    gid = getattr(board, "group_id", None)
    if not gid:
        return None
    db = _session(board)
    from src import group_budget
    live = group_budget.group_of_board(db, board) if db is not None else None
    return {"id": gid, "name": _group_name(db, gid) or "A group", "spending": live is not None}


def assignable(db, board) -> List[str]:
    """Who a card may be handed to: the owner, everyone it is shared with,
    and everyone in a group it is shared with, by name."""
    from core.database import Group, GroupMember
    names = [board.owner]
    for g in _grants_on(board):
        # A group's members now, as the resolver reads them: an archived
        # group reaches no one.
        ids = [g.principal_id] if g.principal_kind == "account" else [
            r[0] for r in db.query(GroupMember.account_id).join(Group, Group.id == GroupMember.group_id)
            .filter(GroupMember.group_id == g.principal_id, GroupMember.left_at.is_(None),
                    Group.archived_at.is_(None)).all()]
        for aid in ids:
            name = grants.name_of(aid)
            if name and name not in names:
                names.append(name)
    return names


def _goals_for(db, cards) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    ids = [c.goal_id for c in cards if c.goal_id]
    if not ids:
        return {}, {}
    from core.database import ApolloTask
    from src.apollo import progress
    goals = {t.id: t for t in db.query(ApolloTask).filter(ApolloTask.id.in_(ids)).all()}
    kept = progress.for_tasks(db, list(goals))
    for tid, p in kept.items():
        if p and p.get("plan") and not p.get("steps"):
            p["steps"] = progress.steps(p.get("plan"))
    return goals, kept


def view(db, actor: Actor, board_id: Any, *, include_done: bool = True,
         include_archived: bool = False) -> Dict[str, Any]:
    """The board, its columns and its cards, each bound card with its goal."""
    from core.database import Card
    board = board_for(db, actor, board_id)
    cols = columns_of(db, board)
    by_id = {c.id: c for c in cols}
    q = db.query(Card).filter(Card.board_id == board.id)
    if not include_archived:
        q = q.filter(Card.archived == False)  # noqa: E712
    cards = everything = q.order_by(Card.rank).all()
    if not include_done:
        done = {c.id for c in cols if c.kind == "done"}
        cards = [c for c in cards if c.column_id not in done]
    counts: Dict[str, int] = {}
    for c in cards:
        if not c.archived and not P.is_epic(c):
            counts[c.column_id] = counts.get(c.column_id, 0) + 1
    goals, kept = _goals_for(db, cards)
    out = board_dict(board, actor, cols, counts)
    out["cards"] = [card_dict(c, board, column=by_id.get(c.column_id), goal=goals.get(c.goal_id),
                              progress=kept.get(c.goal_id)) for c in cards]
    _plan_into(db, board, cols, everything, goals, out)
    return out


def _plan_into(db, board, cols, cards, goals, out: Dict[str, Any]) -> None:
    """`B2710`. The board's sprints or phases, its usual pace, what its plan
    waits on, and each epic's progress. `cards` is every card, Done ones too,
    whatever the view shows."""
    kinds = {c.id: c.kind for c in cols}
    out["stages"] = P.stage_dicts(db, board, cards, cols)
    out["pace"] = P.pace(P.stages_of(db, board))
    out["waits"] = P.waits(db, board)
    under: Dict[str, List[Any]] = {}
    for c in cards:
        if c.parent_id:
            under.setdefault(c.parent_id, []).append(c)
    epics = {c.id: c for c in cards if P.is_epic(c)}
    for d in out["cards"]:
        e = epics.get(d["id"])
        if e is not None:
            goal = goals.get(e.goal_id)
            d["epic"] = P.epic_dict(e, under.get(e.id, []), kinds, goal_state=getattr(goal, "state", None))


def card_view(db, actor: Actor, card_id: Any) -> Dict[str, Any]:
    from core.database import BoardColumn, Card, CardComment, CardLink
    card, board = card_for(db, actor, card_id)
    col = db.query(BoardColumn).filter(BoardColumn.id == card.column_id).first()
    goals, kept = _goals_for(db, [card])
    comments = (db.query(CardComment).filter(CardComment.card_id == card.id)
                .order_by(CardComment.created_at).all())
    rows = (db.query(CardLink).filter((CardLink.card_id == card.id) | (CardLink.other_id == card.id))
            .all())
    other_ids = {r.other_id if r.card_id == card.id else r.card_id for r in rows}
    others = {c.id: c for c in db.query(Card).filter(Card.id.in_(other_ids)).all()} if other_ids else {}
    links = []
    for r in rows:
        mine = r.card_id == card.id
        o = others.get(r.other_id if mine else r.card_id)
        if o is None:
            continue
        kind = r.kind if mine else {"blocks": "blocked_by", "duplicates": "duplicated_by"}.get(r.kind, r.kind)
        links.append({"kind": kind, "card_id": o.id, "ref": f"{board.key}-{o.number}", "title": o.title})
    subs = (db.query(Card).filter(Card.parent_id == card.id, Card.archived == False)  # noqa: E712
            .order_by(Card.number).all())
    out = card_dict(card, board, column=col, goal=goals.get(card.goal_id), progress=kept.get(card.goal_id),
                    comments=comments, links=links)
    kinds = {c.id: c.kind for c in columns_of(db, board)}
    out["sub_cards"] = [{"id": s.id, "ref": f"{board.key}-{s.number}", "title": s.title,
                         "kind": s.kind, "column": kinds.get(s.column_id), "points": s.points,
                         "stage_id": s.stage_id, "goal_id": s.goal_id, "source": s.source} for s in subs]
    if P.is_epic(card):             # `B2710`
        out["epic"] = P.epic_dict(card, subs, kinds, goal_state=getattr(goals.get(card.goal_id), "state", None))
    elif card.parent_id:
        parent = db.query(Card).filter(Card.id == card.parent_id).first()
        if parent is not None:
            out["parent"] = {"id": parent.id, "ref": f"{board.key}-{parent.number}", "title": parent.title,
                             "kind": parent.kind}
    out["shut"] = P.shut(db, board, card)
    from src.boards import qa as Q
    out["qa"] = Q.view(db, card)
    role = role_of(board, actor.person)
    out["board"] = {"id": board.id, "key": board.key, "name": board.name,
                    "role": role, "autopilot": board.autopilot}
    watching = watcher_ids(db, card)
    out["watching"] = account_id_of(actor.person) in watching
    out["watchers"] = len(watching)
    out["assignable"] = assignable(db, board) if _RANK.get(role or "", -1) >= _RANK["editor"] else []
    return out


def blockers(db, card) -> List[Any]:
    """Cards that block this one and are not Done yet."""
    from core.database import Card, CardLink
    ids = [r.card_id for r in db.query(CardLink).filter(CardLink.other_id == card.id,
                                                        CardLink.kind == "blocks").all()]
    if not ids:
        return []
    out = []
    for c in db.query(Card).filter(Card.id.in_(ids)).all():
        if not c.archived and _column_kind(db, c) != "done":
            out.append(c)
    return out
