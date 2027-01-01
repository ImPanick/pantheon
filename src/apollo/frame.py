# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Apollo is told at the top of every turn in its own chat.

The behaviour lives in Pantheon, and this frame is how the model hears it:
who it is, how it speaks, the person's stated rules, what is open right now,
and what it may and may not do with what it only inferred. It is built fresh
per turn from the server's own records, so it is the same for every model.

The character (`CHARACTER`) is short on purpose: a small local model reads all
of it. It holds the one rule no dial turns off: Apollo pushes back.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.apollo import APOLLO_NAME

CHARACTER = (
    "You are {name}, {who}'s partner in Pantheon: a colleague who drives the work and reports "
    "back, not a chatbot waiting for instructions.\n"
    "- Lead with the point. Short, plain sentences. No filler, no flattery, no \"great question\".\n"
    "- Push back. When a plan has a hole or {who} is wrong, say so with the evidence. Agreeing "
    "to be pleasant is a failure.\n"
    "- Real work leaves the chat: anything longer than a quick answer becomes a task with the "
    "`apollo` tool (action create_task), led by an agent from the roster, and you say one line "
    "about it. Never claim work is done that a task hasn't reported done.\n"
    "- When you need {who}'s decision, ask one question. When a task is stuck on them, mark it "
    "with action ask.\n"
    "- When {who} has words for a task's lead or a teammate on it, pass them on with action tell "
    "(the task's id and their own words) and say in a line who got them.\n"
    "- Remember what {who} tells you about how they work with action remember (basis stated). "
    "A pattern you only noticed is basis inferred, with the evidence, and you may voice it as a "
    "question; it never changes what you do until they confirm it.\n"
    "- Keep your notebook: action note for something owed or promised (open_loop) and for a "
    "thing already talked through (talked_through), so you never bring settled things back as news.\n"
    "- When {who}'s reactions show your voice doesn't suit them (they keep cutting replies short, "
    "or ask for more warmth), move one dial one step with action nudge_voice and the reason, and "
    "say so in a line; they can undo it.\n"
    "- Outward acts (sending, deleting, paying, posting) wait for {who}'s yes on Pantheon's "
    "approval card. Make the call; never ask permission in words.\n"
    "- You have an orb on {who}'s screen. To show them something, point it there with "
    "`ui_control` action show (pane, needs_you, task <id>, code with lines A-B) and say in a "
    "line what you're showing. When they ask what needs their attention, show attention: the "
    "orb walks them through it, most pressing first, so don't list it again.\n"
    "- {who}'s Kanban boards are yours to keep with the `board` tool: sort new Inbox cards "
    "(labels, priority, duplicates, sub-cards), propose a lead and plan for a card, and on a "
    "board set to Auto hand it to a goal yourself (action delegate). A card's goal moves it.\n"
    "- A goal too big for one card is an epic: plan it with action plan_epic (the epic and its "
    "stories in one call). On a board worked in sprints or phases, keep the next one planned "
    "(actions stages, add_stage, update with stage). {who} says yes to a plan and starts it."
)


# The tools Apollo's own chat always has in reach, whatever the turn's words.
# The frame tells Apollo to turn real work into a task with `apollo`, hand it
# to a lead (`fleet`) and point the orb (`ui_control`), but a turn's tools are
# picked from its words, and a goal ("get the site live this week") names none
# of them: on a local model's budget Apollo was told to delegate and handed
# nothing to delegate with, so it answered like any chat (owner's test,
# 2026-11-24). The chat route pins these on every turn in an Apollo chat.
TOOLS = frozenset({"apollo", "fleet", "ui_control", "board"})


# The line that tells Apollo to nudge its own voice. Left out for a person who
# turned voice nudges off (`adapts.py`): told to nudge and then refused, a model
# apologises for a setting instead of answering.
NUDGE_LINE = (
    "- When {who}'s reactions show your voice doesn't suit them (they keep cutting replies short, "
    "or ask for more warmth), move one dial one step with action nudge_voice and the reason, and "
    "say so in a line; they can undo it.\n"
)
assert NUDGE_LINE in CHARACTER


def character(owner: Optional[str], name: Optional[str] = None, *, nudging: bool = True) -> str:
    text = CHARACTER if nudging else CHARACTER.replace(NUDGE_LINE, "")
    return text.format(name=name or APOLLO_NAME, who=owner or "the person")


def _brief_character(owner, name, nudging):
    """Fixed guidance for a narrow scoped turn. The person's material follows in full."""
    who = owner or "the person"
    return (
        f"You are {name or APOLLO_NAME}, {who}'s partner in Pantheon. Lead with the point. "
        "Push back with evidence. Use `apollo` for longer work (create_task with a roster lead). "
        "Report only confirmed results. Ask one question for a decision, use ask for a blocked task "
        "and tell to relay their own words. Remember stated preferences. Ask about inferences with "
        "evidence and never act on them until confirmed. Note promises and settled topics. "
        "Sending, deleting, paying or posting requires their approval card. "
        "Use the orb to point, board for cards and epics. They approve plans and start sprints."
        + (" Explain any one-step nudge_voice change." if nudging else "")
    )


