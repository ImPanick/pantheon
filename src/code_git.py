# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code window's Source Control view (`code-ide` P5, `B2324`).

What the person sees and does on the project's repository from the Code
window, in their own workstation and as them: the changed files, the base the
editor's gutter compares against, each file's hunks staged and unstaged, a
hunk or a file staged, unstaged or discarded, blame, a commit of what is
staged, and the repository's worktrees.

Every command is a `git` line built by `git_tools._git`, the agent's own `git`
tool's builder, so the view runs git with the same settings: no hooks, no
fsmonitor, no file:// or ext:: transports, and the person's own name and email
on a commit (Settings → Git). The agent reaches the same actions through its
`git` tool (`blame`, `stage`, `unstage`, `worktree`, `commit` with `staged`),
which its approvals gate; these are the routes of the person at the keyboard
(`routes/code_routes.py`), refused to the agent's loopback bridge.

**A hunk is applied as git itself last printed it.** The browser names a hunk
by the id this module gave it; the diff is read again, the hunk with that id
found in it, and that hunk alone handed to `git apply` — no patch text from the
browser reaches git, and a hunk that changed since the view drew it is
refused ("changed since you looked") rather than half-applied.

Discarding — a hunk or a whole file put back as the index has it — cannot be
undone by git, so the view asks first; an untracked file is not discarded
here (that is a delete, which the file tree does).
"""
from __future__ import annotations

import base64
import hashlib
import posixpath
import re
import shlex
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from src.agent_tools.git_tools import NO_IDENTITY, _git

#: How long one git command may take here.
TIMEOUT_S = 60
#: The most changed files listed.
FILES_MAX = 2000
#: The largest base text sent for the gutter, in bytes.
BASE_MAX = 5_000_000
#: The most lines a blame answers.
BLAME_MAX = 20_000

_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false",
        "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C.UTF-8"}
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class GitViewError(Exception):
    """A refusal the view shows as it is: `status` for the HTTP answer."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Repo:
    client: Any
    account: str
    root: str            # the project folder, as the Code window opened it
    top: str             # the repository's top folder

    def top_rel(self, rel: str) -> str:
        """A project-relative path as the repository names it."""
        return posixpath.relpath(posixpath.join(self.root, rel), self.top) if rel else \
            posixpath.relpath(self.root, self.top)

    def project_rel(self, top_rel: str) -> Optional[str]:
        """A repository path as the project names it, or None outside it."""
        full = posixpath.normpath(posixpath.join(self.top, top_rel))
        if full == self.root:
            return ""
        if not full.startswith(self.root.rstrip("/") + "/"):
            return None
        return posixpath.relpath(full, self.root)


async def _exec(client, account: str, cwd: str, command: str, *, stdin: Optional[bytes] = None) -> Dict:
    if stdin is not None:
        # The patch reaches git on its standard input, decoded in the shell
        # from one quoted word: never written to a file, never a command.
        command = "printf %s " + shlex.quote(base64.b64encode(stdin).decode()) + " | base64 -d | " + command
    got = await client.exec(account, command, shell="bash", cwd=cwd, timeout_s=TIMEOUT_S, env=dict(_ENV))
    return {"stdout": str(got.get("stdout") or ""), "stderr": str(got.get("stderr") or ""),
            "exit_code": got.get("exit_code")}


async def open_repo(client, account: str, root: str) -> Optional[Repo]:
    """The project's repository, or None when the folder is in none."""
    got = await _exec(client, account, root, _git(None, "rev-parse", "--show-toplevel"))
    top = got["stdout"].strip().splitlines()[0] if got["exit_code"] == 0 and got["stdout"].strip() else ""
    if not top.startswith("/"):
        return None
    return Repo(client, account, root, posixpath.normpath(top))


def _refusal(got: Dict, fallback: str) -> GitViewError:
    said = (got.get("stderr") or got.get("stdout") or "").strip()
    said = said.splitlines()[-1] if said else fallback
    return GitViewError(409, said[:400])


# ── the changed files ──────────────────────────────────────────────────────

