# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code surface's routes (`code-ide` P2, `B2321`).

The Code surface edits a project in the caller's own workstation: a folder in
their home, or their own projects folder (`workstation_tools.vet_workspace`,
the same question the chat's workspace picker asks). Every route here acts as
the caller and only the caller — there is no parameter naming whose
workstation, so there is nothing to tamper with — and every path is a path
inside the project the request names, held there before the workstation is
asked and held again by the workstation's own jail.

  GET  /api/code/tree     one folder of the project: its entries, folders
                          first. `?project=&path=` (path relative to it).
  GET  /api/code/file     one file to edit: its text and a fingerprint of the
                          bytes (`sha256`), or `binary: true` with the bytes in
                          base64 when `?as=bytes` (an image or a PDF to preview).
  POST /api/code/file     save it. With `base` (the fingerprint it was opened
                          at) a file someone else changed since is not
                          overwritten: 409, and the fingerprint it has now.
  POST /api/code/entry    a new file or folder, a rename, or a delete — the
                          file tree's own actions.
  POST /api/code/search   find in files and quick open (`ROUTES["search"]`):
                          ripgrep in the workstation, honouring `.gitignore`.
  POST /api/code/watch    what changed in the project after `since`, waiting up
                          to `wait_ms` for something to (`ROUTES["watch"]`).

The editor's settings are a preference of the caller's own
(`PUT /api/prefs/code_editor`, held to a shape by `checked_settings` below).

**Refused to the agent's loopback bridge** (`src/tools/system.py`): these
routes write files as the person at the keyboard. The agent writes through its
own file tools, which go through its own approvals.
"""
from __future__ import annotations

import base64
import hashlib
import posixpath
import shlex
import time
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request

from src.auth_helpers import require_user
from src.workstation_client import WorkstationError
from workstation import protocol as P

#: The largest file the editor opens as text. Past this a file is a log or a
#: dump, and the editor says so rather than freeze the tab drawing it.
EDITOR_MAX_BYTES = 5_000_000
#: Bytes read to tell text from binary: a NUL here, or bytes that are not
#: UTF-8, and the file is shown as binary.
_SNIFF = 8000
#: How long a project the caller opened is taken as vetted. Opening one asks
#: the workstation twice (its health, then the folder); every request after
#: that would ask again for an answer that does not change from one keypress to
#: the next.
_VETTED_S = 30.0
_vetted: Dict[Tuple[str, str], Tuple[float, str]] = {}

ENTRY_ACTIONS = ("new_file", "new_folder", "rename", "delete")

#: `PUT /api/prefs/code_editor`. Each setting, what it may be, and its default.
SETTING_CHOICES: Dict[str, Tuple[Any, ...]] = {
    "keymap": ("default", "vim", "emacs"),
    "autosave": ("off", "focus", "delay"),
    "whitespace": ("none", "trailing", "all"),
}
SETTING_SWITCHES = ("word_wrap", "minimap", "sticky_scroll", "line_numbers",
                    "indent_with_tabs", "bracket_matching", "close_brackets",
                    "highlight_active_line", "fold_gutter")
SETTING_NUMBERS: Dict[str, Tuple[int, int]] = {
    "font_size": (9, 32),
    "tab_size": (1, 8),
}
DEFAULT_SETTINGS: Dict[str, Any] = {
    "keymap": "default", "autosave": "off", "whitespace": "none",
    "word_wrap": False, "minimap": True, "sticky_scroll": True, "line_numbers": True,
    "indent_with_tabs": False, "bracket_matching": True, "close_brackets": True,
    "highlight_active_line": True, "fold_gutter": True,
    "font_size": 14, "tab_size": 4,
    "recent_projects": [],
}
_MAX_RECENT = 10


def checked_settings(value: Any) -> Dict[str, Any]:
    """The editor's settings as they are stored: every key known, every value
    one it may be. Raises `ValueError` with the sentence to show."""
    if value is None:
        return dict(DEFAULT_SETTINGS)
    if not isinstance(value, dict):
        raise ValueError("The editor's settings are an object of setting → value.")
    out = dict(DEFAULT_SETTINGS)
    for key, raw in value.items():
        if key in SETTING_CHOICES:
            if raw not in SETTING_CHOICES[key]:
                raise ValueError(f"“{key}” is one of {', '.join(SETTING_CHOICES[key])}.")
            out[key] = raw
        elif key in SETTING_SWITCHES:
            if not isinstance(raw, bool):
                raise ValueError(f"“{key}” is on or off (true or false).")
            out[key] = raw
        elif key in SETTING_NUMBERS:
            low, high = SETTING_NUMBERS[key]
            if isinstance(raw, bool) or not isinstance(raw, int) or not low <= raw <= high:
                raise ValueError(f"“{key}” is a whole number from {low} to {high}.")
            out[key] = raw
        elif key == "recent_projects":
            if (not isinstance(raw, list) or len(raw) > _MAX_RECENT
                    or not all(isinstance(p, str) and p.startswith("/") and len(p) < 4096
                               for p in raw)):
                raise ValueError(f"“recent_projects” is a list of up to {_MAX_RECENT} "
                                 "folders, each written from /.")
            out[key] = list(dict.fromkeys(raw))
        else:
            raise ValueError(f"The editor has no setting called “{str(key)[:40]}”.")
    return out


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_text(data: bytes) -> bool:
    head = data[:_SNIFF]
    if b"\0" in head:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as e:
        # A file cut at the read limit can end inside a character; anything
        # else that is not UTF-8 is not text the editor can save back as it was.
        return e.start >= len(data) - 3
    return True


def _http(e: WorkstationError) -> HTTPException:
    from routes.workstation_routes import _http_error
    return _http_error(e)


def _rel(raw: Any) -> str:
    """A path inside the project, as given: relative, `/`-separated, never
    climbing out. `""` is the project itself."""
    if raw is None:
        return ""
    if not isinstance(raw, str) or "\x00" in raw or len(raw) > 4096:
        raise HTTPException(400, "A path is text, up to 4096 characters.")
    text = raw.strip().replace("\\", "/")
    if text.startswith("/"):
        raise HTTPException(400, "A path here is written from the project's folder, not from /.")
    norm = posixpath.normpath(text) if text else ""
    if norm in (".", ""):
        return ""
    if norm == ".." or norm.startswith("../"):
        raise HTTPException(400, "That path climbs out of the project.")
    return norm


class _Place:
    """The caller's workstation and the project folder a request names in it."""

    def __init__(self, client, account: str, root: str):
        self.client = client
        self.account = account
        self.root = root

    def path(self, rel: str) -> str:
        from src.agent_tools.workstation_tools import _sensitive, _sensitive_message
        full = posixpath.join(self.root, rel) if rel else self.root
        if _sensitive(full):
            raise HTTPException(403, "The Code surface does not open this: "
                                     + _sensitive_message(rel or self.root) + ".")
        return full

    def rel(self, full: str) -> str:
        return "" if full == self.root else posixpath.relpath(full, self.root)


async def _place(request: Request, project: Any) -> _Place:
    from src.agent_tools.workstation_tools import vet_workspace
    from src.workstation_access import sync_config, workstation_for
    owner = require_user(request)
    auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
    try:
        client, account = workstation_for(owner, auth_manager=auth)
    except WorkstationError as e:
        raise _http(e)
    if not isinstance(project, str) or not project.strip().startswith("/"):
        raise HTTPException(400, "Open a project first: a folder in your workstation, "
                                 "written from /.")
    key = (owner, project.strip())
    now = time.monotonic()
    hit = _vetted.get(key)
    if hit is not None and now - hit[0] < _VETTED_S:
        return _Place(client, account, hit[1])
    try:
        await sync_config(client)   # `B987`: the admin's `sudo` before any file is read
        root = await vet_workspace(owner, project)
    except WorkstationError as e:
        raise _http(e)
    if root is None:
        raise HTTPException(404, "That folder is not one of yours in your workstation: "
                                 "your home or your projects folder, and not a private "
                                 "one like .ssh.")
    if len(_vetted) > 1024:
        _vetted.clear()
    _vetted[key] = (now, root)
    return _Place(client, account, root)


async def _json(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — an empty or broken body is "nothing was sent"
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "The request body is a JSON object.")
    return body


async def _current(place: _Place, full: str) -> Optional[bytes]:
    """The file's bytes now, or None where there is no file."""
    try:
        got = await place.client.read(place.account, full)
    except WorkstationError as e:
        if e.code == "not_found":
            return None
        raise _http(e)
    return got["data"]


def setup_code_routes() -> APIRouter:
    router = APIRouter(prefix="/api/code", tags=["code"])

    @router.get("/tree")
    async def code_tree(request: Request, project: str = "", path: str = ""):
        place = await _place(request, project)
        full = place.path(_rel(path))
        try:
            listing = await place.client.list(place.account, full)
        except WorkstationError as e:
            raise _http(e)
        entries = []
        for e in listing.get("entries") or ():
            name = str(e.get("path") or "")
            if not name or "/" in name:
                continue
            kind = e.get("type") if e.get("type") in P.ENTRY_TYPES else "other"
            entries.append({"name": name, "type": kind, "size": e.get("size"),
                            "mtime": e.get("mtime")})
        entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        return {"project": place.root, "path": place.rel(str(listing.get("path") or full)),
                "entries": entries, "truncated": bool(listing.get("truncated"))}

    @router.get("/file")
    async def code_file(request: Request, project: str = "", path: str = ""):
        rel = _rel(path)
        if not rel:
            raise HTTPException(400, "Name a file to open.")
        place = await _place(request, project)
        full = place.path(rel)
        want_bytes = request.query_params.get("as") == "bytes"
        limit = P.MAX_FILE_BYTES if want_bytes else EDITOR_MAX_BYTES
        try:
            got = await place.client.read(place.account, full, max_bytes=limit)
        except WorkstationError as e:
            raise _http(e)
        data: bytes = got["data"]
        size = int(got.get("size") or len(data))
        truncated = bool(got.get("truncated")) or size > len(data)
        answer = {"path": rel, "size": size, "truncated": truncated}
        if want_bytes:
            answer.update(binary=True, data_b64=base64.b64encode(data).decode())
            return answer
        if truncated:
            answer.update(binary=not _is_text(data[:_SNIFF]), text=None,
                          too_large=True, sha256=None)
            return answer
        if not _is_text(data):
            answer.update(binary=True, text=None, sha256=_sha256(data))
            return answer
        answer.update(binary=False, text=data.decode("utf-8"), sha256=_sha256(data))
        return answer

    @router.post("/file")
    async def code_save(request: Request):
        body = await _json(request)
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file to save.")
        text = body.get("text")
        if not isinstance(text, str):
            raise HTTPException(400, "“text” is the file's contents.")
        data = text.encode("utf-8")
        if len(data) > EDITOR_MAX_BYTES:
            raise HTTPException(413, f"The editor saves files up to {EDITOR_MAX_BYTES:,} bytes.")
        base = body.get("base")
        if base is not None and (not isinstance(base, str) or len(base) != 64):
            raise HTTPException(400, "“base” is the fingerprint the file was opened at.")
        place = await _place(request, body.get("project"))
        full = place.path(rel)
        if base is not None:
            now = await _current(place, full)
            if now is None or _sha256(now) != base:
                raise HTTPException(409, detail={
                    "message": ("This file changed in your workstation after you opened it "
                                "— by a terminal, the agent or another window. Compare, "
                                "then keep yours or take theirs."),
                    "sha256": None if now is None else _sha256(now),
                    "gone": now is None,
                })
        try:
            await place.client.write(place.account, full, data, make_dirs=True)
        except WorkstationError as e:
            raise _http(e)
        return {"path": rel, "size": len(data), "sha256": _sha256(data)}

    @router.post("/entry")
    async def code_entry(request: Request):
        body = await _json(request)
        action = body.get("action")
        if action not in ENTRY_ACTIONS:
            raise HTTPException(400, f"“action” is one of {', '.join(ENTRY_ACTIONS)}.")
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "The project's own folder is not renamed or deleted here.")
        place = await _place(request, body.get("project"))
        full = place.path(rel)
        q = shlex.quote
        if action == "new_file":
            if await _current(place, full) is not None:
                raise HTTPException(409, f"{rel} is already there.")
            try:
                await place.client.write(place.account, full, b"", make_dirs=True)
            except WorkstationError as e:
                raise _http(e)
            return {"path": rel, "type": "file"}
        if action == "new_folder":
            command = f"mkdir -p -- {q(full)}"
        elif action == "rename":
            to = _rel(body.get("to"))
            if not to:
                raise HTTPException(400, "“to” is the new path, inside the project.")
            command = f"mv -n -T -- {q(full)} {q(place.path(to))}"
        else:
            command = f"rm -rf -- {q(full)}"
        try:
            done = await place.client.exec(place.account, command, cwd=place.root, timeout_s=60)
        except WorkstationError as e:
            raise _http(e)
        if done.get("exit_code") != 0:
            said = (done.get("stderr") or "").strip().splitlines()
            raise HTTPException(409, said[-1] if said else "The workstation refused that.")
        if action == "rename":
            # `mv -n` says nothing when the name was taken; the source still
            # being there is how that is told.
            try:
                await place.client.list(place.account, full, max_entries=0)
                raise HTTPException(409, f"{body.get('to')} is already there.")
            except WorkstationError as e:
                if e.code != "not_found":
                    raise _http(e)
            return {"path": _rel(body.get("to")), "from": rel}
        return {"path": rel, "action": action}

    @router.post("/search")
    async def code_search(request: Request):
        body = await _json(request)
        place = await _place(request, body.get("project"))
        ask = {k: body[k] for k in ("action", "query", "regex", "case", "globs", "max_results")
               if k in body}
        ask["path"] = place.path(_rel(body.get("path")))
        try:
            got = await place.client.search(place.account, ask)
        except WorkstationError as e:
            raise _http(e)
        prefix = place.rel(str(got.get("path") or ask["path"]))
        join = (lambda p: posixpath.join(prefix, p)) if prefix else (lambda p: p)
        if "files" in got:
            got["files"] = [join(f) for f in got["files"]]
        for m in got.get("matches") or ():
            m["path"] = join(m["path"])
        got["path"] = prefix
        return got

    @router.post("/watch")
    async def code_watch(request: Request):
        body = await _json(request)
        place = await _place(request, body.get("project"))
        ask = {"path": place.root}
        for k in ("since", "wait_ms"):
            if k in body:
                ask[k] = body[k]
        try:
            got = await place.client.watch(place.account, ask)
        except WorkstationError as e:
            raise _http(e)
        got["path"] = ""
        return got

    return router


__all__ = ["setup_code_routes", "checked_settings", "DEFAULT_SETTINGS", "EDITOR_MAX_BYTES",
           "ENTRY_ACTIONS"]