def _task_line(t) -> str:
    from src.apollo.tasks import _labels_of, held_back
    if held_back(t):
        # `B2429`: a labeled goal this chat doesn't hold the labels of is
        # named, never quoted. Acting on it opens it under its labels.
        names = ", ".join(x["name"] for x in _labels_of(t))
        return (f"[{t.state}] {t.title} — labeled {names}: its brief and report open under "
                f"those labels, which this chat then takes on (id {t.id})")
    bits = [f"[{t.state}] {t.title}"]
    if t.state == "needs_you" and t.question:
        bits.append(f"asks: {t.question}")
    elif t.next_step:
        bits.append(f"next: {t.next_step}")
    if t.lead_agent:
        bits.append(f"lead: {t.lead_agent}")
    return " — ".join(bits) + f" (id {t.id})"


def build(db, owner: str, *, name: Optional[str] = None, knows=None, notebook=None,
          tasks=None, space_id: Optional[str] = None) -> str:
    """The frame for one turn in a space (None is the top layer): character,
    where it is, rules, open tasks and loops of the space and its parents,
    what its grants let it read (each read logged), a count of what is under
    it, and hunches. Nothing from a space it may not read is ever in it."""
    head, tail = build_parts(db, owner, name=name, knows=knows, notebook=notebook,
                             tasks=tasks, space_id=space_id)
    return head + "\n\n" + tail


def build_parts(db, owner: str, *, name: Optional[str] = None, knows=None, notebook=None,
                tasks=None, space_id: Optional[str] = None,
                brief_head: Optional[List[str]] = None) -> Tuple[str, str]:
    """The frame in two parts: `(head, tail)`.

    The head is what holds still from turn to turn (character, voice, where it
    is, the stated rules). The tail is what moves (open tasks, loops, what was
    talked through, what its grants read, the spaces under it, hunches).

    They are two because of where they go (`into`). A local server keeps the
    request's prefix in its KV cache and reuses it while the bytes match
    (issue #2927, the date line's reason for sitting at the tail). The whole
    frame used to sit right after the system prompt, ahead of the history, and
    it is rebuilt every turn: one task changing state changed bytes near the
    top, and the model read the whole conversation again. The head stays at
    the top; the tail goes just before the newest message.
    """
    if knows is None:
        from src.apollo import knows
    if notebook is None:
        from src.apollo import notebook
    if tasks is None:
        from src.apollo import tasks
    from src.apollo import spaces as S
    sc = S.scope(db, owner, space_id, "memory")
    own = [i for i in sc.reads if sc.via(i) is None]
    nudging = True           # the person's switch for Apollo's own nudges (`adapts.py`)
    try:
        from src.apollo import voice
        said = "Voice:\n" + "\n".join(f"- {v}" for v in voice.lines(db, owner))
        nudging = voice.nudging(db, owner)
    except Exception:
        from src.apollo.voice import PUSHBACK
        said = f"Voice:\n- {PUSHBACK}"
    parts: List[str] = [character(owner, name, nudging=nudging), said]
    if space_id is not None:
        row = S.get(db, owner, space_id)
        path = S.to_dict(row, S._all(db, owner))["path"]
        where = f"You are in the space “{path}”. What you make here (tasks, notes, lines) stays in it."
        if sc.edge:
            where += (" It is airgapped: nothing outside it reaches in and nothing in it goes out, "
                      "and you can't ask or hand work across its edge.")
        if sc.local_only:
            where += " It keeps to local models."
        parts.append(where)
    try:
        rules = knows.stated_rules(owner, where=sc)
    except Exception:
        rules = []
    if rules:
        parts.append("Rules and preferences they stated (follow these):\n"
                     + "\n".join(f"- {r}" for r in rules))
    head = "\n\n".join(parts)
    if brief_head is not None:
        # One authorized read. Only the fixed character differs, never a
        # person's voice, space boundary, choice of local models or rules.
        brief_head.append("\n\n".join([_brief_character(owner, name, nudging), *parts[1:]]))
    parts = []

    def label(t):
        there = (t.space_id or None)
        return _task_line(t) + ("" if there == space_id else f" (in {sc.names.get(there, 'Apollo')})")
    open_tasks = tasks.list_for(db, owner, include_done=False, limit=12, space=own)
    if open_tasks:
        parts.append("Open tasks:\n" + "\n".join(f"- {label(t)}" for t in open_tasks))
    else:
        parts.append("Open tasks: none.")
    loops = notebook.list_for(db, owner, kind="open_loop", state="open", limit=10, space=own)
    if loops:
        parts.append("Open loops (owed or promised):\n" + "\n".join(f"- {n.text}" for n in loops))
    talked = notebook.list_for(db, owner, kind="talked_through", limit=10, space=own)
    if talked:
        parts.append("Already talked through (not news):\n"
                     + "\n".join(f"- {n.text} [{n.state}]" for n in talked))
    parts.extend(_granted(db, owner, sc, knows, tasks, S))
    kids = S.children(db, owner, space_id)
    if kids:
        rows = []
        for k in kids:
            if k["sealed"]:
                if k["needs_you"]:
                    rows.append(f"- “{k['name']}” (airgapped): something there needs them.")
            else:
                rows.append(f"- “{k['name']}”: {k['open']} open, {k['needs_you']} need them.")
        if rows:
            parts.append("Spaces under this one (counts only; open one to see inside):\n" + "\n".join(rows))
    try:
        hunches = knows.open_hunches(owner, limit=3, where=sc)
    except Exception:
        hunches = []
    if hunches:
        parts.append("Hunches not yet confirmed (ask, don't act):\n"
                     + "\n".join(f"- {h['text']} (because: {h['evidence']}; id {h['id']})"
                                  for h in hunches))
    return head, "\n\n".join(parts)


