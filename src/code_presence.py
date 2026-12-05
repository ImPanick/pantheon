# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who is working where in a project (`code-ide` P11, `B2331`).

The plan's third part: "A strip in the Code window lists the agents active in
the project (the chat's, its sub-tasks, outside agents, Apollo's leads) and
what each is doing. A file tab shows a badge while an agent is writing it. The
reload line names the agent."

Nothing new is tracked for it. Each line comes from what already records the
work:

  * a tool that wrote files leaves an `after` checkpoint naming its agent
    (`code_checkpoints.recent_writes`, the `Pantheon-Agent` trailer);
  * a sub-task is a `CodeChildSession` row and its fleet task
    (`code_children.children`);
  * an Apollo goal bound to the project is a `CodeGoalBinding`
    (`code_children.bound_goals`);
  * an outside agent is a live ACP session in the project
    (`code_acp.sessions`).

Everything is read for one person: their checkpoints are in their own
workstation, and every row is filtered by owner.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

#: How long a write keeps its file's tab badge and its line on the strip, in
#: seconds: long enough to be seen between two polls of the Code window.
WRITING_S = 20


def names(owner: Optional[str], ids: Iterable[Any]) -> Dict[str, str]:
    """Each agent id's words (`code_children.name_of`), once per id."""
    from src.code_children import name_of
    out: Dict[str, str] = {}
    for i in ids:
        key = str(i or "")
        if key not in out:
            out[key] = name_of(owner, key)
    return out


def named_rows(owner: Optional[str], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Checkpoint rows with `agent_name` beside each `agent`."""
    said = names(owner, (r.get("agent") for r in rows))
    return [{**r, "agent_name": said[str(r.get("agent") or "")]} for r in rows]


def named_authors(owner: Optional[str], files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A diff's files with `by` read as the agents' words, each once."""
    said = names(owner, (w.get("agent") for f in files for w in (f.get("by") or [])))
    out = []
    for f in files:
        by: List[str] = []
        for w in f.get("by") or []:
            name = said[str(w.get("agent") or "")]
            if name not in by:
                by.append(name)
        out.append({**f, "by": by})
    return out


def strip(db, owner: str, project: str, *, writes: List[Dict[str, Any]],
          acp: List[Dict[str, Any]], now: float) -> Dict[str, Any]:
    """The Code window's strip for one project: `working`, a line for each
    agent at work there, and `writing`, path -> the agent that wrote it in the
    last `WRITING_S` seconds (the tab badges and the reload line)."""
    from src.code_children import STATE_WORDS, bound_goals, name_of
    from core.database import ApolloTask, CodeChildSession

    working: List[Dict[str, Any]] = []
    writing: Dict[str, str] = {}
    seen = set()
    for w in writes:     # newest first
        who = name_of(owner, w.get("agent"))
        fresh = now - float(w.get("at") or 0) <= WRITING_S
        for path in w.get("files") or []:
            if fresh and path not in writing:
                writing[path] = who
        key = (w.get("agent") or "", w.get("session") or "")
        if key in seen:
            continue
        seen.add(key)
        files = w.get("files") or []
        doing = f"changed {files[0]}" + (f" and {len(files) - 1} more" if len(files) > 1 else "") \
            if files else "changed the project"
        working.append({"kind": "writer", "agent": w.get("agent") or "", "name": who,
                        "doing": doing, "at": w.get("at") or 0, "active": fresh})

    rows = (db.query(CodeChildSession)
            .filter(CodeChildSession.owner == owner, CodeChildSession.workspace == project)
            .order_by(CodeChildSession.created_at.desc()).limit(50).all())
    for r in rows:
        t = (db.query(ApolloTask)
             .filter(ApolloTask.id == r.task_id, ApolloTask.owner == owner).first())
        if t is None or t.state == "done":
            continue
        working.append({"kind": "subtask", "agent": r.agent, "name": name_of(owner, r.agent),
                        "doing": r.description or t.title,
                        "state": STATE_WORDS.get(t.state, t.state), "active": t.state == "working"})

    for g in bound_goals(db, owner, project):
        if g["state"] == "done":
            continue
        working.append({"kind": "lead", "agent": g["lead"] or "", "goal": g["goal"],
                        "name": g["lead_name"] or "Apollo",
                        "doing": g["next_step"] or g["title"], "state": g["state_words"],
                        "active": g["state"] == "working"})

    for s in acp:
        if s.get("status") == "ended":
            continue
        working.append({"kind": "outside", "agent": s.get("agent") or "", "name": s.get("name") or "",
                        "doing": "waiting for your answer" if s.get("asks") else s.get("status") or "",
                        "active": s.get("status") == "working"})
    return {"working": working, "writing": writing}
