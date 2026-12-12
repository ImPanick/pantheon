# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P20 (`B2434`). The Code page, driven by any model.

The owner, 2026-12-05: *"the platform must be reachable via any LLM (Cloud or
Local) - so ensure the proper MCP, routing, and Skills are in place and ready
to be used."* This module is the one place every way in reaches the Code
page's work from:

* the agent's `code` tool (`src/agent_tools/code_tools.py`), which every chat
  model reaches the same way: a model that calls tools natively gets its JSON
  schema, and one that does not writes the same call in a fenced block
  (`src/tool_parsing.py`);
* the Code page's MCP server (`routes/mcp_code_routes.py`), which any MCP
  client outside Pantheon (LM Studio, Claude Desktop, Cursor, an editor)
  reaches with the person's own `pan_` token, over HTTP or through
  `scripts/pantheon_mcp_bridge.py` for a client that only starts programs.

Every action runs as the person the call is for, in that person's own
workstation, through the same code the Code page's own routes use: files
through `run_in_workstation` (so an agent's change is pending review, the live
documents keep every keystroke, and a checkpoint is taken), the review list
through `code_pending`, tests through `code_tests`, problems through
`code_lsp`. Pantheon's own folders are refused on every path
(`src/system_paths.py`). Opening a project here moves the person's Code page
to it (`src/code_focus.py`).
"""

from __future__ import annotations

import asyncio
import json
import posixpath
from typing import Any, Dict, List, Optional, Tuple

#: Actions that only look.
READ_ACTIONS = ("projects", "open", "tree", "read", "search", "pending", "problems", "tests",
                "test_results", "cleanup")
#: Actions that change a file, run something, or settle a review.
WRITE_ACTIONS = ("write", "edit", "run", "run_tests", "accept", "deny")
ACTIONS = READ_ACTIONS + WRITE_ACTIONS
#: What the in-chat `code` tool offers: the chat already has its own file and
#: shell tools, and accepting or denying an agent's change is the person's.
AGENT_ACTIONS = ("projects", "open", "tree", "search", "pending", "problems", "tests",
                 "run_tests", "test_results", "cleanup")

_ALIASES = {"list_projects": "projects", "open_project": "open", "switch": "open",
            "ls": "tree", "files": "tree", "cat": "read", "grep": "search", "find": "search",
            "review": "pending", "changes": "pending", "diagnostics": "problems",
            "errors": "problems", "discover_tests": "tests", "test": "run_tests",
            "results": "test_results", "save": "write", "replace": "edit", "shell": "run",
            "bash": "run", "approve": "accept", "reject": "deny",
            "clean": "cleanup", "clean_up": "cleanup", "stale": "cleanup", "build_output": "cleanup"}

TREE_MAX = 400
READ_MAX = 400_000
SEARCH_MAX = 200
OUTPUT_CLIP = 30_000


class DriveError(Exception):
    """A refusal said to the caller: `status` as HTTP would say it."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def parse(content: Any, *, allowed=ACTIONS) -> Dict[str, Any]:
    """The call's arguments: a JSON object (or a dict) with `action`."""
    raw: Any = content
    if not isinstance(raw, dict):
        text = str(content or "").strip()
        if not text.startswith("{"):
            raise DriveError(400, '`code` arguments are a JSON object, such as '
                                  '{"action": "open", "project": "keystone-inc"}.')
        try:
            raw = json.loads(text)
        except ValueError:
            raise DriveError(400, "`code` arguments are a JSON object.")
        if not isinstance(raw, dict):
            raise DriveError(400, "`code` arguments are a JSON object.")
    action = str(raw.get("action") or "").strip().lower().replace("-", "_").replace(" ", "_")
    action = _ALIASES.get(action, action)
    if action not in allowed:
        raise DriveError(400, f"“{raw.get('action')}” is not a `code` action here. It is one of "
                              f"{', '.join(allowed)}.")
    return {**raw, "action": action}