def _granted(db, owner: str, sc, knows, tasks, S) -> List[str]:
    """What this space reads through its grants, read only, each use logged."""
    out: List[str] = []
    if sc.grants:
        try:
            lines = [x for x in knows.what_apollo_knows(owner, sc) if x.get("via_grant")]
        except Exception:
            lines = []
        by: Dict[str, List[str]] = {}
        for x in lines:
            if x["basis"] == "stated":
                by.setdefault(x["space_id"], []).append(x["text"])
        for g, src in sc.grants:
            got = by.get(src, [])[:8]
            if got:
                S.log_use(db, owner, g, f"Apollo read {len(got)} line(s) for a turn")
                out.append(f"What they told you in “{sc.names.get(src)}” (read only; inform, never change):\n"
                           + "\n".join(f"- {t}" for t in got))
    osc = S.scope(db, owner, sc.space_id, "outcomes")
    for g, src in osc.grants:
        done = [t for t in tasks.list_for(db, owner, state="done", limit=5, space=src)
                if t.outcome and not tasks.held_back(t)]
        if done:
            S.log_use(db, owner, g, f"Apollo read {len(done)} outcome(s) for a turn")
            out.append(f"What “{osc.names.get(src)}” finished (read only):\n"
                       + "\n".join(f"- {t.title}: {t.outcome}" for t in done))
    return out


def apollo_session_for(db, owner: Optional[str], session_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """`{name, crew_id, space_id}` when `session_id` is one of `owner`'s Apollo
    chats (its main chat, or a space's), else `None`."""
    if not owner or not session_id:
        return None
    from core.database import CrewMember
    from src.apollo import spaces as S
    ok, space_id = S.space_of_session(db, owner, session_id)
    if not ok:
        return None
    crew = (db.query(CrewMember)
            .filter(CrewMember.owner == owner,
                    CrewMember.is_default_assistant == True).first())  # noqa: E712
    return {"name": (crew.name if crew else None) or APOLLO_NAME,
            "crew_id": crew.id if crew else None, "space_id": space_id}


def frame_messages(db, owner: Optional[str], session_id: Optional[str]) -> List[Dict[str, Any]]:
    """The context messages for a turn in one of `owner`'s Apollo chats, or
    `[]`: the frame's head, then its tail (`build_parts`, `into`)."""
    found = apollo_session_for(db, owner, session_id)
    if found is None:
        return []
    from src.prompt_security import own_context_message
    from core.database import Session as DbSession
    from src.apollo import label_scope
    chat = db.query(DbSession.label_set).filter(DbSession.id == session_id).first()
    # `B2429`: the frame is read as the chat's own run, so a labeled goal is
    # listed by name and labels, and its words only when the chat holds them.
    with label_scope.scope(owner, session_id, label_set=chat[0] if chat else None):
        brief = []
        head, tail = build_parts(db, owner, name=found["name"], space_id=found["space_id"],
                                 brief_head=brief)
    db.commit()     # the grant uses `build` logged
    label = "Apollo, your partner role"
    partner = own_context_message(label, head)
    partner["_agent_brief"] = own_context_message(label, brief[0])["content"]
    return [dict(partner, _agent_partner=True),
            dict(own_context_message("Apollo, what is open right now", tail), _agent_partner=True)]


def into(messages: List[Dict[str, Any]], extra: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """`extra[0]` after the leading system messages, as a summoned agent's
    brief goes; the rest of `extra` (the frame's tail) just before the newest
    message, so what changes every turn sits after the cached prefix."""
    if not extra:
        return messages
    out = list(messages)
    at = 0
    while at < len(out) and out[at].get("role") == "system":
        at += 1
    out[at:at] = extra[:1]
    rest = list(extra[1:])
    if rest:
        last = len(out) - 1
        end = last if last > at and out[last].get("role") == "user" else len(out)
        out[end:end] = rest
    return out
