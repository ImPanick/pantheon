# SPDX-License-Identifier: AGPL-3.0-or-later
"""Parallel attempts (`code-ide` P41, `B2652`–`B2654`).

The plan: "One task goes to N agents or N models, each in its own git
worktree. Their diffs sit side by side with the tests run on each. The
person picks the winner or takes hunks from several. A background run keeps
going with the window closed and comes back as a branch, a draft PR and a
Board card."

**A set of attempts** starts from the project's last commit. Each attempt is
a git worktree on a branch of its own (`pantheon/attempt-<set>-<n>`), in
`.attempts/` beside the project, and an agent working there: a Code chat
child on Apollo's fleet (`src/code_children.py`), on the model the person
picked for it. The fleet runs it on the server, so closing the window stops
nothing. The set is written to `~/.cache/pantheon/attempts/<set>.json` in the
person's own workstation, so it outlives a restart of either side, and a card
on the project's board names it.

**Comparing.** Each attempt's change is what its folder holds against the
commit the set started from, untracked files included (`git add -N`), so an
agent that never commits still shows its work. Its tests run in its own
folder (`src/code_tests.py`).

**Taking.** The whole change, or the hunks the person ticks from any
attempts, are applied to the project with `git apply`, whole or not at all,
after a checkpoint, so one press undoes them. **Publishing** commits an attempt in
its worktree with the person's Git identity, pushes its branch and opens a
draft pull request (`src/agent_tools/git_tools.py`), and puts the branch and
the PR on the card. **Dropping** an attempt removes its worktree and its
branch.

Every function works in the caller's own workstation, as the caller.
"""
from __future__ import annotations

import asyncio
import json
import posixpath
import re
import secrets
import shlex
import time
from typing import Any, Dict, Iterable, List, Optional

from src import code_git as G
from src.agent_tools.git_tools import _git

#: How many attempts one set may have.
MOST = 4
FEWEST = 2
#: The most of a task's words.
PROMPT_MAX = 8000
#: Where a set is kept, under the home.
STORE = ".cache/pantheon/attempts"
#: The most of a diff sent to the page.
DIFF_MAX = 1_500_000
SET_RE = re.compile(r"^[0-9a-f]{8}$")


class AttemptError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _set_id(value: Any) -> str:
    if not isinstance(value, str) or not SET_RE.match(value):
        raise AttemptError(400, "“set” names one of your sets of attempts.")
    return value


async def _run(client, account: str, cwd: str, command: str, *, stdin: Optional[bytes] = None,
               timeout: float = G.TIMEOUT_S) -> Dict[str, Any]:
    if stdin is not None:
        return await G._exec(client, account, cwd, command, stdin=stdin)
    got = await client.exec(account, command, shell="bash", cwd=cwd, timeout_s=timeout, env=dict(G._ENV))
    return {"stdout": str(got.get("stdout") or ""), "stderr": str(got.get("stderr") or ""),
            "exit_code": got.get("exit_code")}


def _store(home: str, set_id: str) -> str:
    return posixpath.join(home, STORE, f"{set_id}.json")


async def load(client, account: str, home: str, set_id: Any) -> Dict[str, Any]:
    sid = _set_id(set_id)
    try:
        got = await client.read(account, _store(home, sid), max_bytes=2_000_000)
        data = json.loads(bytes(got.get("data") or b"").decode("utf-8"))
    except Exception:  # noqa: BLE001 — gone or unreadable is not found
        raise AttemptError(404, "That set of attempts is not here any more.")
    if not isinstance(data, dict) or data.get("id") != sid:
        raise AttemptError(404, "That set of attempts is not here any more.")
    return data


async def save(client, account: str, home: str, data: Dict[str, Any]) -> None:
    await client.write(account, _store(home, data["id"]), json.dumps(data, indent=1))


async def listing(client, account: str, home: str, project: str) -> List[Dict[str, Any]]:
    """The sets started in `project`, newest first."""
    try:
        listed = await client.list(account, posixpath.join(home, STORE))
    except Exception:  # noqa: BLE001 — no folder yet is no sets
        return []
    out = []
    for e in listed.get("entries") or []:
        name = str(e.get("path") or "").rsplit("/", 1)[-1]
        if not name.endswith(".json") or not SET_RE.match(name[:-5]):
            continue
        try:
            data = await load(client, account, home, name[:-5])
        except AttemptError:
            continue
        if data.get("project") == project:
            out.append(data)
    out.sort(key=lambda d: d.get("created", 0), reverse=True)
    return out