def command_line(content: Any) -> str:
    try:
        args = parse(content)
    except DriveError:
        return str(content or "").strip()[:200]
    bits = [args["action"]]
    for k in ("project", "path", "query", "command"):
        if isinstance(args.get(k), str) and args[k].strip():
            bits.append(args[k].strip()[:120])
    return " ".join(bits)


class Place:
    """The person's workstation, and the project a call names in it."""

    def __init__(self, owner: str, client, account: str, home: str, roots: List[str],
                 root: Optional[str]):
        self.owner, self.client, self.account = owner, client, account
        self.home, self.roots, self.root = home, roots, root

    def need_project(self) -> str:
        if not self.root:
            raise DriveError(400, "Open a project first: {\"action\": \"open\", \"project\": "
                                  "\"<name or path>\"}. {\"action\": \"projects\"} lists them.")
        return self.root

    def path(self, rel: Any, *, need: bool = True) -> Tuple[str, str]:
        """`(relative, full)` for a path in the project, refused when it
        climbs out or is a private or Pantheon's own folder."""
        from src.agent_tools.workstation_tools import _sensitive, _sensitive_message
        root = self.need_project()
        text = str(rel or "").strip().replace("\\", "/")
        if not text:
            if need:
                raise DriveError(400, "Name a file, written from the project's folder.")
            return "", root
        if "\x00" in text or len(text) > 4096:
            raise DriveError(400, "A path is text, up to 4096 characters.")
        full = posixpath.normpath(text if text.startswith("/") else posixpath.join(root, text))
        if full != root and not full.startswith(root.rstrip("/") + "/"):
            raise DriveError(400, f"{text} is not in the project {posixpath.basename(root)}.")
        if _sensitive(full):
            raise DriveError(403, _sensitive_message(text))
        return ("" if full == root else posixpath.relpath(full, root)), full


async def place_for(owner: Optional[str], project: Any = None, *,
                    workspace: Optional[str] = None) -> Place:
    """The person's workstation, and `project` (a path, or a name in their
    projects folders) or else the chat's own `workspace`, vetted."""
    from src.agent_tools.workstation_tools import (_home_path, project_roots, station_folder,
                                                   vet_workspace)
    from src.workstation_access import routes_tools, sync_config, workstation_for
    from src.workstation_client import WorkstationError
    if not owner:
        raise DriveError(401, "Sign in first.")
    if not routes_tools(owner):
        raise DriveError(409, "The Code page works in your workstation, and your work does not "
                              "run there. An admin turns the workstation on.")
    try:
        client, account = workstation_for(owner)
        daemon = await sync_config(client)
        home = await _home_path(client, account)
    except WorkstationError as e:
        raise DriveError(503, e.as_result().get("error") or "The workstation did not answer.")
    roots = project_roots(daemon, account, home)
    want = project.strip() if isinstance(project, str) and project.strip() else None
    if want is None and workspace:
        want, _ = station_folder(owner, account, workspace, daemon)
    root = None
    if want:
        if not want.startswith("/"):
            want = await _by_name(client, account, roots, want)
        try:
            root = await vet_workspace(owner, want)
        except WorkstationError as e:
            raise DriveError(503, e.as_result().get("error") or "The workstation did not answer.")
        if root is None or root.rstrip("/") in [r.rstrip("/") for r in roots + [home]]:
            raise DriveError(404, f"{project or want} is not one of your projects. "
                                  "{\"action\": \"projects\"} lists them.")
    return Place(owner, client, account, home, roots, root)


async def _by_name(client, account: str, roots: List[str], name: str) -> str:
    from routes.code_routes import workstation_projects
    for p in await workstation_projects(client, account, roots):
        if p["name"].casefold() == name.casefold():
            return p["path"]
    raise DriveError(404, f"No project is named {name}. {{\"action\": \"projects\"}} lists them.")


def _clip(text: str) -> str:
    return text if len(text) <= OUTPUT_CLIP else text[:OUTPUT_CLIP] + "\n…(cut)"