def parse_status(raw: str) -> Dict[str, Any]:
    """`git status --porcelain=v2 --branch -z`, read: the branch, its
    upstream and how far apart they are, and each changed path with what is
    staged (`X`) and what is not (`Y`) — `.` for nothing."""
    out: Dict[str, Any] = {"branch": None, "upstream": None, "ahead": 0, "behind": 0, "files": []}
    fields = raw.split("\0")
    i = 0
    while i < len(fields):
        f = fields[i]
        i += 1
        if not f:
            continue
        if f.startswith("# branch.head "):
            head = f[len("# branch.head "):]
            out["branch"] = None if head == "(detached)" else head
        elif f.startswith("# branch.upstream "):
            out["upstream"] = f[len("# branch.upstream "):]
        elif f.startswith("# branch.ab "):
            m = re.match(r"\+(\d+) -(\d+)", f[len("# branch.ab "):])
            if m:
                out["ahead"], out["behind"] = int(m.group(1)), int(m.group(2))
        elif f.startswith("1 "):
            parts = f.split(" ", 8)
            if len(parts) == 9:
                out["files"].append({"path": parts[8], "x": parts[1][0], "y": parts[1][1]})
        elif f.startswith("2 "):
            parts = f.split(" ", 9)
            orig = fields[i] if i < len(fields) else ""
            i += 1
            if len(parts) == 10:
                out["files"].append({"path": parts[9], "x": parts[1][0], "y": parts[1][1], "orig": orig})
        elif f.startswith("u "):
            parts = f.split(" ", 10)
            if len(parts) == 11:
                out["files"].append({"path": parts[10], "x": parts[1][0], "y": parts[1][1], "conflict": True})
        elif f.startswith("? "):
            out["files"].append({"path": f[2:], "x": "?", "y": "?", "untracked": True})
    return out


async def status(repo: Repo) -> Dict[str, Any]:
    """The project's changes, paths as the project names them."""
    got = await _exec(repo.client, repo.account, repo.root,
                      _git(None, "-c", "status.relativePaths=false", "status", "--porcelain=v2",
                           "--branch", "-z", "--untracked-files=all", "--", "."))
    if got["exit_code"] != 0:
        raise _refusal(got, "git status did not run.")
    st = parse_status(got["stdout"])
    files = []
    for f in st["files"]:
        rel = repo.project_rel(f["path"])
        if rel is None:
            continue
        item = {"path": rel, "staged": f["x"] if f["x"] not in ".?" else None,
                "unstaged": f["y"] if f["y"] not in ".?" else None}
        if f.get("untracked"):
            item["untracked"] = True
        if f.get("conflict"):
            item["conflict"] = True
        if f.get("orig"):
            item["from"] = repo.project_rel(f["orig"]) or f["orig"]
        files.append(item)
    files.sort(key=lambda x: x["path"].lower())
    return {"repo": True, "top": repo.top, "branch": st["branch"], "upstream": st["upstream"],
            "ahead": st["ahead"], "behind": st["behind"], "files": files[:FILES_MAX],
            "truncated": len(files) > FILES_MAX}


# ── the gutter's base ──────────────────────────────────────────────────────

async def base_text(repo: Repo, rel: str) -> Optional[str]:
    """The file as the index has it (else as HEAD has it), the text the
    editor's gutter compares the buffer with; None for a file git does not
    track, or one too big or not text."""
    path = repo.top_rel(rel)
    for spec in (f":{path}", f"HEAD:{path}"):
        got = await _exec(repo.client, repo.account, repo.top,
                          _git(None, "cat-file", "-s", spec))
        if got["exit_code"] != 0:
            continue
        size = got["stdout"].strip()
        if not size.isdigit() or int(size) > BASE_MAX:
            return None
        got = await _exec(repo.client, repo.account, repo.top,
                          _git(None, "cat-file", "blob", spec) + " | base64 -w0")
        if got["exit_code"] != 0:
            return None
        data = base64.b64decode(got["stdout"].strip() or "")
        if b"\0" in data[:8000]:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None
    return None


# ── hunks ──────────────────────────────────────────────────────────────────

def parse_diff(text: str) -> Tuple[List[str], List[Dict[str, Any]]]:
    """One file's `git diff`, as its header lines and its hunks: each
    `{id, header, old_start, old_lines, new_start, new_lines, lines}`, its id
    the hash of its own text, so a hunk that changes has a new one."""
    header: List[str] = []
    hunks: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for line in text.split("\n"):
        m = _HUNK_RE.match(line)
        if m:
            cur = {"header": line, "old_start": int(m.group(1)),
                   "old_lines": int(m.group(2)) if m.group(2) is not None else 1,
                   "new_start": int(m.group(3)),
                   "new_lines": int(m.group(4)) if m.group(4) is not None else 1, "lines": []}
            hunks.append(cur)
        elif cur is None:
            if line:
                header.append(line)
        elif line[:1] in (" ", "+", "-", "\\"):
            cur["lines"].append(line)
    for h in hunks:
        h["id"] = hashlib.sha256((h["header"] + "\n" + "\n".join(h["lines"])).encode()).hexdigest()[:16]
    return header, hunks