def folder_for(project: str, set_id: str, n: int) -> str:
    """Where attempt `n` works: `.attempts/` beside the project, so the
    projects list (which leaves hidden folders out) does not fill up."""
    parent = posixpath.dirname(project.rstrip("/")) or "/"
    name = posixpath.basename(project.rstrip("/"))
    return posixpath.join(parent, ".attempts", f"{name}-{set_id}-{n}")


def branch_for(set_id: str, n: int) -> str:
    return f"pantheon/attempt-{set_id}-{n}"


def brief(prompt: str, n: int, total: int, folder: str) -> str:
    """What each attempt's agent is told: the task, and that its folder is its own."""
    return (f"{prompt}\n\nThis is attempt {n} of {total}: the same task is being tried in "
            f"{total} separate copies of the project, and the person will compare them and keep "
            f"the best. Work only in {folder}, which is your own copy (a git worktree). Make "
            "the change completely, run the project's tests if it has some, and end with what "
            "you changed and how you checked it. Don't commit or push: the person decides.")


async def prepare(client, account: str, home: str, owner: str, project: str, prompt: Any,
                  models: Any) -> Dict[str, Any]:
    """Check the task and make the worktrees; the agents start after
    (`started`). Answers the set, saved."""
    text = str(prompt or "").strip()
    if not text:
        raise AttemptError(400, "Say what the attempts are to do.")
    if len(text) > PROMPT_MAX:
        raise AttemptError(413, f"The task is at most {PROMPT_MAX:,} characters.")
    if not isinstance(models, list) or not all(isinstance(m, str) and m.strip() and len(m) <= 200 for m in models):
        raise AttemptError(400, "“models” is a list of the models to try, one for each attempt.")
    if not FEWEST <= len(models) <= MOST:
        raise AttemptError(400, f"Try {FEWEST} to {MOST} attempts at once.")
    repo = await G.open_repo(client, account, project)
    if repo is None:
        raise AttemptError(409, "Attempts each work on a git branch of their own, and this project "
                                "is not a git repository yet. Initialise one in Source control first.")
    head = await _run(client, account, repo.top, _git(None, "rev-parse", "HEAD"))
    base = head["stdout"].strip()
    if head["exit_code"] != 0 or not re.match(r"^[0-9a-f]{40,64}$", base):
        raise AttemptError(409, "Attempts start from the project's last commit, and it has none yet. "
                                "Commit once first.")
    branch = (await _run(client, account, repo.top, _git(None, "symbolic-ref", "--short", "-q", "HEAD")))["stdout"].strip()
    dirty = (await _run(client, account, repo.top, _git(None, "status", "--porcelain")))["stdout"].strip()
    set_id = secrets.token_hex(4)
    rel = posixpath.relpath(project, repo.top) if project != repo.top else ""
    data = {"id": set_id, "project": project, "top": repo.top, "rel": "" if rel == "." else rel,
            "prompt": text, "created": time.time(), "base": base, "base_branch": branch, "owner": owner,
            "dirty": bool(dirty), "card": None, "session": None, "attempts": []}
    made: List[str] = []
    try:
        for n, model in enumerate(models, 1):
            top = folder_for(repo.top, set_id, n)
            await G.worktree(repo, "add", top, branch_for(set_id, n), create=True)
            made.append(top)
            folder = posixpath.join(top, data["rel"]) if data["rel"] else top
            data["attempts"].append({"n": n, "model": model.strip(), "top": top, "folder": folder,
                                     "branch": branch_for(set_id, n), "child": None, "why": "",
                                     "tests": None, "published": None, "taken": False})
    except G.GitViewError as e:
        for top in made:
            await _drop_tree(client, account, repo.top, top, None)
        raise AttemptError(e.status, f"An attempt's worktree could not be made: {e.message}")
    await save(client, account, home, data)
    return data


async def _drop_tree(client, account: str, top: str, folder: str, branch: Optional[str]) -> None:
    """An attempt's worktree gone, its changes with it, and its branch."""
    await _run(client, account, top, _git(None, "worktree", "remove", "--force", "--", folder))
    await _run(client, account, top, _git(None, "worktree", "prune"))
    if branch:
        await _run(client, account, top, _git(None, "branch", "-D", "--", branch))