async def act(owner: Optional[str], args: Dict[str, Any], *, agent: Optional[str] = None,
              session_id: Optional[str] = None, workspace: Optional[str] = None,
              by: str = "agent") -> Dict[str, Any]:
    """One parsed call: `{"text": what to tell the model, "data": the same as
    data}`. Raises `DriveError`."""
    from src.workstation_client import WorkstationError
    action = args["action"]
    place = await place_for(owner, args.get("project"), workspace=workspace)
    try:
        return await _ACTS[action](place, args, agent=agent, session_id=session_id, by=by)
    except WorkstationError as e:
        raise DriveError(502, e.as_result().get("error") or "The workstation did not answer.")


async def _projects(place: Place, args, **_):
    from routes.code_routes import workstation_projects
    got = await workstation_projects(place.client, place.account, place.roots)
    if not got:
        return {"text": "No projects yet. Make a folder in your projects folder "
                        f"({place.roots[0]}) and open it.", "data": {"projects": []}}
    rows = [f"{p['name']}  {p['path']}" for p in got]
    return {"text": "\n".join(rows), "data": {"projects": got}}


async def _open(place: Place, args, *, agent=None, **_):
    """Opens the project: the person's Code page moves to it (or offers to),
    and the answer is its top folder."""
    from src import code_focus
    root = place.need_project()
    name = ""
    if agent:
        from src.code_children import name_of
        name = await asyncio.to_thread(name_of, place.owner, agent)   # `B1223`
    code_focus.note(place.owner, root, agent=agent, name=name or ("The agent" if agent else "You"),
                    path=posixpath.join(root, args["path"]) if isinstance(args.get("path"), str)
                    and args["path"].strip() else "")
    tree = await _tree(place, {"path": ""})
    return {"text": f"Opened {posixpath.basename(root)} ({root}). The Code page follows it.\n"
                    + tree["text"], "data": {"project": root, **tree["data"]}}


async def _tree(place: Place, args, **_):
    from src.agent_tools.workstation_tools import is_system_folder
    rel, full = place.path(args.get("path"), need=False)
    recursive = bool(args.get("recursive"))
    got = await place.client.list(place.account, full, recursive=recursive, max_entries=TREE_MAX)
    entries = []
    for e in got.get("entries") or []:
        path = str(e.get("path") or "")
        if any(is_system_folder(part) and part not in (".github", ".vscode") for part in
               path.split("/")[:-1] if part):
            continue
        entries.append({"path": posixpath.join(rel, path) if rel else path,
                        "type": e.get("type"), "size": e.get("size")})
    rows = [f"{e['path']}{'/' if e['type'] == 'dir' else ''}" for e in entries]
    more = " (more not shown)" if got.get("truncated") else ""
    return {"text": "\n".join(rows) + more if rows else "(empty folder)",
            "data": {"path": rel, "entries": entries, "truncated": bool(got.get("truncated"))}}


async def _read(place: Place, args, **_):
    from src.agent_tools.workstation_tools import _sensitive, _sensitive_message
    rel, full = place.path(args.get("path"))
    got = await place.client.read(place.account, full, max_bytes=READ_MAX)
    if _sensitive(str(got.get("path") or "")):
        raise DriveError(403, _sensitive_message(rel))
    data: bytes = got["data"]
    if b"\0" in data[:8192]:
        return {"text": f"{rel} is a binary file ({got.get('size')} bytes).",
                "data": {"path": rel, "binary": True, "size": got.get("size")}}
    text = data.decode("utf-8", "replace")
    cut = " (cut at the read limit)" if got.get("truncated") else ""
    return {"text": text + (f"\n…{cut}" if cut else ""),
            "data": {"path": rel, "text": text, "truncated": bool(got.get("truncated"))}}


