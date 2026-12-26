# SPDX-License-Identifier: AGPL-3.0-or-later
"""Find in files and quick open for the Code surface (`code-ide` P1,
`protocol.ROUTES["search"]`).

Run as the account, inside its jail, the way `exec` runs a command: the
daemon resolves the folder and hands this module the backend's `run_as`
prefix. What a `.gitignore` ignores is never searched — a `node_modules` or a
build folder would bury every real match — so the engines are, in order:

  * **ripgrep** (`rg`), which the workstation image carries (`provision.sh`):
    it honours `.gitignore`, `.ignore` and `.git/info/exclude` everywhere,
    in a repository or not.
  * **`git grep` / `git ls-files`** in a repository, where `rg` is missing
    (an older image): `--exclude-standard` is the same ignore rules.
  * **a plain walk**, last, which skips `.git` and the usual build and
    dependency folders by name. The answer names the engine, so the editor can
    say when ignore rules were not applied.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from workstation import protocol as P

# The plain walk's stand-in for ignore rules: folders nobody searches.
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".tox",
                        "dist", "build", ".mypy_cache", ".pytest_cache", "target", ".next"})
_MAX_LINE = 400
_MAX_QUERY = 1000
_MAX_GLOBS = 50


class SearchError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _run(argv: List[str], cwd: Path, env: Dict[str, str]) -> Tuple[int, bytes]:
    try:
        done = subprocess.run(argv, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              timeout=P.SEARCH_TIMEOUT_S, start_new_session=True)
    except subprocess.TimeoutExpired:
        raise SearchError("unavailable", f"The search took longer than "
                                         f"{int(P.SEARCH_TIMEOUT_S)} seconds. Narrow it to a "
                                         "folder or a file pattern.")
    except OSError as e:
        raise SearchError("unavailable", f"The search could not start: {e}.")
    return done.returncode, done.stdout


def _in_repository(prefix: List[str], cwd: Path, env: Dict[str, str]) -> bool:
    if shutil.which("git") is None:
        return False
    code, out = _run([*prefix, "git", "rev-parse", "--is-inside-work-tree"], cwd, env)
    return code == 0 and out.strip() == b"true"


def _clip(text: str) -> str:
    return text if len(text) <= _MAX_LINE else text[:_MAX_LINE] + "…"


def _glob_ok(rel: str, globs: List[str]) -> bool:
    if not globs:
        return True
    wanted = [g for g in globs if not g.startswith("!")]
    unwanted = [g[1:] for g in globs if g.startswith("!")]
    name = rel.rsplit("/", 1)[-1]

    def hit(g: str) -> bool:
        return fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g)

    if any(hit(g) for g in unwanted):
        return False
    return not wanted or any(hit(g) for g in wanted)


class Query:
    def __init__(self, body: Dict):
        self.action = body.get("action") or "text"
        if self.action not in P.SEARCH_ACTIONS:
            raise SearchError("bad_request", f"“action” is one of {', '.join(P.SEARCH_ACTIONS)}.")
        self.query = body.get("query")
        if self.action == "text":
            if not isinstance(self.query, str) or not self.query or len(self.query) > _MAX_QUERY:
                raise SearchError("bad_request", f"“query” is the text to find, up to "
                                                 f"{_MAX_QUERY} characters.")
            if "\x00" in self.query or "\n" in self.query:
                raise SearchError("bad_request", "“query” is one line of text.")
        self.regex = bool(body.get("regex"))
        if self.regex and self.action == "text":
            try:
                re.compile(self.query)
            except re.error as e:
                raise SearchError("bad_request", f"“query” is not a regular expression: {e}.")
        self.case = body.get("case") or "smart"
        if self.case not in P.SEARCH_CASES:
            raise SearchError("bad_request", f"“case” is one of {', '.join(P.SEARCH_CASES)}.")
        globs = body.get("globs") or []
        if (not isinstance(globs, list) or len(globs) > _MAX_GLOBS
                or not all(isinstance(g, str) and g and "\x00" not in g for g in globs)):
            raise SearchError("bad_request", f"“globs” is a list of up to {_MAX_GLOBS} file "
                                             "patterns.")
        self.globs: List[str] = globs
        top = P.SEARCH_MAX_RESULTS if self.action == "text" else P.SEARCH_MAX_FILES
        limit = body.get("max_results")
        if limit is None:
            self.limit = top
        elif isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise SearchError("bad_request", "“max_results” is a whole number from 1.")
        else:
            self.limit = min(limit, top)

    @property
    def insensitive(self) -> bool:
        if self.case == "insensitive":
            return True
        if self.case == "sensitive":
            return False
        return self.query == self.query.lower()


def _rg(q: Query, prefix: List[str], cwd: Path, env: Dict[str, str]) -> Dict:
    # Hidden files are files (`.gitignore`, `.env.example`), as git lists them;
    # the repository's own folder is not.
    argv = [*prefix, "rg", "--no-config", "--no-messages", "--hidden", "--glob", "!.git"]
    for g in q.globs:
        argv += ["--glob", g]
    if q.action == "files":
        code, out = _run([*argv, "--files"], cwd, env)
        if code not in (0, 1):
            raise SearchError("unavailable", "ripgrep could not list the folder.")
        files = sorted(line.decode("utf-8", "replace") for line in out.splitlines() if line)
        return {"files": files[:q.limit], "truncated": len(files) > q.limit}
    argv += ["--json", "--max-columns", str(_MAX_LINE * 2), "--max-columns-preview"]
    argv.append("--ignore-case" if q.insensitive else "--case-sensitive")
    if not q.regex:
        argv.append("--fixed-strings")
    argv += ["--regexp", q.query, "."]
    code, out = _run(argv, cwd, env)
    if code not in (0, 1):
        raise SearchError("unavailable", "ripgrep could not search the folder.")
    matches: List[Dict] = []
    truncated = False
    for raw in out.splitlines():
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if event.get("type") != "match":
            continue
        data = event.get("data") or {}
        path = (data.get("path") or {}).get("text")
        text = (data.get("lines") or {}).get("text")
        if path is None or text is None:
            continue  # a name or line that is not UTF-8 travels as bytes; skipped
        path = path[2:] if path.startswith("./") else path
        subs = data.get("submatches") or [{}]
        line_text = text.rstrip("\n")
        col = len(line_text.encode("utf-8")[:int(subs[0].get("start") or 0)]
                  .decode("utf-8", "replace")) + 1
        matches.append({"path": path, "line": int(data.get("line_number") or 0), "col": col,
                        "text": _clip(line_text)})
        if len(matches) >= q.limit:
            truncated = True
            break
    matches.sort(key=lambda m: (m["path"], m["line"], m["col"]))
    return {"matches": matches, "truncated": truncated}


def _git(q: Query, prefix: List[str], cwd: Path, env: Dict[str, str]) -> Dict:
    # The file patterns are applied here, after git, with the walk's own rule
    # (`_glob_ok`), so the three engines read a pattern the same way.
    if q.action == "files":
        code, out = _run([*prefix, "git", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false",
                          "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd, env)
        if code != 0:
            raise SearchError("unavailable", "git could not list the folder.")
        files = sorted({f.decode("utf-8", "replace") for f in out.split(b"\0") if f})
        files = [f for f in files if (cwd / f).exists() and _glob_ok(f, q.globs)]
        return {"files": files[:q.limit], "truncated": len(files) > q.limit}
    # A regular expression is read as Perl's (`-P`), the dialect closest to
    # the one ripgrep and the walk read (`\d`, `\w`, `\s`, lazy `*?`): POSIX
    # extended (`-E`) has no `\d`, so `const \w+ = \d` would find nothing.
    # A git built without PCRE refuses `-P`; then `-E` is the nearest it has.
    def argv(kind: str) -> List[str]:
        return [*prefix, "git", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false", "grep", "-n", "--column", "-I",
                "-z", "--untracked", "--no-color",
                "-i" if q.insensitive else "--no-ignore-case", kind, "-e", q.query]
    code, out = _run(argv("-P" if q.regex else "-F"), cwd, env)
    if q.regex and code not in (0, 1):
        code, out = _run(argv("-E"), cwd, env)
    if code not in (0, 1):
        raise SearchError("unavailable", "git could not search the folder.")
    matches: List[Dict] = []
    truncated = False
    for raw in out.splitlines():
        parts = raw.split(b"\0", 3)
        if len(parts) != 4:
            continue
        try:
            line, col = int(parts[1]), int(parts[2])
        except ValueError:
            continue
        path = parts[0].decode("utf-8", "replace")
        if not _glob_ok(path, q.globs):
            continue
        matches.append({"path": path, "line": line, "col": col,
                        "text": _clip(parts[3].decode("utf-8", "replace"))})
        if len(matches) >= q.limit:
            truncated = True
            break
    matches.sort(key=lambda m: (m["path"], m["line"], m["col"]))
    return {"matches": matches, "truncated": truncated}


def _walk(q: Query, cwd: Path) -> Dict:
    """The last resort, in this process (already acting as the account)."""
    files: List[str] = []
    for top, dirs, names in os.walk(cwd):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for name in sorted(names):
            rel = os.path.relpath(os.path.join(top, name), cwd).replace(os.sep, "/")
            if _glob_ok(rel, q.globs):
                files.append(rel)
            if len(files) > P.SEARCH_MAX_FILES:
                break
    if q.action == "files":
        return {"files": files[:q.limit], "truncated": len(files) > q.limit}
    flags = re.IGNORECASE if q.insensitive else 0
    pattern = re.compile(q.query if q.regex else re.escape(q.query), flags)
    matches: List[Dict] = []
    for rel in files:
        try:
            with open(cwd / rel, "rb") as f:
                blob = f.read(P.MAX_FILE_BYTES)
        except OSError:
            continue
        if b"\0" in blob[:8000]:
            continue  # a binary file
        for n, line in enumerate(blob.decode("utf-8", "replace").splitlines(), 1):
            m = pattern.search(line)
            if m:
                matches.append({"path": rel, "line": n, "col": m.start() + 1, "text": _clip(line)})
                if len(matches) >= q.limit:
                    return {"matches": matches, "truncated": True}
    return {"matches": matches, "truncated": False}


def search(body: Dict, prefix: List[str], env: Dict[str, str], cwd: Path,
           *, engine: Optional[str] = None) -> Dict:
    """`ROUTES["search"]`'s answer, less "path" (the daemon adds it).
    `engine` forces one (`rg`, `git`, `walk`) — for the tests, which check
    each honours the same rules."""
    q = Query(body)
    chosen = engine
    if chosen is None:
        if shutil.which("rg") is not None:
            chosen = "rg"
        elif _in_repository(prefix, cwd, env):
            chosen = "git"
        else:
            chosen = "walk"
    if chosen == "rg":
        out = _rg(q, prefix, cwd, env)
    elif chosen == "git":
        out = _git(q, prefix, cwd, env)
    else:
        out = _walk(q, cwd)
    out["engine"] = chosen
    return out


__all__ = ["SearchError", "search"]