def start_agents(db, owner: str, data: Dict[str, Any], session_id: str) -> List[Optional[str]]:
    """Hand each attempt to an agent on the fleet, in its own folder, on its
    own model. Answers the runs to start (None where one could not)."""
    from src import code_children as CC
    data["session"] = session_id
    runs: List[Optional[str]] = []
    total = len(data["attempts"])
    for a in data["attempts"]:
        try:
            child, run, why = CC.hand_off(db, owner, session_id, agent="general",
                                          description=f"Attempt {a['n']} of {total}: {data['prompt'][:80]}",
                                          prompt=brief(data["prompt"], a["n"], total, a["folder"]),
                                          workspace=a["folder"], model=a["model"])
            a["child"], a["why"] = child.id, why or ""
            runs.append(run)
        except CC.ChildRefused as e:
            a["why"] = e.sentence
            runs.append(None)
    return runs


def card_for(db, owner: str, data: Dict[str, Any]) -> Optional[str]:
    """`B2654`: a card on the project's board for the set, so a run that
    finishes with the window closed waits where the person plans; None where
    boards are off or the card could not be made."""
    try:
        from src.boards import plans as BP
        from src.boards import service as S
        actor = S.Actor(owner)
        board = BP.board_for_project(db, actor, data["project"], make=True)
        models = ", ".join(a["model"] for a in data["attempts"])
        card = S.add_card(db, actor, board.id, title=f"Attempts: {data['prompt'][:120]}",
                          body=(f"{len(data['attempts'])} attempts ({models}), each on its own branch "
                                f"(pantheon/attempt-{data['id']}-N), from {data['base'][:10]}. Compare and "
                                "take one in the Code window's Attempts tab."),
                          kind="task", source="ide", source_ref=f"attempts:{data['id']}")
        return card.id
    except Exception:  # noqa: BLE001 — the attempts run either way
        return None