async def _search(place: Place, args, **_):
    query = args.get("query")
    if not isinstance(query, str) or not query.strip() or len(query) > 500:
        raise DriveError(400, "search needs “query”: the text (or, with regex true, the pattern).")
    rel, full = place.path(args.get("path"), need=False)
    body = {"action": "text", "path": full, "query": query, "regex": bool(args.get("regex")),
            "case": "sensitive" if args.get("case") is True else "smart", "max_results": SEARCH_MAX}
    got = await place.client.search(place.account, body)
    hits = got.get("matches") or []
    rows = []
    for h in hits[:SEARCH_MAX]:
        p = posixpath.join(rel, str(h.get("path") or "")) if rel else str(h.get("path") or "")
        rows.append(f"{p}:{h.get('line')}: {str(h.get('text') or '').strip()[:200]}")
    return {"text": "\n".join(rows) or f"No match for {query}.", "data": {"matches": hits[:SEARCH_MAX]}}


async def _pending(place: Place, args, **_):
    from src import code_pending as CP
    got = await CP.listing(place.client, place.account, place.home, place.need_project())
    files = [f"{f['path']}{' (new file)' if f.get('new') else ''}" for f in got.get("files") or []]
    if not files:
        return {"text": "Nothing is waiting for review.", "data": got}
    return {"text": "Waiting for review (accept or deny in the Code page):\n" + "\n".join(files),
            "data": got}


async def _problems(place: Place, args, **_):
    from src import code_lsp as L
    got = await L.problems(place.account, place.need_project(), wait_s=2.0)
    rows = []
    for path, items in (got.get("files") or {}).items():
        for d in items[:50]:
            start = (d.get("range") or {}).get("start") or {}
            rows.append(f"{path}:{int(start.get('line') or 0) + 1}: {d.get('severity')}: "
                        f"{' '.join(str(d.get('message') or '').split())[:300]}")
    return {"text": "\n".join(rows[:300]) or "No problems the language servers know of now.",
            "data": got}