async def _diff(repo: Repo, rel: str, staged: bool) -> Tuple[List[str], List[Dict[str, Any]]]:
    argv = ["diff", "--no-color", "--no-ext-diff", "--no-renames", "-U3"]
    if staged:
        argv.append("--cached")
    got = await _exec(repo.client, repo.account, repo.top, _git(None, *argv, "--", repo.top_rel(rel)))
    if got["exit_code"] != 0:
        raise _refusal(got, "git diff did not run.")
    return parse_diff(got["stdout"])


async def hunks(repo: Repo, rel: str) -> Dict[str, Any]:
    _h, unstaged = await _diff(repo, rel, False)
    _h, staged = await _diff(repo, rel, True)
    return {"path": rel, "unstaged": unstaged, "staged": staged}


#: What each op does to a hunk: `git apply`'s options, and which diff it is from.
HUNK_OPS = {
    "stage": (["--cached"], False),
    "unstage": (["--cached", "--reverse"], True),
    "discard": (["--reverse"], False),
}


async def apply_hunk(repo: Repo, rel: str, hunk_id: str, op: str) -> Dict[str, Any]:
    if op not in HUNK_OPS:
        raise GitViewError(400, "A hunk is staged, unstaged or discarded.")
    flags, from_staged = HUNK_OPS[op]
    header, found = await _diff(repo, rel, from_staged)
    hunk = next((h for h in found if h["id"] == hunk_id), None)
    if hunk is None:
        raise GitViewError(409, "That change is not there any more: the file changed since you looked.")
    patch = "\n".join(header + [hunk["header"]] + hunk["lines"]) + "\n"
    got = await _exec(repo.client, repo.account, repo.top,
                      _git(None, "apply", "--whitespace=nowarn", *flags, "-"),
                      stdin=patch.encode())
    if got["exit_code"] != 0:
        raise _refusal(got, f"git could not {op} that change.")
    return await hunks(repo, rel)


# ── whole files ─────────────────────────────────────────────────────────────

FILE_OPS = ("stage", "unstage", "discard")


async def file_op(repo: Repo, rels: List[str], op: str) -> Dict[str, Any]:
    if op not in FILE_OPS:
        raise GitViewError(400, "A file is staged, unstaged or discarded.")
    if not rels:
        raise GitViewError(400, "Name the files.")
    paths = [repo.top_rel(r) for r in rels]
    if op == "stage":
        cmd = _git(None, "add", "--all", "--", *paths)
    elif op == "unstage":
        cmd = _git(None, "restore", "--staged", "--", *paths)
    else:
        # The working copy put back as the index has it; an untracked file is
        # not git's to discard (`git restore` refuses it, and that stands).
        cmd = _git(None, "restore", "--worktree", "--", *paths)
    got = await _exec(repo.client, repo.account, repo.top, cmd)
    if got["exit_code"] != 0:
        raise _refusal(got, f"git could not {op} that.")
    return await status(repo)


# ── blame ──────────────────────────────────────────────────────────────────

def parse_blame(raw: str) -> Dict[str, Any]:
    """`git blame --porcelain`, read: `{commits: {sha: {author, date,
    summary}}, lines: [sha, …]}`, a sha per line of the file."""
    commits: Dict[str, Dict[str, Any]] = {}
    lines: List[str] = []
    cur: Optional[str] = None
    for line in raw.split("\n"):
        if not line:
            continue
        if line.startswith("\t"):
            if cur is not None:
                lines.append(cur)
            continue
        parts = line.split(" ")
        if len(parts) >= 3 and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", parts[0]):
            cur = parts[0]
            commits.setdefault(cur, {"author": "", "time": 0, "summary": ""})
            continue
        if cur is None:
            continue
        key, _, value = line.partition(" ")
        if key == "author":
            commits[cur]["author"] = value
        elif key == "author-time" and value.isdigit():
            commits[cur]["time"] = int(value)
        elif key == "summary":
            commits[cur]["summary"] = value
    for sha, c in commits.items():
        c["uncommitted"] = set(sha) == {"0"}
    return {"commits": commits, "lines": lines[:BLAME_MAX]}


async def blame(repo: Repo, rel: str) -> Dict[str, Any]:
    got = await _exec(repo.client, repo.account, repo.top,
                      _git(None, "blame", "--porcelain", "--", repo.top_rel(rel)))
    if got["exit_code"] != 0:
        raise _refusal(got, "git blame did not run: is the file committed?")
    return {"path": rel, **parse_blame(got["stdout"])}


# ── commit ─────────────────────────────────────────────────────────────────