def states(db, owner: str, data: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    """Each attempt's agent: its state, question and outcome, from the fleet."""
    from core.database import ApolloTask
    from src import code_children as CC
    out: Dict[int, Dict[str, Any]] = {}
    for a in data["attempts"]:
        if not a.get("child"):
            out[a["n"]] = {"state": "not_started", "state_words": "Not started", "question": a.get("why") or None}
            continue
        t = db.query(ApolloTask).filter(ApolloTask.id == a["child"], ApolloTask.owner == owner).first()
        if t is None:
            out[a["n"]] = {"state": "gone", "state_words": "Gone"}
            continue
        out[a["n"]] = {"state": t.state, "state_words": CC.STATE_WORDS.get(t.state, t.state),
                       "question": t.question, "outcome": t.outcome}
    return out


async def changes(client, account: str, data: Dict[str, Any], n: int, *, full: bool = False) -> Dict[str, Any]:
    """Attempt `n`'s change from the set's commit: each file's lines added
    and taken out, and with `full` the diff, file by file and hunk by hunk."""
    a = _attempt(data, n)
    top = a["top"]
    # New files count too: marked to be added, so the diff names them.
    await _run(client, account, top, _git(None, "add", "-N", "--", "."))
    stat = await _run(client, account, top, _git(None, "diff", "--numstat", "--no-renames", data["base"], "--"))
    if stat["exit_code"] != 0:
        raise AttemptError(409, f"git could not compare attempt {n}: {(stat['stderr'] or '').strip()[:300]}")
    files = []
    for line in stat["stdout"].splitlines():
        bits = line.split("\t", 2)
        if len(bits) == 3:
            files.append({"path": bits[2], "added": None if bits[0] == "-" else int(bits[0]),
                          "removed": None if bits[1] == "-" else int(bits[1])})
    out = {"n": n, "files": files, "added": sum(f["added"] or 0 for f in files),
           "removed": sum(f["removed"] or 0 for f in files)}
    if full:
        got = await _run(client, account, top, _git(None, "diff", "--no-color", "--no-ext-diff", "--no-renames",
                                                   "-U3", data["base"], "--"), timeout=120)
        text = got["stdout"]
        out["truncated"] = len(text) > DIFF_MAX
        out["diff"] = split_diff(text[:DIFF_MAX])
    return out


def split_diff(text: str) -> List[Dict[str, Any]]:
    """A whole `git diff` as files, each with its header lines and its hunks
    (`code_git.parse_diff`'s, with ids)."""
    out = []
    parts = re.split(r"(?m)^(?=diff --git )", text)
    for part in parts:
        if not part.startswith("diff --git "):
            continue
        m = re.match(r"diff --git a/(.+?) b/(.+)$", part.split("\n", 1)[0])
        header, hunks = G.parse_diff(part)
        binary = any(h.startswith("Binary files ") for h in header)
        out.append({"path": m.group(2) if m else "", "header": header, "hunks": hunks, "binary": binary})
    return out


def patch_of(files: List[Dict[str, Any]], pick: Optional[Iterable[str]] = None) -> str:
    """A patch of these files, of every hunk or only those whose ids are in `pick`."""
    want = set(pick) if pick is not None else None
    text = []
    for f in files:
        hunks = [h for h in f["hunks"] if want is None or h["id"] in want]
        if not hunks or f.get("binary"):
            continue
        text.append("\n".join(f["header"]))
        for h in hunks:
            text.append(h["header"])
            text.extend(h["lines"])
    return ("\n".join(text) + "\n") if text else ""


def _attempt(data: Dict[str, Any], n: Any) -> Dict[str, Any]:
    for a in data["attempts"]:
        if a["n"] == n:
            return a
    raise AttemptError(404, "There is no such attempt in this set.")


async def take(client, account: str, home: str, data: Dict[str, Any],
               picks: Dict[int, Optional[List[str]]], *, checkpoint=None) -> Dict[str, Any]:
    """Apply to the project the whole change of each attempt named in
    `picks` (`None`), or the hunks it lists, after a checkpoint. All or
    nothing: git checks the patch first."""
    if not picks:
        raise AttemptError(400, "Pick an attempt, or hunks from one, to take.")
    patch = ""
    for n, ids in sorted(picks.items()):
        got = await changes(client, account, data, n, full=True)
        if got.get("truncated"):
            raise AttemptError(413, f"Attempt {n}'s change is too large to take here; merge its branch "
                                    f"{_attempt(data, n)['branch']} instead.")
        patch += patch_of(got["diff"], ids)
    if not patch.strip():
        raise AttemptError(400, "There is nothing to take from what was picked.")
    blob = patch.encode("utf-8")
    # All or nothing: a patch that doesn't apply cleanly is refused whole,
    # never half-applied or left with conflict markers in the person's files.
    check = await _run(client, account, data["top"], _git(None, "apply", "--check", "-"), stdin=blob)
    if check["exit_code"] != 0:
        said = (check["stderr"] or check["stdout"]).strip().splitlines()
        raise AttemptError(409, "Those changes don't apply to the project as it is now: "
                                + (said[-1] if said else "git refused the patch.")[:300])
    undo = None
    if checkpoint is not None:
        undo = await checkpoint()
    got = await _run(client, account, data["top"], _git(None, "apply", "--whitespace=nowarn", "-"), stdin=blob)
    if got["exit_code"] != 0:
        said = (got["stderr"] or got["stdout"]).strip().splitlines()
        raise AttemptError(409, "git could not apply them: " + (said[-1] if said else "no reason given")[:300])
    for n in picks:
        _attempt(data, n)["taken"] = True
    await save(client, account, home, data)
    return {"applied": True, "undo": undo, "attempts": sorted(picks)}


async def test(client, account: str, home: str, data: Dict[str, Any], n: int) -> Dict[str, Any]:
    from src import code_tests as T
    a = _attempt(data, n)
    try:
        got = await T.run(client, account, a["folder"], by="person")
        res = {"counts": got.get("counts") or {}, "total": got.get("total") or 0, "ran_at": time.time(),
               "failed": [r.get("name") for r in got.get("results") or [] if r.get("status") == "failed"][:20]}
    except T.TestsError as e:
        res = {"counts": {}, "total": 0, "ran_at": time.time(), "error": e.message}
    a["tests"] = res
    await save(client, account, home, data)
    return res


async def drop(client, account: str, home: str, data: Dict[str, Any], n: Optional[int] = None) -> Dict[str, Any]:
    """Remove attempt `n` (or every attempt and the set): its worktree, its
    changes and its branch. An attempt published as a pull request keeps its
    branch, which the pull request needs."""
    gone = [a for a in data["attempts"] if n is None or a["n"] == n]
    if n is not None and not gone:
        raise AttemptError(404, "There is no such attempt in this set.")
    for a in gone:
        await _drop_tree(client, account, data["top"], a["top"], None if a.get("published") else a["branch"])
        a["dropped"] = True
    data["attempts"] = [a for a in data["attempts"] if not a.get("dropped")]
    if not data["attempts"]:
        await _run(client, account, home, "rm -f -- " + shlex.quote(_store(home, data["id"])))
        return {"dropped": True, "set": None}
    await save(client, account, home, data)
    return {"dropped": True, "set": data}


async def publish(client, account: str, home: str, owner: str, data: Dict[str, Any], n: int,
                  title: Any, body: Any) -> Dict[str, Any]:
    """Commit attempt `n` on its branch with the person's Git identity, push
    the branch and open a draft pull request into the branch the set started
    from. `{branch, url}`."""
    from src.agent_tools.git_tools import run_git
    a = _attempt(data, n)
    title = str(title or "").strip() or f"{data['prompt'][:70]}"
    body = str(body or "").strip() or (f"{data['prompt']}\n\nAttempt {n} of {len(data['attempts'])} "
                                       f"on {a['model']}, made in Pantheon's Code window.")
    repo = await G.open_repo(client, account, a["top"])
    if repo is None:
        raise AttemptError(409, f"Attempt {n}'s folder is not a git worktree any more.")
    await _run(client, account, a["top"], _git(None, "add", "-A", "--", "."))
    staged = await _run(client, account, a["top"], _git(None, "diff", "--cached", "--quiet"))
    if staged["exit_code"] != 0:
        try:
            await G.commit(repo, owner, title)
        except G.GitViewError as e:
            raise AttemptError(e.status, e.message)
    if not data.get("base_branch"):
        raise AttemptError(409, "The set started on a detached HEAD: there is no branch for a pull request to go into.")
    push = await run_git({"action": "push", "branch": a["branch"], "repo": a["top"]}, owner=owner,
                         station_workspace=a["top"])
    if push.get("exit_code") != 0:
        raise AttemptError(409, f"The branch could not be pushed: {str(push.get('error') or '')[:300]}")
    pr = await run_git({"action": "pull_request", "title": title, "body": body, "branch": a["branch"],
                        "base": data["base_branch"], "draft": True, "repo": a["top"]},
                       owner=owner, station_workspace=a["top"])
    if pr.get("exit_code") != 0:
        raise AttemptError(409, str(pr.get("error") or "The pull request could not be opened.")[:400])
    a["published"] = {"url": pr.get("url"), "number": pr.get("number"), "at": time.time()}
    await save(client, account, home, data)
    return {"branch": a["branch"], "url": pr.get("url"), "number": pr.get("number")}


def card_published(db, owner: str, data: Dict[str, Any], n: int) -> None:
    """The card names the branch and the pull request, once one is opened."""
    if not data.get("card"):
        return
    try:
        from src.boards import service as S
        a = _attempt(data, n)
        S.update_card(db, S.Actor(owner), data["card"], {"branch": a["branch"], "pr_url": (a.get("published") or {}).get("url")})
    except Exception:  # noqa: BLE001 — the pull request is open either way
        pass


async def summary(client, account: str, data: Dict[str, Any], db_states: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    """The set for the page: each attempt with its agent's state, its change's
    size, its tests and whether it was taken or published."""
    rows = []

    async def one(a):
        try:
            ch = await changes(client, account, data, a["n"])
        except AttemptError as e:
            ch = {"files": [], "added": 0, "removed": 0, "error": e.message}
        return {**{k: a.get(k) for k in ("n", "model", "folder", "branch", "tests", "published", "taken", "why")},
                **db_states.get(a["n"], {}), "files": ch["files"][:200], "file_count": len(ch["files"]),
                "added": ch["added"], "removed": ch["removed"], "error": ch.get("error")}
    rows = await asyncio.gather(*(one(a) for a in data["attempts"]))
    return {"id": data["id"], "prompt": data["prompt"], "created": data["created"], "base": data["base"],
            "base_branch": data.get("base_branch"), "dirty": data.get("dirty"), "card": data.get("card"),
            "session": data.get("session"), "attempts": list(rows)}