async def _cleanup(place: Place, args, **_):
    """`code-ide` P31 (`B2523`): the project's stale build and test output,
    listed. It only lists: removing is the person's, ticked and confirmed in
    the Code page (`src/code_cleanup.py`), so an agent asks them."""
    from src import code_cleanup as CC
    got = await CC.scan(place.client, place.account, place.need_project())
    items = got.get("items") or []
    if not items:
        return {"text": "No stale build or test output in this project.", "data": got}

    def size(n: int) -> str:
        for unit in ("bytes", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
            n /= 1024
        return f"{n} bytes"
    rows = [f"{it['path']}  ({it['kind']}, {int(it['files']):,} files, {size(int(it['bytes']))})"
            f"{'' if it.get('ticked') else '  [not ticked: it comes back only with an install]'}"
            for it in items[:200]]
    text = ("Stale build and test output (made again by a build, a test run or an install; "
            "nothing git tracks is listed):\n" + "\n".join(rows) +
            f"\nIn all: {int(got.get('files') or 0):,} files, {size(int(got.get('bytes') or 0))}."
            "\nNothing was removed. Removing is the person's: ask them, and they tick what goes "
            "in the Code page (the broom in the files bar, “Clean up build and test output”).")
    return {"text": text, "data": got}


async def _tests(place: Place, args, **_):
    from src import code_tests as T
    try:
        got = await T.discover(place.client, place.account, place.need_project())
    except T.TestsError as e:
        raise DriveError(e.status, e.message)
    tests = got.get("tests") or []
    rows = [f"{t['id']}  {t.get('name')}" for t in tests[:300]]
    return {"text": "\n".join(rows) or "No tests found.", "data": got}


async def _run_tests(place: Place, args, **_):
    from src import code_tests as T
    ids = [str(i) for i in args.get("ids") or [] if isinstance(i, (str, int))]
    files = [str(f) for f in args.get("files") or [] if isinstance(f, str)]
    try:
        got = await T.run(place.client, place.account, place.need_project(), ids=ids or None,
                          files=files or None, by="agent")
    except T.TestsError as e:
        raise DriveError(e.status, e.message)
    return {"text": _say_results(got), "data": got}


async def _test_results(place: Place, args, **_):
    from src import code_tests as T
    got = T.last(place.account, place.need_project())
    if not got:
        return {"text": "No test run yet in this project.", "data": {}}
    return {"text": _say_results(got), "data": got}


def _say_results(got: Dict[str, Any]) -> str:
    from src import code_tests as T
    results = got.get("results") or []
    counts: Dict[str, int] = {}
    for r in results:
        counts[r.get("status")] = counts.get(r.get("status"), 0) + 1
    head = ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "no results"
    fails = [f"{r.get('id')}: {T.failure_text(r)[:600]}" for r in results if r.get("status") == "failed"]
    return _clip("\n".join([head] + fails[:20]))


async def _station(place: Place, tool: str, content: Any, *, agent=None, session_id=None):
    from src.agent_tools.workstation_tools import run_in_workstation
    _desc, result = await run_in_workstation(tool, content, owner=place.owner, session_id=session_id,
                                             workspace=place.need_project(), agent=agent)
    if result.get("error"):
        raise DriveError(400, str(result["error"]))
    return result


async def _write(place: Place, args, *, agent=None, session_id=None, **_):
    rel, full = place.path(args.get("path"))
    text = args.get("text", args.get("content"))
    if not isinstance(text, str):
        raise DriveError(400, "write needs “text”: the whole file.")
    await _station(place, "write_file", json.dumps({"path": full, "content": text}),
                   agent=agent, session_id=session_id)
    return {"text": f"Wrote {rel}. It is waiting for review in the Code page.",
            "data": {"path": rel, "pending": True}}


async def _edit(place: Place, args, *, agent=None, session_id=None, **_):
    rel, full = place.path(args.get("path"))
    old, new = args.get("old"), args.get("new")
    if not isinstance(old, str) or not old or not isinstance(new, str):
        raise DriveError(400, "edit needs “old” (text now in the file, once) and “new”.")
    await _station(place, "edit_file", json.dumps({"path": full, "old_string": old,
                                                   "new_string": new}),
                   agent=agent, session_id=session_id)
    return {"text": f"Edited {rel}. It is waiting for review in the Code page.",
            "data": {"path": rel, "pending": True}}


async def _run(place: Place, args, *, agent=None, session_id=None, **_):
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        raise DriveError(400, "run needs “command”: the shell command, run in the project.")
    from src.agent_tools.workstation_tools import run_in_workstation
    _desc, result = await run_in_workstation("bash", command, owner=place.owner,
                                             session_id=session_id, workspace=place.need_project(),
                                             agent=agent)
    out = str(result.get("output") or result.get("stdout") or "")
    err = str(result.get("error") or result.get("stderr") or "")
    code = result.get("exit_code")
    return {"text": _clip(out + (("\n" + err) if err else "") + f"\n(exit {code})"),
            "data": {"exit_code": code, "output": _clip(out), "error": _clip(err)}}


async def _accept(place: Place, args, **_):
    from src import code_pending as CP
    paths = args.get("paths") or ([args["path"]] if isinstance(args.get("path"), str) else [])
    rels = [place.path(p)[0] for p in paths if isinstance(p, str)]
    if not rels:
        got = await CP.listing(place.client, place.account, place.home, place.need_project())
        rels = [f["path"] for f in got.get("files") or []]
    done = await CP.accept_all(place.client, place.account, place.home, place.need_project(), rels)
    return {"text": f"Accepted {len(done['accepted'])} file(s).", "data": done}


async def _deny(place: Place, args, **_):
    from src import code_pending as CP
    rel, _full = place.path(args.get("path"))
    try:
        got = await CP.deny(place.client, place.account, place.home, place.need_project(), rel,
                            reason=args.get("reason"), lines=args.get("lines"),
                            removed=args.get("removed") or "")
    except CP.PendingError as e:
        raise DriveError(e.status, e.message)
    return {"text": got.get("message") or f"Denied the change in {rel}.", "data": got}


_ACTS = {"projects": _projects, "open": _open, "tree": _tree, "read": _read, "search": _search,
         "pending": _pending, "problems": _problems, "tests": _tests, "run_tests": _run_tests,
         "test_results": _test_results, "write": _write, "edit": _edit, "run": _run,
         "accept": _accept, "deny": _deny, "cleanup": _cleanup}