async def commit(repo: Repo, owner: Optional[str], message: str, *, amend: bool = False) -> Dict[str, Any]:
    """Commit what is staged, as the person (their Settings → Git name)."""
    from core.database import SessionLocal
    from src import git_accounts as G

    message = (message or "").strip()
    if not message:
        raise GitViewError(400, "A commit needs a message: say what changed and why.")
    if len(message) > 5000:
        raise GitViewError(400, "A commit message is at most 5,000 characters.")
    db = SessionLocal()
    try:
        identity = G.identity(db, owner)
    finally:
        db.close()
    if not identity:
        raise GitViewError(409, NO_IDENTITY)
    argv = ["commit", "--message", message] + (["--amend"] if amend else [])
    got = await _exec(repo.client, repo.account, repo.top, _git(identity, *argv))
    if got["exit_code"] != 0:
        said = got["stdout"] + got["stderr"]
        if re.search(r"nothing to commit|no changes added to commit|nothing added to commit", said):
            raise GitViewError(409, "Nothing is staged: stage a change first.")
        raise _refusal(got, "git commit did not run.")
    head = await _exec(repo.client, repo.account, repo.top,
                       _git(None, "log", "-1", "--pretty=format:%h %s"))
    return {"committed": head["stdout"].strip(), **await status(repo)}


# ── worktrees ──────────────────────────────────────────────────────────────

def parse_worktrees(raw: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    cur: Dict[str, Any] = {}
    for line in raw.split("\n") + [""]:
        if not line:
            if cur:
                out.append(cur)
            cur = {}
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            cur["path"] = value
        elif key == "HEAD":
            cur["head"] = value[:12]
        elif key == "branch":
            cur["branch"] = value[len("refs/heads/"):] if value.startswith("refs/heads/") else value
        elif key in ("detached", "bare", "locked", "prunable"):
            cur[key] = True
    return out


async def worktrees(repo: Repo) -> Dict[str, Any]:
    got = await _exec(repo.client, repo.account, repo.top, _git(None, "worktree", "list", "--porcelain"))
    if got["exit_code"] != 0:
        raise _refusal(got, "git worktree did not run.")
    return {"worktrees": parse_worktrees(got["stdout"])}


async def worktree(repo: Repo, op: str, folder: str, branch: Optional[str] = None,
                   create: bool = False) -> Dict[str, Any]:
    """Add or remove a worktree at `folder`, an absolute path the route has
    already held to the person's own folders. Never forced."""
    from src.agent_tools.git_tools import _BRANCH_RE
    if branch is not None and not _BRANCH_RE.match(branch):
        raise GitViewError(400, f"“{branch}” is not a branch name git accepts.")
    if op == "add":
        if create and not branch:
            raise GitViewError(400, "A worktree on a new branch needs the branch's name.")
        argv = (["worktree", "add", "-b", branch, "--", folder] if create
                else ["worktree", "add", "--", folder] + ([branch] if branch else []))
    elif op == "remove":
        argv = ["worktree", "remove", "--", folder]
    else:
        raise GitViewError(400, "A worktree is added or removed.")
    got = await _exec(repo.client, repo.account, repo.top, _git(None, *argv))
    if got["exit_code"] != 0:
        raise _refusal(got, f"git could not {op} that worktree.")
    return await worktrees(repo)



# ── what .gitignore hides (`code-ide` P12, `B2332`) ─────────────────────────

def parse_ignored(raw: str) -> set:
    """The names in one folder that git ignores there, from `git ls-files -z
    --others --ignored --exclude-standard --directory` run in that folder: a
    file is named as it is, an ignored folder with a `/` after it. A path
    deeper down (an ignored file inside a folder that is not ignored) says
    nothing about the folder, so it is left out."""
    out = set()
    for item in raw.split("\0"):
        name = item[:-1] if item.endswith("/") else item
        if name and "/" not in name and name not in (".", ".."):
            out.add(name)
    return out


async def ignored_here(client, account: str, folder: str) -> set:
    """The names directly in `folder` that the project's `.gitignore` files
    (and git's own excludes) hide; empty outside a repository or when git
    cannot answer, so the tree then hides nothing it cannot account for."""
    got = await _exec(client, account, folder, _git(None, "ls-files", "-z", "--others", "--ignored",
                                                    "--exclude-standard", "--directory", "--", "."))
    if got["exit_code"] != 0:
        return set()
    return parse_ignored(got["stdout"])

__all__ = ["GitViewError", "Repo", "open_repo", "status", "base_text", "hunks", "apply_hunk",
           "file_op", "blame", "commit", "worktrees", "worktree", "parse_status", "parse_diff",
           "parse_blame", "parse_worktrees", "HUNK_OPS", "FILE_OPS", "parse_ignored", "ignored_here"]
