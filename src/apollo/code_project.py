# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal that writes code works in a project the person watches in Code.

The owner's Keystone test (2026-12-05): "IF Apollo get's a coding task, it
must use the IDE... Loading the project in it, creating the base of the
project/file structure etc... So the user can see everything in real-time as
well. If it needs to spawn an agent for that, it should do so, as needed."
In that test the lead wrote `keystone-inc/index.html` into its own run
folder while the Code window said "No project": nothing it wrote was anywhere
the person could watch.

The Code window already has the way (`code-ide` P11, `code_children.bind_goal`):
a goal bound to a project has its lead and every teammate under it work in
that project, each write lands as a change the window shows hunk by hunk to
accept or deny (P14), and Watch mode opens each file as the agent writes it
(P15). What was missing is the binding itself, which only a person's press in
the Code window made. So when a coding goal's lead starts a run in the
person's own workstation:

  * a project folder in their projects folder that the goal names is that
    goal's project (the owner's Keystone site was a project he had already
    started); otherwise one is made, named from the goal;
  * the goal is bound to it, the lead is told where it works and that the
    person watches, and the board says so, so the Apollo page can open the
    project in the Code window and follow the agent.

Nothing here runs for a goal that writes no code, a goal already bound (the
person's own binding stands), a Code chat's own goal, a teammate's task, or
a person whose tools don't run in their workstation. A failure leaves the
goal where it was: its lead works in its own folder as before.
"""
from __future__ import annotations

import logging
import posixpath
import re
import shlex
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# What a goal that writes code says. Word-bounded, so "apply" is no app.
CODING = re.compile(
    r"\b(?:code|coding|web\s*-?\s*sites?|sites?|web\s*-?\s*apps?|apps?|api|front\s*-?\s*end|"
    r"back\s*-?\s*end|html|css|javascript|typescript|python|scripts?|repo(?:sitory)?|"
    r"programs?|software|implement\w*|refactor\w*|bugs?|landing\s+page|web\s+pages?|"
    r"deploy\w*|ci\s*/\s*cd|devops)\b", re.I)

# Words a project name leaves out: the verbs of the ask, and filler.
_FILLER = frozenset("""
a an and the to for of in on with from into our my your their this that new it its them all some
design designs designed build builds building make makes create creates write
develop implement orchestrate set setup up get do run start finish fix update
please using use via code coding devops""".split())
NAME_MAX = 40
WORD_MIN = 4

PROJECT_LINES = (
    "This goal writes code, so it works in a project: {path}, in {who}'s workstation, which "
    "{who} watches live in the Code window and accepts or denies each change you write. Work "
    "there: lay out the project's structure first (folders, a README, the first files), then "
    "fill it in, and have teammates you hand parts to work there too.")


def is_coding(title: Any, brief: Any = None) -> bool:
    return bool(CODING.search(" ".join(str(x or "") for x in (title, brief))))


def _words(text: Any) -> List[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def slug(title: Any) -> str:
    """A folder name for the goal: its words, less the verbs of the ask."""
    kept = [w for w in _words(title) if w not in _FILLER]
    out = ""
    for w in kept:
        nxt = f"{out}-{w}" if out else w
        if len(nxt) > NAME_MAX:
            break
        out = nxt
    return out or "apollo-project"


def named_project(found: Iterable[dict], title: Any, brief: Any = None) -> Optional[str]:
    """The path of a project the goal names: one whose name's words of four
    letters or more all appear in the goal. The longest such name wins, so
    "keystone-inc-site" beats "keystone"."""
    said = set(_words(f"{title} {brief or ''}"))
    best, best_len = None, 0
    for p in found:
        name = str(p.get("name") or "")
        words = [w for w in _words(name) if len(w) >= WORD_MIN]
        if words and all(w in said for w in words) and len(name) > best_len:
            best, best_len = str(p.get("path") or ""), len(name)
    return best or None


def bound(db, owner: str, goal_id: Any) -> Optional[str]:
    from core.database import CodeGoalBinding
    row = (db.query(CodeGoalBinding)
           .filter(CodeGoalBinding.owner == owner, CodeGoalBinding.goal_id == goal_id).first())
    return row.workspace if row is not None else None


def goal_of_hire(db, hire_id: Optional[str]):
    """The top-level goal this hire leads, or None (a teammate, a Code chat's
    goal, or no goal)."""
    if not hire_id:
        return None
    from core.database import ApolloTask
    t = db.query(ApolloTask).filter(ApolloTask.hire_id == hire_id).first()
    if t is None or t.parent_id is not None or (t.kind or "") == "code":
        return None
    return t


async def _list_projects(client, account: str, roots: List[str]) -> List[dict]:
    from src.workstation_client import WorkstationError
    out = []
    for root in roots:
        try:
            listing = await client.list(account, root)
        except WorkstationError:
            continue
        base = str(listing.get("path") or root)
        for e in listing.get("entries") or ():
            name = str(e.get("path") or "")
            if e.get("type") == "dir" and name and "/" not in name and not name.startswith("."):
                out.append({"name": name, "path": posixpath.join(base, name)})
    return out


async def ensure(db, owner: Optional[str], task) -> Optional[str]:
    """The project a coding goal works in, bound now if it was not, as the
    workstation names it; None for any goal that has none."""
    if task is None or not owner or not is_coding(task.title, task.brief):
        return None
    already = bound(db, owner, task.id)
    if already:
        return already
    try:
        from src.workstation_access import routes_tools
        if not routes_tools(owner):
            return None
        from src.agent_tools.workstation_tools import _home_path, projects_folder, vet_workspace
        from src.workstation_access import sync_config, workstation_for
        client, account = workstation_for(owner)
        await sync_config(client)
        home = await _home_path(client, account)
        there, mounted = projects_folder(await client.health(), account)
        roots = ([there] if there and mounted else []) + [posixpath.join(home, "projects")]
        path = named_project(await _list_projects(client, account, roots), task.title, task.brief)
        if path is None:
            path = posixpath.join(roots[0], slug(task.title))
            await client.exec(account, f"mkdir -p {shlex.quote(path)}", timeout_s=30)
        root = await vet_workspace(owner, path)
        if not root:
            return None
        from src.code_children import bind_goal
        bind_goal(db, owner, task.id, root)
        db.commit()
        from src import code_focus
        code_focus.note(owner, root, agent=getattr(task, "lead_agent", None), name="Apollo")
        return root
    except Exception:  # noqa: BLE001 — the lead works in its own folder, as before
        logger.warning("Could not give goal %s a project in Code", getattr(task, "id", "?"), exc_info=True)
        return None


def project_lines(path: str, who: Optional[str]) -> str:
    return PROJECT_LINES.format(path=path, who=who or "the person")


def shown(db, task) -> Optional[dict]:
    """The goal's project for the board: `{path, name}`, or None."""
    if task is None or task.parent_id is not None:
        return None
    try:
        path = bound(db, task.owner, task.id)
    except Exception:  # noqa: BLE001 — no table yet is no project
        return None
    return {"path": path, "name": posixpath.basename(path.rstrip("/")) or path} if path else None


# ── the Code window talking to a goal at work (the IDE audit, 2026-12-06) ──

#: How many of a goal's tasks are looked through for their chats, at most.
TREE_MAX = 200
#: Where a Deny too long for one step is cut.
CUT = "\n\n[…the lines as they are now are in the file…]\n\n"


def _tree(db, owner: str, goal_id: Any) -> list:
    """The goal and every teammate's task under it."""
    from core.database import ApolloTask
    out, todo, seen = [], [goal_id], set()
    while todo and len(out) < TREE_MAX:
        tid = todo.pop()
        if tid in seen:
            continue
        seen.add(tid)
        t = db.query(ApolloTask).filter(ApolloTask.id == tid, ApolloTask.owner == owner).first()
        if t is None:
            continue
        out.append(t)
        todo += [row.id for row in db.query(ApolloTask.id)
                 .filter(ApolloTask.parent_id == tid, ApolloTask.owner == owner).all()]
    return out


def goal_chats(db, owner: str, workspace: str) -> Dict[str, Any]:
    """The chats of every goal bound to `workspace` and of its teammates:
    session id -> its task. Their writes are theirs, not the Code chat's."""
    from src.code_children import _child_chat, bound_goals
    out: Dict[str, Any] = {}
    for g in bound_goals(db, owner, workspace):
        for t in _tree(db, owner, g["goal"]):
            sid = _child_chat(db, t)
            if sid:
                out[sid] = t
    return out


def _fit(message: str, limit: int) -> str:
    """A Deny that fits one step: its first paragraph and its last (what to
    do) kept whole, the lines between cut, since they are in the file."""
    if len(message) <= limit:
        return message
    head, _, rest = message.partition("\n\n")
    tail = rest.rsplit("\n\n", 1)[-1] if rest else ""
    room = limit - len(CUT) - len(tail)
    return (head[:max(0, room)] + CUT + tail)[:limit]


def deny_to_lead(session_id: str, message: str, lead: str) -> Optional[Dict[str, Any]]:
    """A Deny of a goal lead's change, to that lead's run: `{to, accepted}`
    when it is running and so could be told, None when it isn't, and the
    Code window hands the Deny to its own chat as before."""
    from src import agent_runs
    from src.agent_loop import STEER_MAX_CHARS, submit_steer
    if not session_id or not agent_runs.is_steerable(session_id):
        return None
    verdict = submit_steer(session_id, _fit(message, STEER_MAX_CHARS))
    return {"to": lead, "accepted": bool(verdict.get("accepted"))}


def keep_for_undo(db, owner: str, workspace: str, session: str,
                  keep: Optional[List[str]]) -> List[str]:
    """The chats whose work an undo by `session` leaves alone: the other Code
    chats the window names, and every goal at work in the project, except
    `session` itself."""
    out = [k for k in (keep or []) if k != session]
    for sid in goal_chats(db, owner, workspace):
        if sid != session and sid not in out:
            out.append(sid)
    return out
