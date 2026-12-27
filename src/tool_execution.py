# SPDX-License-Identifier: AGPL-3.0-or-later
"""
tool_execution.py

Tool dispatcher and result formatter for the agent loop.
Routes tool blocks to MCP servers or native implementations.

Extracted from agent_tools.py.
"""

import asyncio
import collections
import contextvars
import json
import logging
import os
import pathlib
import re
import sys
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple



from src.tool_security import (
    BUILTIN_EMAIL_TOOLS,
    email_tool_policy_names,
    is_public_blocked_tool,
    non_admin_refusal,
    owner_is_admin,
)
from src.tool_capabilities import ToolRunSecurityContext, asks_every_time, blocked_tool_result
from src.tool_approvals import ExactToolApproval
from src.tool_policy import ToolPolicy
from src.constants import MAX_OUTPUT_CHARS, MAX_READ_CHARS, MAX_DIFF_LINES, DATA_DIR
from src.owner_identity import normalize_owner
from src import nobody_mode   # `B2097`
from src.result_shaping import compact_json, shape_terminal_output   # `B2135`
from src.failure_explain import FAILURE_KEY, failure_fields, failure_text   # `B2340`
from src.tool_utils import _truncate, get_mcp_manager


class _MissingToolSecurityContext:
    pass


class _NoToolSecurityContext:
    """Explicit sentinel for non-agent callers that have no run provenance."""


_MISSING_TOOL_SECURITY_CONTEXT = _MissingToolSecurityContext()
NO_TOOL_SECURITY_CONTEXT = _NoToolSecurityContext()

# Persistent working directory for agent subprocesses.
# Resolves to <repo_root>/data, which is the bind-mounted volume in Docker
# (/app/data) and the local data directory for manual installs.
# Using this as cwd and HOME prevents the agent from silently creating files
# in ephemeral container layers that are lost on the next rebuild.
_AGENT_WORKDIR = DATA_DIR



# ---------------------------------------------------------------------------
# Path confinement for read_file / write_file
# ---------------------------------------------------------------------------
# read_file + write_file are admin-only tools, but the path the agent
# supplies is model-controlled. Prompt-injection in an admin's chat can
# weaponise "read /etc/shadow" or "write ~/.ssh/authorized_keys" without
# the admin noticing.
#
# Policy:
#   1. Sensitive-subpath deny list — checked FIRST. Blocks .ssh,
#      .gnupg, shell rc files, token/env files even if the root above
#      them is on the allowlist.
#   2. Allowlist — only the directories the agent legitimately needs
#      (project data/, system tmp). $HOME is NOT on the default list.
#   3. Opt-in extra roots — admin can add broader roots via the
#      "tool_path_extra_roots" setting (list of path strings).
# ---------------------------------------------------------------------------

_SENSITIVE_BASENAMES: set[str] = {
    ".ssh", ".gnupg", ".gitconfig",
    ".bashrc", ".bash_profile", ".bash_logout",
    ".zshrc", ".zprofile", ".zshenv",
    ".profile", ".tcshrc", ".cshrc",
    ".env", ".netrc",
}

_SENSITIVE_FILE_PATTERNS: tuple[str, ...] = (
    "authorized_keys", "id_rsa", "id_ed25519", "id_ecdsa",
    "known_hosts",
)

# Case-folded views used for matching. On a case-insensitive filesystem
# (Windows, default macOS) ".SSH/AUTHORIZED_KEYS" and ".env" resolve to the
# same protected files as their lowercase forms, so the deny-list has to fold
# case before comparing — the sibling resolver already normcases paths for the
# same reason. casefold (not os.path.normcase) because normcase is a no-op on
# POSIX, which is exactly where the macOS read-exfil path lives.
_SENSITIVE_BASENAMES_CF: frozenset[str] = frozenset(b.casefold() for b in _SENSITIVE_BASENAMES)
_SENSITIVE_FILE_PATTERNS_CF: frozenset[str] = frozenset(p.casefold() for p in _SENSITIVE_FILE_PATTERNS)


def _is_sensitive_path(resolved: str) -> bool:
    """Return True if *resolved* falls under a sensitive directory or
    matches a sensitive filename — regardless of what root it sits under.

    Matching is case-insensitive: on Windows / default macOS a case-variant
    name (``.SSH``, ``AUTHORIZED_KEYS``, ``Id_Rsa``) points at the same file as
    the lowercase form, so a case-sensitive check would let it slip past the
    deny-list in every file tool that relies on it.
    """
    parts = [p.casefold() for p in resolved.split(os.sep)]
    filename = parts[-1] if parts else ""

    # Check if any path component is a sensitive directory.
    for part in parts:
        if part in _SENSITIVE_BASENAMES_CF:
            return True

    # `code-ide` P19 (`B2433`): the folders a home keeps Pantheon's own state
    # in (`src/system_paths.py`), on this machine and in a workstation.
    from src.system_paths import in_home_state
    if in_home_state(resolved):
        return True

    # Check filename against known sensitive files.
    return filename in _SENSITIVE_FILE_PATTERNS_CF


#: Said to the model, so it is said the way a person would want it said: what
#: the path is, and where the work it is trying to do belongs instead.
_INSTALL_RECORD_REFUSAL = (
    "path '{path}' is one of Pantheon's own records (its settings, accounts, "
    "memory or database), which the agent's file tools do not read or write. "
    "Use the matching tool for memory or settings; put new work in the projects "
    "folder (get_workspace says where)."
)


def _is_install_record(resolved: str) -> bool:
    """Whether *resolved* is one of this install's own records. `B1418`.

    **Measured before this existed**, with no workspace bound, through the
    real `_resolve_tool_path`: `auth.json`, `app.db`, `memory.json`,
    `settings.json`, `sessions.json` and `user_prefs.json` were all
    REACHABLE — readable and writable by the model's `read_file` and
    `write_file`, because the data directory is the default root ("the agent's
    primary workspace") and the deny list above is about SSH keys and shell
    rc files. The model could read the install's credentials and overwrite
    its memory, its settings and its sessions, and nothing between it and the
    file said no. The owner's word for it was *system-level things which
    should be protected*.

    **By location, not by name**, and the distinction is what keeps this from
    being a new bug. A project the agent is building may well have its own
    `auth.json` or `settings.json`; a name rule would refuse the person's own
    files to protect the install's. So the rule is two places:

      * **a file directly in the data directory.** Every record the install
        keeps lives at its top level — the ones named above, the database's
        `-wal`/`-shm`, `cookbook_state.json`, `note_pings_admin.json`,
        `memory_tidy_state.json` — and a state file added next year will too.
        A list of names would drift past it; a location does not. Content
        lives in subdirectories (`projects/`, `uploads/`, `generated_images/`,
        and folders a person made), and every one of them stays reachable.
      * **anything under `ssh/`**, which holds the Cookbook's remote-server
        identity. `id_ed25519` itself was already refused by name; its
        `config` and `known_hosts` neighbours were not all covered.

    A new file in the top level is refused as well — a model writing a fresh
    `notes.txt` beside `auth.json` is indistinguishable from one writing a
    record, and `projects/` is where new work goes (`B1417`).
    """
    from src.constants import DATA_DIR
    try:
        data = os.path.normcase(os.path.realpath(DATA_DIR))
    except OSError:
        return False
    target = os.path.normcase(resolved)
    parent = os.path.dirname(target)
    if parent == data and not os.path.isdir(resolved):
        return True
    # `ssh/` holds the install's keys; `mcp_oauth/` holds the Gmail OAuth
    # client secret and refresh token (`MCP_OAUTH_DIR`); `labels/` and
    # `label-backups/` hold the label compartments and their backups
    # (`B2427`); `retired/` holds the account and session files a migration
    # replaced (`B2453`). None is the agent's to read, list or search.
    from src.retired_stores import RETIRED_DIRNAME
    for private in (os.path.join(data, "ssh"), os.path.join(data, "mcp_oauth"),
                    os.path.join(data, "labels"), os.path.join(data, "label-backups"),
                    os.path.join(data, RETIRED_DIRNAME)):
        try:
            if target == private or os.path.commonpath([target, private]) == private:
                return True
        except ValueError:
            continue
    return False


def _hidden_from_search(resolved: str) -> bool:
    """What `grep`, `glob` and `ls` leave out of a walk: what `read_file` refuses. `B1782`.

    `_resolve_tool_path` refuses a sensitive path and an install record
    (`B1418`), but the three search tools walk a root and never pass each file
    through it. With no workspace bound the root is the data directory, so
    `grep` printed the lines of `auth.json` (TOTP secrets), `sessions.json`
    (live login tokens) and `.app_key` (the key every stored secret is
    encrypted with), and `glob`/`ls` listed them, with no card at any rung.
    Upstream Odysseus closed the same hole in its advisory 934d23c0; this is
    Pantheon's rule applied to the walks, not upstream's allowlist, so a
    project's own `auth.json` and every content folder stay searchable.
    """
    from src.system_paths import in_install
    return _is_sensitive_path(resolved) or _is_install_record(resolved) or in_install(resolved)


def _system_refusal(raw_path: str, resolved: str) -> Optional[str]:
    """`code-ide` P19 (`B2433`): the sentence refusing a path that is one of
    Pantheon's own folders (`src/system_paths.py`), or None."""
    from src import system_paths as SP
    if SP.in_home_state(resolved) or SP.in_install(resolved):
        return SP.REFUSAL.format(path=raw_path)
    return None


def _tool_path_roots() -> list[str]:
    """Return the list of directory roots that read_file / write_file
    may touch. Default: project data/ + system temp dirs. Extra roots
    are loaded from the ``tool_path_extra_roots`` setting.
    """
    roots: list[str] = []

    # Project data directory — the agent's primary workspace.
    from src.constants import DATA_DIR
    roots.append(DATA_DIR)

    # /tmp (and its macOS realpath /private/tmp).
    roots.append("/tmp")
    try:
        private_tmp = os.path.realpath("/tmp")
        if private_tmp != "/tmp":
            roots.append(private_tmp)
    except OSError:
        pass

    # $TMPDIR — per-user temp root on macOS (e.g. /var/folders/.../T/).
    tmpdir = os.environ.get("TMPDIR")
    if tmpdir:
        roots.append(tmpdir)

    # Opt-in extra roots from settings.
    try:
        from src.settings import get_setting
        extra = get_setting("tool_path_extra_roots")
        if isinstance(extra, list):
            roots.extend(str(r) for r in extra if r)
    except Exception:
        pass

    # Deduplicate; resolve symlinks so containment is unambiguous.
    seen: set[str] = set()
    out: list[str] = []
    for r in roots:
        try:
            real = os.path.realpath(r)
        except OSError:
            continue
        if real in seen:
            continue
        seen.add(real)
        out.append(real)
    return out


def _resolve_tool_path(raw_path: str) -> str:
    """Resolve and confine a model-supplied path.

    Order of checks:
      1. Non-empty path.
      2. Sensitive-subpath deny list (blocks .ssh, .gnupg, etc.
         even when the root is on the allowlist).
      3. Allowlist containment (must land under one of the roots).

    Returns the realpath on success. Raises ValueError on rejection.
    Symlinks are resolved before comparison.

    When a workspace is active for this turn, paths are confined to it instead
    of the default allowlist (see _resolve_tool_path_in_workspace).
    """
    ws = get_active_workspace()
    if ws:
        return _resolve_tool_path_in_workspace(ws, raw_path)
    if raw_path is None or not str(raw_path).strip():
        raise ValueError("path is required")
    expanded = os.path.expanduser(str(raw_path).strip())
    resolved = os.path.realpath(expanded)

    said = _system_refusal(raw_path, resolved)
    if said:
        raise ValueError(said)
    if _is_sensitive_path(resolved):
        raise ValueError(
            f"path '{raw_path}' is inside a sensitive directory "
            f"(e.g. .ssh, .gnupg) or matches a sensitive filename"
        )
    if _is_install_record(resolved):
        raise ValueError(_INSTALL_RECORD_REFUSAL.format(path=raw_path))

    for root in _tool_path_roots():
        if resolved == root:
            return resolved
        try:
            common = os.path.commonpath([resolved, root])
        except ValueError:
            continue
        if common == root:
            return resolved
    raise ValueError(
        f"path '{raw_path}' is outside the allowed roots"
    )


def _resolve_tool_path_in_workspace(workspace: str, raw_path: str) -> str:
    """Confine a model-supplied path to the active workspace.

    Layered on top of upstream's path policy: the workspace is the allowed
    root (relative paths resolve under it; paths that escape it are rejected),
    and the sensitive-file deny list (.ssh, .gnupg, id_rsa, …) still applies
    inside it. When no workspace is set, callers use _resolve_tool_path (the
    default data/tmp allowlist) instead.
    """
    if raw_path is None or not str(raw_path).strip():
        raise ValueError("path is required")
    base = os.path.realpath(workspace)
    expanded = os.path.expanduser(str(raw_path).strip())
    candidate = expanded if os.path.isabs(expanded) else os.path.join(base, expanded)
    resolved = os.path.realpath(candidate)
    said = _system_refusal(raw_path, resolved)
    if said:
        raise ValueError(said)
    if _is_sensitive_path(resolved):
        raise ValueError(
            f"path '{raw_path}' is inside a sensitive directory "
            f"(e.g. .ssh, .gnupg) or matches a sensitive filename"
        )
    # `B1418`. In the workspace branch too: a workspace bound to the data
    # directory itself would otherwise put every record "inside" it.
    if _is_install_record(resolved):
        raise ValueError(_INSTALL_RECORD_REFUSAL.format(path=raw_path))
    if resolved != base:
        # normcase so containment holds on case-insensitive filesystems
        # (Windows, default macOS): it lowercases on Windows and is a no-op on
        # POSIX. commonpath raises ValueError across Windows drives (C: vs D:)
        # or mixed abs/rel — both mean "outside", so the except rejects them.
        nbase = os.path.normcase(base)
        try:
            if os.path.commonpath([os.path.normcase(resolved), nbase]) != nbase:
                raise ValueError
        except ValueError:
            raise ValueError(f"path '{raw_path}' is outside the workspace ({workspace})")
    return resolved



# ---------------------------------------------------------------------------
# Active workspace (per-turn, context-local)
# ---------------------------------------------------------------------------
# Set ONCE in execute_tool_block from the request's `workspace`. The path
# resolvers (_resolve_tool_path / _resolve_search_root) and the subprocess cwd
# helper (agent_cwd) read it from here, so confinement is enforced in a single
# place: any tool that resolves paths through these helpers is confined
# automatically and cannot accidentally bypass the workspace. contextvars are
# task-local, so concurrent turns don't leak into each other.
_active_workspace: contextvars.ContextVar = contextvars.ContextVar(
    "agent_active_workspace", default=None
)


def get_active_workspace() -> Optional[str]:
    """The folder the agent is confined to this turn, or None."""
    return _active_workspace.get()


# ---------------------------------------------------------------------------
# The person a tool call acts for (per-call, context-local)
# ---------------------------------------------------------------------------
# `B1179`. Set in execute_tool_block beside the workspace, from the same
# `owner` every gate above the tool asks about, and reset on the way out.
# `src.tools._common._internal_headers` reads it when its caller names nobody,
# so every tool loopback carries `X-Pantheon-Owner` and `B1175`'s
# `require_admin` asks about that person. Until 2026-10-03 Forge's tools called
# `_internal_headers()` with no owner at sixteen sites — two of them in helpers
# that are never handed one (`_cookbook_servers`, `_cookbook_env_for_host`) —
# so their loopback named nobody, which `require_admin` answers as Pantheon
# itself. Measured on the real app with `AUTH_ENABLED=true`: bob, not an admin,
# 403 on `GET /api/cookbook/state` in person and 200 through his assistant's
# `list_serve_presets`. One binding here rather than an `owner=` at every call
# site, for the reason the workspace has one: a site added later is covered
# without anyone remembering to pass it. Unbound — the scheduler's actions,
# the Forge lifecycle loop, anything not inside a tool call — it is None and
# the loopback names nobody, as before.
_tool_person: contextvars.ContextVar = contextvars.ContextVar(
    "agent_tool_person", default=None
)


def get_tool_person() -> Optional[str]:
    """The person the running tool call acts for, or None outside one."""
    return _tool_person.get()


# ---------------------------------------------------------------------------
# A hired agent's run (per-call, context-local)
# ---------------------------------------------------------------------------
# `B1646`. Set in execute_tool_block beside the workspace, from the turn's
# `ToolPolicy.hired` (the task engine's, for a hire's run), and reset on the
# way out. A hire's run works in one folder (`runtime.workspace_for`: its
# project inside the person's projects folder, or the whole projects folder)
# and its file tools read a relative path from there — but every runbook's
# `cd "$PANTHEON_PROJECTS"/'<folder>'` and every `os.environ["PANTHEON_PROJECTS"]`
# started from the whole projects folder. With a project, `write_file
# site/index.html` wrote `<projects>/Shop/site/index.html` and the `cd` went
# to `<projects>/site`, on either machine. So in a hire's run the variable
# names the folder the run works in (`run_projects_folder`), and every runner
# that sets it asks here: one binding, for the reason the workspace has one.
_hired_call: contextvars.ContextVar = contextvars.ContextVar(
    "agent_hired_call", default=False
)


def run_projects_folder(workspace: Optional[str], hired: Optional[bool] = None) -> Optional[str]:
    """`B1646`. What `$PANTHEON_PROJECTS` names in this call in place of the
    person's whole projects folder: a hire's run's own folder — `workspace`,
    as the machine the call runs on names it. None for every other call (a
    chat keeps the whole folder, where the skills say a new project goes) and
    for a run with no folder. `hired` (`B1681`): whether the run is a hire's,
    for the gate, which reads a call before this call's binding is made;
    unset, the binding."""
    hired = _hired_call.get() if hired is None else hired
    return (workspace or None) if hired else None


#: `B1417`. Where a project the agent is asked to build belongs.
#:
#: **The picker opened on `/app`** — this application's own source tree, with
#: `core`, `routes`, `src`, `services`, `static` and `data` listed as folders
#: to pick — because the host branch of `/api/workspace/browse` starts at
#: `path or "~"` and `HOME` is the install directory. The owner's screenshot is
#: that list, under a caption admitting the shell *"is not sandboxed and can
#: reach outside it"*. So the one control offered for scoping the agent opened,
#: by default, on the running product.
#:
#: This is the *default*, not a boundary, and the distinction is the whole of
#: the honest answer: a real boundary for the file and shell tools is the
#: workstation, where they run inside a machine instead of beside the server
#: (`workstation_tools.WORKSTATION_TOOLS`) — and the same browse route already
#: sends anyone with it on to their workstation home. What this fixes is the
#: fallback for everyone who does not: the picker opens where projects go
#: rather than where the program lives, and the agent makes its directories
#: there.
PROJECTS_DIRNAME = "projects"


def projects_base(create: bool = True) -> str:
    """The folder every person's projects folder is in, under the data
    directory — admins browse it whole (`B1424`).

    Beside `memory.json` and `app.db` rather than among them: those are the
    install's own records and a project tree scribbling into that directory is
    the same mistake one level down.
    """
    from src.constants import DATA_DIR
    root = os.path.join(DATA_DIR, PROJECTS_DIRNAME)
    if create:
        try:
            os.makedirs(root, exist_ok=True)
        except OSError:
            logger.warning("Could not create the projects root at %s", root,
                           exc_info=True)
    return root


def projects_root(owner: Optional[str] = None, create: bool = True) -> str:
    """`B1424`. **This person's** projects folder: one per person, never one
    for everyone — `<data>/projects/<protocol.project_folder(owner)>`, the same
    name the workstation gives the same person's folder under `/projects`, read
    from the one place both sides read it. The owner, 2026-10-22: *"per-user
    scoped and instanced. No overlaps."*"""
    from src.workstation_access import machine_owner
    from workstation import protocol as _wp
    root = os.path.join(projects_base(create=create),
                        _wp.project_folder(machine_owner(owner)))
    if create:
        try:
            os.makedirs(root, exist_ok=True)
        except OSError:
            logger.warning("Could not create the projects folder at %s", root,
                           exc_info=True)
    return root


def projects_env(owner: Optional[str] = None) -> Dict[str, str]:
    """`B1640`. `$PANTHEON_PROJECTS` for a shell Pantheon starts on this
    machine: this person's projects folder (`projects_root`).

    The workstation daemon sets it for every command it runs
    (`agentd._exec_prepare`), to the same person's folder under `/projects`,
    and every runbook's `cd` is written against it — `cd "$PANTHEON_PROJECTS"/
    '<folder>'` (`B1634`). Here nothing set it: `_direct_fallback`'s shell had
    Pantheon's own environment, so on an install with no workstation a hire's
    first command ran `cd /'<folder>'` — a folder at the root of the machine,
    or none, and the rest of the command never ran. So the one rule: wherever
    a hire's shell runs, the variable is the person's own projects folder,
    named by `protocol.PROJECTS_ENV` (the one spelling) and found the way
    every reader on this side finds it. Named, not made: a shell started here
    does not create the folder (`projects_root` callers that work in it do),
    so a tool call never scribbles into the data directory.

    `B1646`: in a hire's run, the folder the run works in — its project, or
    the whole projects folder with none (`run_projects_folder`) — so its
    runbook's `cd` and its file tools' relative paths meet in one folder."""
    from workstation import protocol as _wp
    return {_wp.PROJECTS_ENV: projects_folder_for(owner, get_active_workspace())}


def projects_folder_for(owner: Optional[str], workspace: Optional[str],
                        hired: Optional[bool] = None) -> str:
    """`B1681`. The folder `$PANTHEON_PROJECTS` names for a shell on this
    machine: the run's own folder in a hire's run (`run_projects_folder`),
    else the person's projects folder — the one rule `projects_env` sets the
    variable by and the gate reads a command's path by
    (`run_files.RunFiles.shell_values`), so the two cannot disagree."""
    return run_projects_folder(workspace, hired) or projects_root(owner, create=False)


def save_into_projects(owner: Optional[str], destination: str, name: str,
                       payload: bytes) -> str:
    """`B1600`. Save `payload` as `name` in `destination`, a folder inside
    this person's projects folder, and answer the path. Raises `ValueError`
    with a sentence when the folder is not inside it — `..`, an absolute path
    elsewhere, a symlink out, a sensitive or install path, all refused by the
    one confinement the file tools use (`_resolve_tool_path_in_workspace`) —
    and `FileExistsError` when a file of that name is already there: a save
    never overwrites. The name is made storable (`file_names.stored_name`), so
    a sender's `../../x` is a file called `x`, never a path.

    **The adversary (`Law 17`)** is whoever wrote the mail: the attachment's
    name is theirs, and so may be the folder a model was steered to name."""
    from src.file_names import stored_name
    root = projects_root(owner, create=True)
    try:
        folder = _resolve_tool_path_in_workspace(root, destination or ".")
    except ValueError as exc:
        raise ValueError(f"“{destination}” is not a folder inside your projects folder "
                         f"({exc}).") from None
    if os.path.exists(folder) and not os.path.isdir(folder):
        raise ValueError(f"“{destination}” is a file in your projects folder, not a folder.")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, stored_name(name, "attachment"))
    # Asked again of the final path: the name is a file inside the folder, and
    # a folder that is a symlink out was refused above.
    _resolve_tool_path_in_workspace(root, path)
    try:
        with open(path, "xb") as fh:
            fh.write(payload)
    except FileExistsError:
        rel = os.path.relpath(path, root)
        raise FileExistsError(f"{rel} is already in your projects folder; nothing was saved. "
                              f"Save it under another name.") from None
    return path


def vet_workspace(raw: str) -> Optional[str]:
    """Validate a requested workspace path at bind time.

    Returns the canonical path, or None when it is unusable: not a real
    directory, or itself a sensitive path (.ssh, .gnupg, ...). The in-workspace
    resolver deny-lists sensitive paths *inside* the workspace, but the
    empty-path search root is the workspace itself, so the root has to be
    vetted before it is ever bound.
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    resolved = os.path.realpath(os.path.expanduser(raw))
    if not os.path.isdir(resolved) or _is_sensitive_path(resolved):
        return None
    # Reject filesystem roots: binding / (or a Windows drive/UNC root) as the
    # workspace would make every absolute path "inside" it, collapsing the
    # confinement into host-wide file access. A root is its own dirname, which
    # also covers C:\ and \\server\share without platform-specific lists.
    if os.path.dirname(resolved) == resolved:
        return None
    # `code-ide` P19 (`B2433`): Pantheon's own folders, a folder holding its
    # install, and the data directory outside the projects folder are never
    # a workspace, so neither a person nor an agent works in them as a project.
    from src.system_paths import project_refusal
    if project_refusal(resolved):
        return None
    return resolved


def agent_cwd() -> str:
    """Working directory for agent subprocesses (bash/python/background jobs):
    the active workspace when set, else the persistent data dir."""
    return get_active_workspace() or _AGENT_WORKDIR


def get_mcp_manager():
    from src import agent_tools
    return agent_tools.get_mcp_manager()




def _resolve_search_root(raw_path: str) -> str:
    """Resolve + confine a code-nav path (grep/glob/ls).

    With a workspace active, the workspace folder is the root and a supplied
    path is confined inside it. Otherwise an empty path defaults to the agent's
    primary root (project data dir) and a supplied path is confined by the
    global allowlist + sensitive-file policy.
    """
    raw = (raw_path or "").strip()
    ws = get_active_workspace()
    if ws:
        return os.path.realpath(ws) if not raw else _resolve_tool_path_in_workspace(ws, raw)
    if not raw:
        roots = _tool_path_roots()
        return roots[0] if roots else os.path.realpath(".")
    return _resolve_tool_path(raw)

logger = logging.getLogger(__name__)


# Tools a non-admin owner may not EXECUTE. This is a gate: membership takes
# something away. Checked at `_execute_tool_block_impl` before
# `is_public_blocked_tool`, and deliberately kept separate from it — the two
# return different error strings, and `P2-25` found that pruning a name from
# `NON_ADMIN_BLOCKED_TOOLS` changes only what is *advertised* while this set
# still refuses the call, so a wrong prune can pass a manual test.
#
# Named `_ADMIN_ONLY_TOOLS`, not `_ADMIN_TOOLS`, because
# `agent_loop._ADMIN_PROMPT_FORCE_INCLUDE` held the same old name with the
# opposite meaning — there it force-*includes* tools. Five names are in both
# sets (`manage_endpoints`, `manage_mcp`, `manage_settings`, `manage_tokens`,
# `manage_webhooks`), so a grep during an RBAC refactor landed on a set that
# grants where it looked like it denies. `P11-02c`; `AGENTS.md` Law 14 cites
# the collision by name.
_ADMIN_ONLY_TOOLS = {
    "app_api",
    "manage_endpoints",
    "manage_mcp",
    "manage_webhooks",
    "manage_tokens",
    "manage_settings",
    "download_model",
    "serve_model",
    "serve_preset",
    "stop_served_model",
    "cancel_download",
}


#: `B2745`. What an admin tool may be asked that changes nothing.
_ADMIN_TOOL_READS = frozenset({"list", "get", "list_tools"})


def _admin_tool_row(tool: Any, content: Any, outcome: str) -> Optional[Dict[str, Any]]:
    """`B2745`. The admin audit's row for an admin tool the assistant ran, or
    None: for a tool that is not one, for a read, and for `app_api`, whose
    request is recorded where it is answered (`src/audit_middleware.py`).
    What it acted on is given by id or name; its other arguments may hold a
    key, so they are not."""
    if tool not in _ADMIN_ONLY_TOOLS or tool == "app_api":
        return None
    try:
        args = json.loads(content) if isinstance(content, str) else (content or {})
    except (TypeError, ValueError):
        args = {}
    args = args if isinstance(args, dict) else {}
    asked = str(args.get("action") or "")[:40]
    if asked in _ADMIN_TOOL_READS:
        return None
    detail: Dict[str, Any] = {"tool": tool}
    if asked:
        detail["asked"] = asked
    ids = [f"{k}={str(args[k])[:80]}" for k in ("id", "endpoint_id", "server_id", "webhook_id", "token_id",
                                                "session_id", "repo_id", "model", "preset", "name")
           if isinstance(args.get(k), (str, int)) and str(args[k]).strip()]
    if ids:
        detail["ids"] = ids
    return {"action": f"{tool} {asked}".strip(), "detail": detail,
            "outcome": {"ok": "ok", "blocked": "refused"}.get(outcome, "error")}


def _owner_is_admin(owner: Optional[str]) -> bool:
    """Mirror route-level admin behavior for agent tool execution."""
    return owner_is_admin(owner)


def _runs_in_workstation(tool: Any, owner: Optional[str]) -> bool:
    """`P20-03`: `workstation_tools.routes`, imported when asked — that module
    imports the tool classes, which import this one."""
    from src.agent_tools.workstation_tools import routes
    return routes(tool, owner)


#: `B1725` / `D-2026-11-01-02`. A step Computer Use let run without a card
#: is bound to the workstation: when it would now run anywhere else — the
#: workstation stopped answering between the gate and the run, and the browser
#: fell back to Pantheon's own — it is not run, in these words, rather than
#: run on this machine with nobody asked.
WORKSTATION_ONLY_SENTENCE = (
    "This step was cleared to run inside your workstation, and the workstation stopped "
    "answering before it ran, so it was not run anywhere else. Try again once the "
    "workstation is back."
)


def _inside_workstation_now(tool: Any, owner: Optional[str], routed: bool, content: Any = None) -> bool:
    """`B1725`. Does this call still run inside the workstation? `computer`
    only ever does; `agent_browser` when the workstation's browser answers
    it, not Pantheon's own; the nine shell and file tools when routed.
    Unanswerable is a no."""
    if tool == "computer":
        from src.phone_runtime import computer_in_workstation
        return computer_in_workstation(content)
    if tool == "agent_browser":
        try:
            from src.local_browser import LocalBrowserClient, browser_for

            client, _account = browser_for(owner)
            return not isinstance(client, LocalBrowserClient)
        except Exception:  # noqa: BLE001 — unanswerable is "not inside"
            return False
    return bool(routed)


def _lifted_for(tool: Any, owner: Optional[str]) -> bool:
    """`B985`: is this blocked tool lifted for this person because their tools
    run in the workstation? `workstation_tools.lifted_tools`, the set the agent
    loop advertises from, so offered and allowed cannot disagree."""
    from src.agent_tools.workstation_tools import LIFTED_TOOLS, lifted_tools
    return isinstance(tool, str) and tool in LIFTED_TOOLS and tool in lifted_tools(owner)


def _works_in_workstation(owner: Optional[str]) -> bool:
    """`B968`: does this person's shell and file work happen in their
    workstation? Then the workspace they picked is a folder there
    (`D-2026-10-01-01`), and is never bound as a folder on this machine."""
    from src.workstation_access import routes_tools
    return routes_tools(owner)


async def _sealed_workspace_holds(sealed: str, owner: Optional[str]) -> bool:
    """Is an approved action's workspace still the safe folder it was sealed
    with? On this machine `vet_workspace` answers; with the workstation on, the
    workstation does (`B968`) — and a workstation that cannot answer is not a
    "no": the tool will say it is down, and nothing runs anywhere else."""
    if _works_in_workstation(owner):
        # `B1642`: the workstation compares it as it names it — a hire's
        # projects folder is sealed as this machine names it.
        from src.agent_tools.workstation_tools import sealed_workspace_holds
        from src.workstation_client import WorkstationError
        try:
            return await sealed_workspace_holds(owner, sealed)
        except WorkstationError:
            return True
    return vet_workspace(sealed) == sealed

# ---------------------------------------------------------------------------
# MCP-backed tool helpers
# ---------------------------------------------------------------------------

# Map legacy tool names -> (MCP server_id, MCP tool_name)
_MCP_TOOL_MAP = {
    "bash":           ("bash",       "bash"),
    "python":         ("python",     "python"),
    "read_file":      ("filesystem", "read_file"),
    "write_file":     ("filesystem", "write_file"),
    "web_search":     ("web_search", "web_search"),
    "web_fetch":      ("web_fetch",  "web_fetch"),
    "generate_image": ("image_gen",  "generate_image"),
    # `B66`. The `rag` server is registered and connected at startup by
    # `builtin_mcp.py` and its `manage_rag` schema already carries the exact
    # actions the system prompt promises (`add_text`, `search`). It was simply
    # never routed to. (A third, line-based form with only list/add_directory/
    # remove_directory lived in `src/ai_interaction.py` with no caller; deleted
    # 2026-10-25, `B1449`, so nothing can be pointed back at it.)
    "manage_rag":     ("rag",        "manage_rag"),
}
#: The person a built-in server acts for, set by this dispatcher: the email
#: server's since `P0-11`, the image server's since `B1922` and the RAG
#: server's since `B1923`.
_EMAIL_MCP_OWNER_ARG = "_pantheon_owner"

#: `B1922`. Every argument a built-in MCP server reads as this dispatcher's
#: own starts with this, `_pantheon_owner` above among them. Such a key in
#: what the model sent is never believed: it is dropped before the dispatcher
#: adds its own, so a model cannot name somebody else as the person it runs
#: for. It was believed: the image server read it, unchecked, as the owner of
#: the gallery row it made.
_RESERVED_ARG_PREFIX = "_pantheon_"


def _without_reserved_args(args: Any) -> Any:
    """`B1922`. *args* without any key this dispatcher keeps for itself."""
    if not isinstance(args, dict):
        return args
    return {key: value for key, value in args.items()
            if not (isinstance(key, str) and key.startswith(_RESERVED_ARG_PREFIX))}


#: `B1922`. The built-in servers this dispatcher tells whom a call is for, by
#: `_EMAIL_MCP_OWNER_ARG`, under either name a call can use: the bare one
#: `_MCP_TOOL_MAP` routes, or the qualified `mcp__<server>__<tool>`. `B1923`:
#: `rag`, whose own comment said the dispatcher sent it the person while
#: nothing did, so every search the agent made read every account's documents.
_OWNER_ARG_SERVERS = frozenset({"email", "image_gen", "rag"})


def _server_takes_the_owner(tool: str) -> bool:
    """`B1922`. Is *tool*'s server one of `_OWNER_ARG_SERVERS`?"""
    routed = _MCP_TOOL_MAP.get(tool)
    if routed:
        return routed[0] in _OWNER_ARG_SERVERS
    return any(tool.startswith(f"mcp__{server}__") for server in _OWNER_ARG_SERVERS)


#: `B1923`. The RAG server's one tool, by both its names.
_RAG_TOOL_NAMES = frozenset({"manage_rag", "mcp__rag__manage_rag"})

#: `B1923`. What `manage_rag` does to the index's folders rather than to a
#: person's own documents: print every folder and file indexed, index a folder
#: of this machine, or drop a folder with every chunk under it, whoever's. The
#: Knowledge index's routes hold all three to the operator's gate and a folder
#: to `PERSONAL_DIR`; the agent's tool holds them to an admin, whose agent may
#: read any file here already. A member's agent could index `/app/data`, where
#: `auth.json` is, and search it, while `read_file` was refused to it.
_RAG_FOLDER_ACTIONS = frozenset({"list", "add_directory", "remove_directory"})

#: `B1923`. `B1601`'s rule, as `manage_research` words it.
RAG_NOBODY_SENTENCE = (
    "The document index is kept per person, and this call names no person to search or "
    "store it for, so nothing was searched, stored or changed."
)
RAG_FOLDERS_SENTENCE = (
    "Only an admin's agent lists, adds or removes the document index's folders; an admin "
    "or operator does it in Settings → System → Knowledge index. Nothing was listed, "
    "indexed or removed. add_text and search still work, on your own documents."
)


def _manage_rag_refusal(tool: str, args: Any, owner: Optional[str]) -> Optional[Dict]:
    """`B1923`. Why the RAG server is not called for *args*, or `None`."""
    if tool not in _RAG_TOOL_NAMES:
        return None
    if not normalize_owner(owner):
        return {"error": RAG_NOBODY_SENTENCE, "exit_code": 1}
    action = args.get("action") if isinstance(args, dict) else None
    if (isinstance(action, str) and action.strip().lower() in _RAG_FOLDER_ACTIONS
            and not _owner_is_admin(owner)):
        logger.warning("manage_rag %s refused to non-admin owner=%r", action, owner)
        return {"error": RAG_FOLDERS_SENTENCE, "exit_code": 1}
    return None


def _parse_qualified_mcp_args(tool: str, content: str) -> tuple[Dict, Optional[str]]:
    raw = (content or "").strip()
    if not raw:
        return {}, None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        if tool.startswith("mcp__email__"):
            return {}, "Email MCP tool arguments must be a JSON object."
        return {}, None
    if not isinstance(parsed, dict):
        if tool.startswith("mcp__email__"):
            return {}, "Email MCP tool arguments must be a JSON object."
        return {}, None
    return _without_reserved_args(parsed), None   # `B1922`


def _parse_generate_image(content: str) -> Dict:
    # `B2007`: split first. A native call with no prompt arrives with line 1
    # empty; stripping the whole content dropped it, and the size, quality or
    # model was drawn as the prompt. Each value is stripped where it is read.
    lines = content.split("\n")
    args = {"prompt": lines[0].strip() if lines else ""}
    for i, key in enumerate(["model", "size", "quality"], 1):
        if len(lines) > i and lines[i].strip():
            args[key] = lines[i].strip()
    return args


def _parse_manage_memory(content: str) -> Dict:
    lines = content.strip().split("\n")
    action = lines[0].strip().lower() if lines else ""
    args = {"action": action}
    if action == "add":
        args["text"] = lines[1].strip() if len(lines) > 1 else ""
        if len(lines) > 2 and lines[2].strip():
            args["category"] = lines[2].strip().lower()
    elif action == "edit":
        args["memory_id"] = lines[1].strip() if len(lines) > 1 else ""
        args["text"] = lines[2].strip() if len(lines) > 2 else ""
    elif action == "delete":
        args["memory_id"] = lines[1].strip() if len(lines) > 1 else ""
    elif action == "search":
        args["text"] = lines[1].strip() if len(lines) > 1 else ""
    elif action == "list":
        if len(lines) > 1 and lines[1].strip():
            args["category"] = lines[1].strip().lower()
    return args


def _parse_manage_rag(content: str) -> Dict:
    """Line-based fallback for `manage_rag`; JSON args take the path above.

    Mirrors `_parse_manage_memory`. `add_text` takes the whole remainder rather
    than one line, because the thing the prompt asks the agent to store there is
    a large tool result, and splitting it on the first newline would silently
    keep one line of it.
    """
    head, _, rest = content.strip().partition("\n")
    action = head.strip().lower()
    args: Dict = {"action": action}
    if action == "add_text":
        args["text"] = rest.strip()
    elif action == "search":
        args["query"] = rest.strip().split("\n")[0].strip()
    elif action in ("add_directory", "remove_directory"):
        args["directory"] = rest.strip().split("\n")[0].strip()
    return args


def _parse_write_file(content: str) -> Dict:
    lines = content.split("\n", 1)
    return {"path": lines[0].strip(), "content": lines[1] if len(lines) > 1 else ""}


_MCP_ARG_PARSERS: Dict[str, Callable[[str], Dict[str, str]]] = {
    "bash":           lambda c: {"command": c},
    "python":         lambda c: {"code": c},
    "web_search":     lambda c: {"query": c.split("\n")[0].strip()},
    "web_fetch":      lambda c: {"url": c.split("\n")[0].strip()},
    "read_file":      lambda c: {"path": c.split("\n")[0].strip()},
    "write_file":     _parse_write_file,
    "generate_image": _parse_generate_image,
    "manage_memory":  _parse_manage_memory,
    "manage_rag":     _parse_manage_rag,
}


# Primary argument key(s) for the legacy line-parsed tools. When a fenced
# block's content is a JSON object carrying one of these keys, it's structured
# inline args (the relaxed parser's ```web_search {"query": "..."}``` shape) —
# use the object directly instead of letting the line-based parsers wrap the
# whole JSON string as the query/url/path/prompt. Keyed off membership only
# (the primary key never changes), so this can't drift; an unrecognized object
# safely falls through to the line-based parser, i.e. the previous behavior.
#
# IMPORTANT — this only covers the MCP path. _build_mcp_args is reached via
# _call_mcp_tool only for _MCP_TOOL_MAP tools (so an entry outside that map is
# dead, as manage_memory was). And of these, only generate_image has a live MCP
# server today; web_search/web_fetch/read_file/write_file have none, so they run
# via _direct_fallback -> TOOL_HANDLERS, whose handlers decode JSON themselves
# (see ReadFileTool/WriteFileTool/WebSearchTool/WebFetchTool). The entries here
# are kept as defense-in-depth for if/when those servers are added. The live
# fix for each server-less tool lives in its handler. test_write_file_inline_
# json_args and test_mcp_json_primary_keys_are_all_live pin both halves.
_MCP_JSON_PRIMARY_KEYS: Dict[str, tuple] = {
    "web_search":     ("query", "queries"),
    "web_fetch":      ("url",),
    "read_file":      ("path",),
    "write_file":     ("path",),
    "generate_image": ("prompt",),
    # `B66`. `manage_rag`'s only required key is `action`, and every fenced call
    # the prompt teaches is a JSON object carrying it.
    "manage_rag":     ("action",),
}


def _build_mcp_args(tool: str, content: str) -> Dict:
    """Convert fenced-block text content to structured MCP arguments.

    `B1922`: never with a key the dispatcher reserves (`_RESERVED_ARG_PREFIX`)."""
    primaries = _MCP_JSON_PRIMARY_KEYS.get(tool)
    if primaries and content.strip().startswith("{"):
        try:
            decoded = json.loads(content.strip())
        except (json.JSONDecodeError, TypeError):
            decoded = None
        if isinstance(decoded, dict) and any(k in decoded for k in primaries):
            return _without_reserved_args(decoded)
    parser = _MCP_ARG_PARSERS.get(tool)
    return _without_reserved_args(parser(content)) if parser else {}


async def _call_mcp_tool(
    tool: str,
    content: str,
    progress_cb: Optional[Callable[[Dict], Awaitable[None]]] = None,
    session_id: Optional[str] = None,
    owner: Optional[str] = None,
) -> Dict:
    """Route a legacy tool call through the MCP manager, with direct fallbacks.

    `B962`: the fallback is told the chat (`session_id`) and the person
    (`owner`), so `bash` and `python` can keep that chat's shell folder. It was
    called with neither, which is why the tmux shell this replaced was never
    reached; none of the other tools here reads either."""
    mcp = get_mcp_manager()
    if not mcp:
        return await _direct_fallback(tool, content, progress_cb=progress_cb,
                                      session_id=session_id, owner=owner) \
            or {"error": f"MCP manager not available for tool '{tool}'", "exit_code": 1}

    server_id, tool_name = _MCP_TOOL_MAP[tool]
    qualified = f"mcp__{server_id}__{tool_name}"
    args = _build_mcp_args(tool, content)
    if tool == "generate_image" and nobody_mode.keeps_nothing():   # `B2097`
        return await _image_keeping_nothing(args, session_id, owner)
    refused = _manage_rag_refusal(tool, args, owner)   # `B1923`
    if refused:
        return refused
    # `B1922`. The person was handed to this function and never sent on, so
    # every image the agent made had a gallery row with no owner: its maker
    # never saw it in the Gallery, and the hourly owner sweep gave it, prompt
    # and all, to the first admin.
    if owner and _server_takes_the_owner(tool):
        args[_EMAIL_MCP_OWNER_ARG] = owner
    result = await mcp.call_tool(qualified, args)

    # If MCP server not connected, try direct fallback
    if isinstance(result, dict) and result.get("exit_code") == 1 and "not connected" in result.get("error", ""):
        fallback = await _direct_fallback(tool, content, progress_cb=progress_cb,
                                          session_id=session_id, owner=owner)
        if fallback:
            return fallback

    # generate_image runs as a text-only MCP tool, so the saved image URL never
    # reaches the agent loop's structured forwarding (which renders the image via
    # buildImageBubble on result["image_url"]). Lift it out of the tool's stdout so
    # the image renders deterministically — no dependence on the model echoing the
    # URL into its prose (which it mangles/hallucinates).
    if tool == "generate_image":
        _promote_image_fields(result)

    return result


async def _image_keeping_nothing(args: Dict, session_id: Optional[str],
                                 owner: Optional[str]) -> Dict:
    """`B2097`. A Nobody turn's `generate_image`, made in this process.

    The `image_gen` server is its own process and writes a file and a Gallery
    row for every picture; nothing in it can know which turn asked. So in
    Nobody the call is answered here, by `do_generate_image`, which reads the
    turn's mark (`src/nobody_mode.keeps_nothing`) and hands the picture back as
    data. The administrator's switch is asked as the server asks it."""
    from src.settings import get_setting
    from src.ai_interaction import do_generate_image

    if not get_setting("image_gen_enabled", True):
        return {"error": "Image generation is disabled by the administrator.", "exit_code": 1}
    args = args if isinstance(args, dict) else {}
    lines = [" ".join(str(args.get("prompt") or "").split())]
    for key in ("model", "size", "quality"):
        lines.append(" ".join(str(args.get(key) or "").split()))
    result = await do_generate_image("\n".join(lines), session_id, owner=owner)
    result.setdefault("exit_code", 1 if result.get("error") else 0)
    return result


def _promote_image_fields(result: Dict) -> None:
    """Lift the image URL (+ prompt/model/size) from a successful generate_image MCP
    text result into structured fields the agent loop already forwards to
    buildImageBubble. Only acts on a dict result with exit_code 0; matches the
    generated-image URL by pattern (absolute or relative) so it's robust to the
    result's wording."""
    if not isinstance(result, dict) or result.get("exit_code") != 0:
        return
    out = result.get("stdout") or ""
    m = re.search(r'(?:https?://[^\s)\]]+)?/api/generated-image/[A-Za-z0-9._-]+', out)
    if not m:
        return
    result["image_url"] = m.group(0).strip()
    for field, pat in (
        ("image_prompt", r'^Generated image for:\s*(.+)$'),
        ("image_model", r'^model:\s*(.+)$'),
        ("image_size", r'^size:\s*(.+)$'),
    ):
        fm = re.search(pat, out, re.M)
        if fm:
            result[field] = fm.group(1).strip()


_BG_MARKERS = {"#!bg", "#bg", "# bg", "#background", "# background", "@background", "# @background"}


def _split_bg_marker(content: str):
    """If the bash content's first non-empty line is a background marker
    (e.g. `#!bg`), return (True, command_without_marker); else (False, content)."""
    lines = content.split("\n")
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines) and lines[i].strip().lower() in _BG_MARKERS:
        del lines[i]
        return True, "\n".join(lines).strip()
    return False, content


async def _direct_fallback(
    tool: str,
    content: str,
    progress_cb: Optional[Callable[[Dict], Awaitable[None]]] = None,
    session_id: Optional[str] = None,
    owner: Optional[str] = None,
    agent_id: Optional[str] = None,
) -> Optional[Dict]:
    # `B2470`: what a shell needs from this machine, never the server's secrets.
    from src.agent_env import agent_subprocess_env
    _subproc_env = {
        **agent_subprocess_env(),
        "TERM": "xterm-256color",
        "COLUMNS": "120",
        "LINES": "40",
        "HOME": _AGENT_WORKDIR,
        # `B1640`: the person's projects folder, as the workstation names it.
        **projects_env(owner),
    }

    try:
        ctx = {
            "progress_cb": progress_cb,
            "subproc_env": _subproc_env,
            "session_id": session_id,
            "owner": owner,
            # `P27-09`: which agent this is, for a vault login granted to some.
            "agent_id": agent_id,
        }

        from src.agent_tools import TOOL_HANDLERS
        if tool in TOOL_HANDLERS:
            return await TOOL_HANDLERS[tool](content, ctx)

    except Exception as e:
        return {"error": f"{tool}: {e}", "exit_code": 1}

    return None


async def _document_tool_dispatch(
    tool: str,
    content: str,
    session_id: Optional[str] = None,
    owner: Optional[str] = None,
    document_id: Optional[str] = None,
    document_version: Optional[int] = None,
    document_digest: Optional[str] = None,
) -> Optional[Dict]:
    """Route a document tool through TOOL_HANDLERS with the right ctx shape."""
    from src.agent_tools import TOOL_HANDLERS
    ctx = {
        "session_id": session_id,
        "owner": owner,
        "doc_id": document_id,
        "expected_document_version": document_version,
        "expected_document_digest": document_digest,
    }
    if tool in TOOL_HANDLERS:
        return await TOOL_HANDLERS[tool](content, ctx)
    return None


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

# `P17-13`. Failure classes, in the vocabulary a person debugging asks in.
#
# **The row this fixes was measured, not imagined**: on the owner's deployment
# seven of eight failed `tool_call` rows carried an empty `detail`, and the
# eighth said `{"policy": "p"}`. `web_fetch` showed 37 offers, 3 calls and 3
# failures — a 100% failure rate on the tool the selector reaches for most —
# and the rows could not distinguish a blocked host from a timeout from a parse
# failure from a dead URL. Those are four different fixes, and `P14-02` wrote
# the outcome column and stopped one field short of saying which.
#
# A **class plus a redacted first line**, rather than the raw error. The class
# is what a count can be taken over; the line is what a person reads when the
# class is `unknown`. Order matters — `blocked` before `permission` because an
# SSRF refusal says *not allowed*, and `timeout` before `network` because a
# timeout is a network error that has its own fix.
_FAILURE_CLASSES = (
    ("timeout", ("timed out", "timeout", "deadline exceeded", "read timeout")),
    ("blocked", ("blocked", "not allowed", "refused by policy", "denylist",
                 "outbound", "ssrf", "private address", "loopback")),
    ("rate_limit", ("rate limit", "too many requests", "429")),
    ("permission", ("permission denied", "forbidden", "403", "unauthorized",
                    "401", "access denied", "read-only")),
    ("not_found", ("not found", "no such file", "404", "does not exist",
                   "enoent", "unknown action", "unknown tool")),
    ("too_large", ("too large", "exceeds", "payload too", "413")),
    # "Expecting value: line 1 column 1" is `json.JSONDecodeError`'s own text
    # and contains none of the obvious words. Found by running the classifier
    # over the messages this codebase actually produces rather than over the
    # ones it seemed like it would.
    ("parse", ("json", "parse", "decode", "invalid syntax", "malformed",
               "expecting value")),
    ("network", ("connection", "dns", "resolve", "unreachable", "ssl",
                 "certificate", "econnrefused")),
)


def _classify_failure(text: str) -> str:
    """One of `_FAILURE_CLASSES`, or `unknown`. Never raises, never guesses hard."""
    low = str(text or "").lower()
    if not low:
        return "unknown"
    for name, needles in _FAILURE_CLASSES:
        if any(needle in low for needle in needles):
            return name
    return "unknown"


def _failure_detail(result: Any, policy: Any = None) -> Optional[Dict[str, Any]]:
    """What went wrong, in a form that can be read back without the conversation.

    **The error text is redacted before it is stored**, through the same
    `diagnostic_bundle.redact` the support bundle uses (`Law 14` — one redactor,
    not two that drift). It matters here specifically: a `web_fetch` failure can
    echo the request it made, and a request can carry an `Authorization` header
    or an API key in a query string. One line, 200 characters, credentials and
    home paths and addresses removed.

    Returns `None` when there is nothing to say, so a successful call still
    writes no detail at all.
    """
    detail: Dict[str, Any] = {}
    if policy:
        detail["policy"] = policy
    if isinstance(result, dict):
        error = result.get("error")
        exit_code = result.get("exit_code")
        if exit_code not in (None, 0):
            detail["exit_code"] = exit_code
        text = error if isinstance(error, str) else ("" if error is None else str(error))
        if text:
            detail["class"] = _classify_failure(text)
            try:
                from src.diagnostic_bundle import redact
                line = redact(text.strip().splitlines()[0])
            except Exception:
                # Redaction failing must not put an unredacted string in its
                # place. The class survives; the line does not.
                line = ""
            if line:
                detail["error"] = line[:200]
        elif exit_code not in (None, 0):
            detail["class"] = "exit_code"
    return detail or None


def _refused(block: Any, result: Dict, *, session_id, owner) -> Tuple[str, Dict]:
    """Record a refusal that happens before the instrumented section, then return it.

    `P17-07`. Six refusals in `execute_tool_block` return *above* `_t0`, so the
    `finally` that writes the `tool_call` row never runs for them and they leave
    no durable trace at all — while every refusal a few lines further down leaves
    one. A gap analysis reading the events table would therefore see the agent
    stopped by a disabled-tools list and never by the approval gate, which is not
    a smaller number, it is a wrong one.

    One helper rather than a `record_event` call at each of six sites, for the
    reason `Law 13` gives: six copies is how the seventh gets forgotten.

    Guarded and last, like the `finally` it stands in for — instrumentation never
    changes whether a call was refused.
    """
    try:
        from src.events import record_event
        record_event(
            "tool_call",
            name=getattr(block, "tool_type", None),
            session_id=session_id,
            owner=owner,
            outcome="blocked",
            detail=_failure_detail(result, result.get("policy")),
        )
    except Exception:
        # `events.py`'s first rule, applied to the refusal path: a missing table
        # on an old database costs a row of history, never the refusal itself.
        # The caller is a security gate and its answer must not depend on
        # whether instrumentation is working.
        pass
    return (f"{getattr(block, 'tool_type', None)}: BLOCKED", result)


def _failure_command(block: Any) -> Optional[str]:
    """The command line a block ran, for `B2340`'s explainer: the block's text,
    or the `command` argument when a native tool call sent its arguments as a
    JSON object. Used only to tell `grep` finding nothing from a failure."""
    content = getattr(block, "content", None)
    if not isinstance(content, str):
        return None
    stripped = content.strip()
    if stripped.startswith("{"):
        try:
            args = json.loads(stripped)
        except ValueError:
            return content
        if isinstance(args, dict):
            for key in ("command", "cmd"):
                if isinstance(args.get(key), str):
                    return args[key]
            return None
    return content


#: `B2429`. Said when a tool is refused because the work has read labeled
#: content since the turn's tools were chosen.
HELD_BY_LABELS_OUTSIDE = ("This work has read labeled content that stays inside Pantheon, "
                          "so tools that reach outside it are off for the rest of it.")
HELD_BY_LABELS_ELSEWHERE = ("This work has read labeled content, so it does not write into "
                            "another chat, which does not hold those labels.")


def _held_by_labels(name: Optional[str]) -> Optional[str]:
    """`B2429`. The sentence refusing *name* under the labels the work holds
    now, or None. The turn's tool list was chosen when it started; an Apollo
    read later in the turn can add labels (`src/apollo/label_scope.py`), so
    this is asked again of every call."""
    if not name:
        return None
    from src.apollo import label_scope
    from src.route_locality import current_guard
    if label_scope.labeled() and name in label_scope.WRITES_ELSEWHERE:
        return HELD_BY_LABELS_ELSEWHERE
    guard = current_guard()
    if guard is None or guard.external_tools:
        return None
    from src import nobody_mode
    if name in nobody_mode.withheld_external():
        return HELD_BY_LABELS_OUTSIDE
    if name.startswith("mcp__") and name not in nobody_mode.internal_mcp_tools():
        return HELD_BY_LABELS_OUTSIDE
    return None



def _plan_mode_turn(disabled_tools) -> bool:
    """Whether this turn runs in plan mode, read from the reason the loop
    recorded when it withheld plan mode's tools (`B2673`)."""
    from src.tool_policy import WITHHELD_BY_PLAN_MODE
    ask = getattr(disabled_tools, "withholds_for", None)
    return bool(ask and ask(WITHHELD_BY_PLAN_MODE))


def cannot_run(block: Any, owner: Optional[str]) -> Optional[str]:
    """`B2907`. Why a change to the person's machines could not run even with their yes,
    or None. Anything that breaks here is left to the tool to say."""
    try:
        if block.tool_type == "infra":
            from src.infra_plan import early
        else:
            from src.agent_tools.hosts_tools import early
        return early(block.content, owner)
    except Exception:  # noqa: BLE001
        logger.debug("whether a change can run was not asked", exc_info=True)
        return None


def _host_play_call(content) -> bool:
    from src.agent_tools.hosts_tools import parse_args as _host_args
    args, _err = _host_args(content)
    return (args or {}).get("action") == "play"


def _host_fix_call(content) -> bool:
    from src.agent_tools.hosts_tools import parse_args as _host_args
    args, _err = _host_args(content)
    return (args or {}).get("action") in ("fix", "play")

async def execute_tool_block(
    block: Any,
    session_id: Optional[str] = None,
    disabled_tools: Optional[set] = None,
    owner: Optional[str] = None,
    progress_cb: Optional[Callable[[Dict], Awaitable[None]]] = None,
    workspace: Optional[str] = None,
    tool_policy: Optional[Any] = None,
    security_context: (
        ToolRunSecurityContext
        | _NoToolSecurityContext
        | _MissingToolSecurityContext
    ) = _MISSING_TOOL_SECURITY_CONTEXT,
    exact_approval: Optional[ExactToolApproval] = None,
) -> Tuple[str, Dict]:
    """Execute a single tool block. Returns (description, result_dict).

    Thin wrapper: bind the per-turn workspace (so the path resolvers + subprocess
    cwd confine to it) for the duration of this call, then delegate. Reset on the
    way out so the binding never leaks to the next tool call.
    """
    if security_context is _MISSING_TOOL_SECURITY_CONTEXT:
        raise TypeError(
            "execute_tool_block requires security_context; pass a "
            "ToolRunSecurityContext or NO_TOOL_SECURITY_CONTEXT explicitly"
        )
    if (
        not isinstance(security_context, ToolRunSecurityContext)
        and security_context is not NO_TOOL_SECURITY_CONTEXT
    ):
        raise TypeError(
            "security_context must be a ToolRunSecurityContext or "
            "NO_TOOL_SECURITY_CONTEXT"
        )

    approval_claimed = False
    if isinstance(security_context, ToolRunSecurityContext):
        # The name this run carries may be another person's by now.
        ended = security_context.runs_for.ended() if security_context.runs_for else None
        if ended:
            return _refused(
                block,
                {"error": ended, "exit_code": 1, "blocked": True, "policy": "not_available"},
                session_id=session_id,
                owner=None,
            )
        # `B2328`. A deny rule the person wrote is not a question, so no
        # approval — however it was minted — runs what it refuses.
        denied = security_context.denied_by_rule(
            getattr(block, "tool_type", None), getattr(block, "content", None))
        if denied:
            return _refused(
                block,
                {"error": denied, "exit_code": 1, "blocked": True, "policy": "not_available"},
                session_id=session_id,
                owner=owner,
            )
    if exact_approval is not None:
        # Split in two on 2026-08-29, and the split is the point. This used to
        # be one condition requiring untrusted content on *both* the run and the
        # sealed pending, because until `P7-03` a card could only exist if taint
        # had arrived — so "taint seen" was standing in for "the gate asked".
        # A rung refusal mints a card in a clean run, and under the old reading
        # approving it answered "requires an armed run security context" and the
        # tool never ran: the ladder could ask a question nobody could answer.
        #
        # First half: the run's gate must actually ask. `gate_is_armed` is that
        # question, and it lives in `tool_capabilities.py` beside the gate so
        # there is one answer rather than a copy here that goes stale the next
        # time a rung is added.
        #
        # `P7-02` asked it about *this action*, and it had to. A request by the
        # assistant to widen its own reach — `ui_control toggle bash on` — asks
        # in every run, including a clean one at the default rung where
        # `gate_is_armed` is false. Asked of the run alone, approving that card
        # answered "requires an armed run security context" and the switch
        # never moved: the question nobody could answer from the first paragraph
        # above, minted by a different door. `asks_for` is `gate_is_armed` plus
        # that one case, and it lives beside the gate too.
        if (
            not isinstance(security_context, ToolRunSecurityContext)
            or not (exact_approval.pending.switched_off      # `B3044`: asked for a switch, not by the gate
                    or security_context.asks_for(
                        getattr(block, "tool_type", None),
                        getattr(block, "content", None),
                    ))
        ):
            return _refused(
                block,
    {
                        "error": "Exact-action approval requires an armed run security context.",
                        "exit_code": 1,
                        "blocked": True,
                        "policy": "exact_tool_approval",
                    },
                session_id=session_id,
                owner=owner,
            )
        # Second half, preserved exactly: an approval granted before untrusted
        # content entered was granted under a different threat model, and taint
        # arriving afterwards must not be able to spend it. At the default rung
        # the two halves together are byte-for-byte the old condition.
        if (
            security_context.external_untrusted_context_seen
            and not exact_approval.pending.external_untrusted_context_seen
        ):
            return _refused(
                block,
    {
                        "error": (
                            "This approval was given before untrusted content entered "
                            "the run, so it cannot authorize an action now."
                        ),
                        "exit_code": 1,
                        "blocked": True,
                        "policy": "exact_tool_approval",
                    },
                session_id=session_id,
                owner=owner,
            )
        if (
            exact_approval.pending.tool_name
            in {"edit_document", "suggest_document", "update_document"}
            and (
                not exact_approval.pending.document_id
                or exact_approval.pending.document_version is None
                or not exact_approval.pending.document_digest
            )
        ):
            return _refused(
                block,
    {
                        "error": (
                            "The approved document action has no sealed target and "
                            "cannot be executed."
                        ),
                        "exit_code": 1,
                        "blocked": True,
                        "policy": "exact_tool_approval",
                    },
                session_id=session_id,
                owner=owner,
            )
        sealed_workspace = exact_approval.pending.workspace
        if sealed_workspace and not await _sealed_workspace_holds(sealed_workspace, owner):
            return _refused(
                block,
    {
                        "error": (
                            "The approved workspace is no longer a valid safe "
                            "directory. Review the action again."
                        ),
                        "exit_code": 1,
                        "blocked": True,
                        "policy": "exact_tool_approval",
                    },
                session_id=session_id,
                owner=owner,
            )
        approval_claimed = exact_approval.claim(
            owner=owner,
            session_id=session_id,
            tool_name=getattr(block, "tool_type", None),
            content=getattr(block, "content", None),
            workspace=workspace,
            # `B1660`: read by the run's own record of the files it made.
            files=getattr(security_context, "files", None),
        )
        if not approval_claimed:
            return _refused(
                block,
    {
                        "error": "The exact-action approval did not match this tool request.",
                        "exit_code": 1,
                        "blocked": True,
                        "policy": "exact_tool_approval",
                    },
                session_id=session_id,
                owner=owner,
            )

    held_back = _held_by_labels(getattr(block, "tool_type", None))
    if held_back:
        return _refused(block, {"error": held_back, "exit_code": 1, "blocked": True,
                                "policy": "labels"}, session_id=session_id, owner=owner)

    # `B2790`. Nothing but a console goes to an out-of-band network: asked of
    # every call, an approved one and a hire's included.
    # As the person it is for, whose own zones hold for it too (`B2797`).
    from src import oob
    asks_as = _tool_person.set(normalize_owner(owner))
    try:
        closed_off = await asyncio.to_thread(oob.call_refusal, getattr(block, "tool_type", None),
                                             getattr(block, "content", None))
    finally:
        _tool_person.reset(asks_as)
    if closed_off:
        return _refused(block, {"error": closed_off, "exit_code": 1, "blocked": True,
                                "policy": "out_of_band"}, session_id=session_id, owner=owner)
    # `B2907`. What could not run whatever the person says is told to the model now,
    # and never put in front of them as a thing to allow.
    if not approval_claimed and getattr(block, "tool_type", None) in ("infra", "host"):
        cannot = await asyncio.to_thread(cannot_run, block, owner)
        if cannot:
            return _refused(block, {"error": cannot, "exit_code": 1, "blocked": True, "policy": "cannot_run"},
                            session_id=session_id, owner=owner)

    workstation_only = False
    # `B2681`. Inside an Autopilot window, a `play` of a playbook that removes
    # nothing runs without a card, within the window's limits; outside them
    # it is asked as always. Never for a token's run.
    autopilot_claim = None
    if (isinstance(security_context, ToolRunSecurityContext) and not approval_claimed
            and getattr(block, "tool_type", None) == "host" and _host_play_call(getattr(block, "content", None))):
        from src import host_autopilot
        autopilot_claim = await asyncio.to_thread(
            host_autopilot.claim, owner, getattr(block, "content", None), run_key=session_id,
            delegated=bool(security_context.delegated_credential))
    if isinstance(security_context, ToolRunSecurityContext) and not approval_claimed \
            and autopilot_claim is None:
        decision = security_context.decision_for(
            getattr(block, "tool_type", None),
            getattr(block, "content", None),
        )
        # `B1725`. Cleared because it runs in the workstation: it runs there.
        workstation_only = bool(decision.allowed and decision.workstation_approved)
        if not decision.allowed:
            logger.warning(
                "External-context policy blocked tool=%r",
                getattr(block, "tool_type", None),
            )
            return _refused(
                block,
                blocked_tool_result(
                    getattr(block, "tool_type", None),
                    decision.reason or "Tool blocked by external-context policy.",
                )[1],
                session_id=session_id,
                owner=owner,
            )

    # `B968`. With the workstation on for this person, the workspace is a folder
    # in their workstation home: handed to the tools that run there, and never
    # bound here, where it would confine this machine's resolvers to a path
    # this machine does not have.
    station_workspace = workspace if (workspace and _works_in_workstation(owner)) else None
    token = _active_workspace.set(None if station_workspace else (workspace or None))
    # `B1179`. Who this call acts for, for every loopback the tool makes.
    person_token = _tool_person.set(normalize_owner(owner))
    # `B1646`. Whether it is a hire's run, for what `$PANTHEON_PROJECTS` names.
    hired_token = _hired_call.set(bool(getattr(tool_policy, "hired", False)))
    # `B2474`. Whether a bearer token drives this call, for the decisions a tool
    # makes inside itself (the LAN grant), which the tool list cannot reach.
    from src.outbound_fetch import mark_token_run, unmark_token_run
    token_run_token = mark_token_run(
        isinstance(security_context, ToolRunSecurityContext)
        and bool(security_context.delegated_credential))
    _t0 = time.monotonic()
    _tool_name = getattr(block, "tool_type", None)
    _tool_outcome = "ok"
    _tool_detail = None
    _refused_at_the_door = False
    # `B2500`. A step that changes something says so before it runs, so a stop
    # that cuts it off can be told apart from one that never started.
    from src import step_ledger
    _intent = step_ledger.begin(_tool_name, session_id=session_id, owner=owner)
    autopilot_token = None
    if autopilot_claim is not None:
        from src import host_autopilot
        autopilot_token = host_autopilot.current_claim.set(autopilot_claim)
    # `B2745`. An admin tool acts as its person through the assistant, whatever
    # started the turn: a setting it saves is recorded as theirs, and so is it.
    from src import audit_context
    acting_token = (audit_context.current.set(audit_context.Acting(normalize_owner(owner), audit_context.ASSISTANT))
                    if _tool_name in _ADMIN_ONLY_TOOLS else None)
    try:
        output = await _execute_tool_block_impl(
            block,
            session_id=session_id,
            disabled_tools=disabled_tools,
            owner=owner,
            progress_cb=progress_cb,
            tool_policy=tool_policy,
            approved_document_id=(
                exact_approval.pending.document_id
                if approval_claimed
                else None
            ),
            approved_document_version=(
                exact_approval.pending.document_version
                if approval_claimed
                else None
            ),
            approved_document_digest=(
                exact_approval.pending.document_digest
                if approval_claimed
                else None
            ),
            # `B3040`: and by which card, for the access the person gave with it.
            approved_card={**(exact_approval.pending.shown or {}), "access_key": exact_approval.pending.approval_id} if approval_claimed else None,
            station_workspace=station_workspace,
            workstation_only=workstation_only,
        )
        if isinstance(security_context, ToolRunSecurityContext):
            security_context.observe_tool_result(
                getattr(block, "tool_type", None),
                output[1],
                getattr(block, "content", None),
            )
        # A tool that returns {"error": ...} has failed. It does not raise, so
        # counting exceptions alone would report a 0% failure rate for the most
        # common way a tool fails in this codebase — which is exactly the sort
        # of metric that is worse than none.
        result = output[1] if isinstance(output, tuple) and len(output) > 1 else None
        _refused_at_the_door = result is not None and str(output[0]).endswith(": BLOCKED")
        # `B2340`. A failed run says why, once, here: every tool passes through
        # this wrapper, and the card, the reloaded card and the text the model
        # reads back (`format_tool_result`) all take it from the result.
        if isinstance(result, dict) and FAILURE_KEY not in result:
            result.update(failure_fields(result, _failure_command(block)))
        if isinstance(result, dict) and (result.get("error") or result.get("exit_code")):
            # `P17-07`. "Refused" and "ran and failed" are different facts and
            # the column could not tell them apart, so a gap analysis reading it
            # would count a policy block as a broken tool. A result that declares
            # itself blocked says `blocked`; everything else keeps `error`.
            _tool_outcome = "blocked" if result.get("blocked") else "error"
            # `P17-13`. Was `{"policy": …}` or nothing, so seven of eight real
            # failures recorded that they happened and never why.
            _tool_detail = _failure_detail(result, result.get("policy"))
        return output
    except Exception as exc:
        _tool_outcome = "exception"
        # An exception is the one failure whose reason was never anywhere near
        # the events table, because nothing returns a result dict to read it
        # from. The type name is source text; the message goes through the same
        # redaction as every other stored error.
        _tool_detail = _failure_detail({"error": f"{type(exc).__name__}: {exc}"})
        raise
    finally:
        if autopilot_token is not None:
            from src import host_autopilot
            host_autopilot.current_claim.reset(autopilot_token)
            if not autopilot_claim.get("done"):
                # Claimed and never reached the host (refused before it ran,
                # or cut off): the slot is given back.
                await asyncio.to_thread(host_autopilot.finish, autopilot_claim, outcome="not_run")
        if acting_token is not None:
            audit_context.current.reset(acting_token)
            _row = _admin_tool_row(_tool_name, getattr(block, "content", None),
                                   "blocked" if _refused_at_the_door else _tool_outcome)
            if _row is not None:
                from src.events import record_admin_audit
                audit_context.off_loop(record_admin_audit, actor=normalize_owner(owner),
                                       via=audit_context.ASSISTANT, **_row)
        _active_workspace.reset(token)
        _tool_person.reset(person_token)
        _hired_call.reset(hired_token)
        unmark_token_run(token_run_token)
        # A Stop cancels the task: the step ended here, cut short, which the
        # ledger says rather than "ok".
        step_ledger.settle(_intent, _tool_name, session_id=session_id, owner=owner,
                           outcome=("cancelled" if isinstance(sys.exc_info()[1], asyncio.CancelledError)
                                    else _tool_outcome))
        # P14-02. Guarded and last: instrumentation never changes whether a tool
        # call succeeded, and never delays its result.
        try:
            from src.events import record_event
            record_event("tool_call", name=_tool_name, session_id=session_id,
                         owner=owner, outcome=_tool_outcome, detail=_tool_detail,
                         duration_ms=int((time.monotonic() - _t0) * 1000))
        except Exception:
            pass


async def _execute_tool_block_impl(
    block: Any,
    session_id: Optional[str] = None,
    disabled_tools: Optional[set] = None,
    owner: Optional[str] = None,
    progress_cb: Optional[Callable[[Dict], Awaitable[None]]] = None,
    tool_policy: Optional[Any] = None,
    approved_document_id: Optional[str] = None,
    approved_document_version: Optional[int] = None,
    approved_document_digest: Optional[str] = None,
    approved_card: Optional[Dict[str, Any]] = None,
    station_workspace: Optional[str] = None,
    workstation_only: bool = False,
) -> Tuple[str, Dict]:
    """Execute a single tool block. Returns (description, result_dict).

    `workstation_only`: Computer Use let this step run without a card because
    it runs inside the workstation (`B1725`), so it runs there or not at all.

    `approved_card` is the card the person said yes to, as it was made, for a
    tool held to what it showed (`B2727`).

    `station_workspace` is the workspace when it is a folder in the person's
    workstation (`B968`); a workspace on this machine is bound by the caller.

    `progress_cb` is forwarded to long-running subprocess tools
    (bash, python) so the agent loop can emit `tool_progress` SSE
    events while the command is in flight. Ignored by other tools.
    """
    from src.tool_implementations import (
        do_search_chats, do_manage_tasks,
        do_manage_skills, do_use_skill, do_find_tools, do_api_call, do_manage_notes, do_ledger_table,
        do_manage_calendar,
        do_download_model, do_serve_model, do_list_served_models, do_stop_served_model,
        do_tail_serve_output,
        do_list_downloads, do_cancel_download, do_search_hf_models, do_list_cached_models,
        do_list_serve_presets, do_serve_preset, do_adopt_served_model,
        do_list_cookbook_servers,
        do_edit_image, do_trigger_research, do_manage_research, do_resolve_contact,
        do_manage_contact,
        do_vault_search, do_vault_get, do_vault_unlock,
        do_app_api,
    )

    # HACK:
    # This is a temporary workaround for a circular dependency between
    # tool_execution.py and agent_tools.__init__.py.
    #
    # See issue #4277:
    # refactor(tools): Move the registry from __init__.py into a
    # dedicated registry.py module.
    #
    # Do not copy this pattern elsewhere. This import should be removed
    # once the registry refactor is completed.
    try:
        agent_tools_mod = __import__("src.agent_tools", fromlist=["TOOL_HANDLERS"])
        dynamic_handlers = getattr(agent_tools_mod, "TOOL_HANDLERS", {})
    except ImportError:
        dynamic_handlers = {}

    tool = block.tool_type
    content = block.content

    # The block/disable gates below must match every policy-equivalent
    # spelling of the tool name (bare email names alias their mcp__email__
    # form — see email_tool_policy_names), not just the spelling the model
    # happened to emit.
    policy_names = email_tool_policy_names(tool)

    # Misformatted tool call detection: model put JSON inside ```python``` (or
    # similar) without naming the tool. Common with MiniMax-style outputs.
    # Return a helpful error so the model retries with the correct format.
    if tool in ("python", "json", "xml") and content.strip().startswith("{") and content.strip().endswith("}"):
        try:
            parsed = json.loads(content.strip())
            if isinstance(parsed, dict):
                desc = f"{tool}: misformatted tool call"
                result = {
                    "error": (
                        f"You wrote a JSON object inside a ```{tool}``` block, but that's not a tool call.\n"
                        "To call a tool, use the tool name as the fence tag, e.g.\n"
                        "```resolve_contact\n"
                        "{\"name\": \"...\"}\n"
                        "```\n"
                        "or\n"
                        "```send_email\n"
                        "{\"to\": \"...\", \"subject\": \"...\", \"body\": \"...\"}\n"
                        "```"
                    ),
                    "exit_code": 1,
                }
                return desc, result
        except (ValueError, TypeError):
            pass

    # Reject tools that the user has disabled for this request
    if disabled_tools and not policy_names.isdisjoint(disabled_tools):
        desc = f"{tool}: BLOCKED"
        result = {"error": f"“{tool}” is switched off here, so nothing was run.", "exit_code": 1}
        logger.info(f"Tool blocked by user: {tool}")
        return desc, result

    if tool_policy and any(tool_policy.blocks(name) for name in policy_names):
        desc = f"{tool}: BLOCKED"
        # `B1101`. The policy's own sentence, the one the loop's refusal says
        # (`ToolPolicy.refusal_for`) — this said "forbade by the active
        # guide-only policy" for a step's allowlist and a denylist alike.
        result = {
            "error": tool_policy.refusal_for(policy_names, called=tool),
            "exit_code": 1,
        }
        logger.warning("Tool policy blocked tool=%s", tool)
        return desc, result

    if tool in _ADMIN_ONLY_TOOLS and not _owner_is_admin(owner):
        desc = f"{tool}: BLOCKED"
        result = {"error": f"Tool '{tool}' requires an admin user.", "exit_code": 1}
        logger.warning("Admin tool blocked for non-admin owner=%r tool=%s", owner, tool)
        return desc, result

    # `P20-03`. Asked once, here, and nowhere else in this function: does this
    # call run in the person's workstation? True only for the nine shell and
    # file tools, with the workstation on, routing not switched off and the
    # person allowed to use it (`workstation_tools.routes`).
    in_workstation = _runs_in_workstation(tool, owner)
    if workstation_only and not _inside_workstation_now(tool, owner, in_workstation, block.content):
        logger.warning("Computer Use step %s not run: it would no longer run in the workstation",
                       tool)
        return f"{tool}: NOT RUN", {
            "error": WORKSTATION_ONLY_SENTENCE, "exit_code": 1,
            "blocked": True, "policy": "computer_use",
        }

    # `B2502`. The admin's "commands only in a workstation": a command that
    # would run on this machine is not run, for an admin too. `git` and
    # `shell_with_login` run where the shell runs, which `_works_in_workstation`
    # says for them as `routes` does for the nine.
    from src import command_place
    if command_place.refused_here(
            tool, in_workstation or (tool in ("git", "shell_with_login")
                                     and _works_in_workstation(owner))):
        logger.warning("Command tool %s not run: an admin keeps commands in the workstation", tool)
        return command_place.refusal(tool)

    # A non-admin is refused `bash` and the file tools because here they reach
    # the process that holds every secret. In the workstation they reach the
    # person's own home, which is what `can_use_workstation` granted — so the
    # refusal is lifted for exactly those calls and nothing wider. `B985`:
    # `get_workspace` with them, because for that person it answers about that
    # home (`workstation_tools.LIFTED_TOOLS`, the one list the advertised set
    # reads too).
    if (is_public_blocked_tool(tool) and not _owner_is_admin(owner) and not in_workstation
            and not _lifted_for(tool, owner)):
        desc = f"{tool}: BLOCKED"
        # `P2-25`. The refusal used to say only *that* it was refused. The
        # register in `tool_security` exists so nobody has to re-litigate an
        # entry from the name alone, and the person who hit the wall is the
        # reader who most needs it — a reason in a comment is documentation for
        # maintainers, a reason in the refusal is documentation for the user
        # (`Law 15`). It is also what stops the register going stale: a name
        # whose reason nobody ever sees is a name whose reason nobody checks.
        # `B1382`: the sentence lives in `tool_security.non_admin_refusal`,
        # which the loop's own refusal reads too.
        result = {
            "error": non_admin_refusal(tool),
            "exit_code": 1,
        }
        logger.warning("Public tool policy blocked owner=%r tool=%s", owner, tool)
        return desc, result

    # `P20-03`. Above every path that could run on this machine — the `#!bg`
    # launcher, the MCP map, `_direct_fallback` — so a call that belongs in the
    # workstation is never run here instead: if the workstation is down or
    # refuses, the answer says so (`WorkstationError.as_result()`).
    if in_workstation:
        from src.agent_tools.workstation_tools import run_in_workstation
        desc, result = await run_in_workstation(
            tool, content, owner=owner, session_id=session_id, progress_cb=progress_cb,
            workspace=station_workspace, agent=getattr(tool_policy, "agent_id", None))
        logger.info(f"Tool executed in the workstation: {desc} -> exit_code={result.get('exit_code', 'n/a')}")
        return desc, result

    # Background execution: a `bash` block whose first line is the `#!bg`
    # marker runs DETACHED — returns a job id immediately so the chat stream
    # isn't held open for a multi-minute install/ffmpeg/download. The always-on
    # monitor re-invokes the agent with the full output when the job finishes.
    if tool == "bash" and session_id:
        _is_bg, _bg_cmd = _split_bg_marker(content)
        if _is_bg and _bg_cmd:
            from src import bg_jobs
            from src.agent_env import agent_subprocess_env  # `B2470`
            from src.agent_tools.subprocess_tools import add_note, chat_key, host_start_folder
            # `B962`: where the chat's shell is, as its foreground calls start.
            # The job is detached, so where it ends moves nothing.
            _bg_cwd, _bg_notes = host_start_folder(chat_key("host", owner, session_id),
                                                   agent_cwd())
            # `B1640`: and with the person's projects folder, as the
            # foreground shell has it.
            rec = bg_jobs.launch(_bg_cmd, session_id=session_id, cwd=_bg_cwd,
                                 env=agent_subprocess_env(projects_env(owner)))
            short = _bg_cmd.strip().split(chr(10))[0][:80]
            desc = f"bash (background): {short}"
            result = {
                "output": (
                    f"Started background job `{rec['id']}`. It is running detached; "
                    f"do NOT wait for it or poll it. You will be automatically re-invoked "
                    f"with its full output when it finishes. Continue with other work, or "
                    f"end your turn now and resume when the result arrives. If the user "
                    f"later asks to check progress or stop it, call the manage_bg_jobs "
                    f"tool yourself (output or kill); do not tell them to run a tool "
                    f"command, and do not surface raw tool syntax in your reply."
                ),
                "exit_code": 0,
                "bg_job_id": rec["id"],
                "cwd": _bg_cwd,
            }
            add_note(result, *_bg_notes)
            logger.info(f"Tool executed: {desc} -> bg job {rec['id']}")
            return desc, result

    # Route MCP-extracted tools through the MCP manager. Forward
    # the progress callback so long-running subprocess tools
    # (bash, python) can stream `tool_progress` events to the UI.
    if tool in _MCP_TOOL_MAP:
        first_line = content.split(chr(10))[0][:80]
        desc = f"{tool}: {first_line}"
        result = await _call_mcp_tool(tool, content, progress_cb=progress_cb,
                                      session_id=session_id, owner=owner)
    elif tool == "get_workspace" and (station_workspace or _works_in_workstation(owner)):
        # `B968`. Asked where the tools work, answered about where they work.
        from src.agent_tools.workstation_tools import describe_workspace
        desc = "get_workspace: "
        result = await describe_workspace(owner, station_workspace)
    elif tool in ("grep", "glob", "ls", "get_workspace"):
        # Code-navigation tools — no MCP server; run the direct implementation.
        # `B1424`: with the owner, so `get_workspace` names their own folder.
        first_line = content.split(chr(10))[0][:80]
        desc = f"{tool}: {first_line}"
        result = await _direct_fallback(tool, content, progress_cb=progress_cb, owner=owner) \
            or {"error": f"{tool}: execution failed", "exit_code": 1}
    elif tool in ("apply_patch", "todowrite"):
        first_line = content.split(chr(10))[0][:80]
        desc = f"{tool}: {first_line}" if first_line else tool
        result = await _direct_fallback(tool, content, session_id=session_id, owner=owner) \
            or {"error": f"{tool}: execution failed", "exit_code": 1}
    elif tool == "computer":
        # `P20-04`. A registry tool dispatched by name, because the registry
        # fallback at the end of this chain passes no owner — and whose
        # workstation display the click lands on is the whole question.
        from src.agent_tools.computer_tools import command_line
        desc = f"computer: {command_line(content)}"
        result = await _direct_fallback(tool, content, session_id=session_id, owner=owner) \
            or {"error": "computer: execution failed", "exit_code": 1}
    elif tool == "agent_browser":
        # `P25-05`. By name, with the owner: whose browser is the question.
        from src.agent_tools.browser_tools import command_line as _browser_line
        desc = f"agent_browser: {_browser_line(content)}"
        result = await _direct_fallback(tool, content, session_id=session_id, owner=owner,
                                        agent_id=getattr(tool_policy, "agent_id", None)) \
            or {"error": "agent_browser: execution failed", "exit_code": 1}
    elif tool == "network":
        # `P16-20`. By name, with the owner: whose workstation the check runs in.
        from src.agent_tools.network_tools import command_line as _net_line
        desc = f"network: {_net_line(content)}"
        # `B1475`: and the agent — which linked vault logins `list` may name.
        result = await _direct_fallback(tool, content, session_id=session_id, owner=owner,
                                        agent_id=getattr(tool_policy, "agent_id", None)) \
            or {"error": "network: execution failed", "exit_code": 1}
    elif tool == "host":
        # `B2660`. By name, with the owner: which hosts they may reach.
        from src.agent_tools.hosts_tools import command_line as _host_line, run_host
        desc = f"host: {_host_line(content)}"
        if _plan_mode_turn(disabled_tools) and _host_fix_call(content):
            # `B2673`. Plan mode keeps the diagnose questions; a fix is not one.
            result = {"error": "host: plan mode only reads. Put the fix in the plan; "
                               "it runs once the plan is approved.", "exit_code": 1}
        else:
            from src.host_jobs import heard_by      # `B3063`: its card shows a job as it runs
            with heard_by(progress_cb):
                result = await run_host(content, owner=owner,
                                        agent_id=getattr(tool_policy, "agent_id", None), shown=approved_card)
    elif tool == "infra":
        # `B2722`. By name, with the owner, the chat and the workspace: whose
        # map, whose words, and where a check runs.
        from src.agent_tools.infra_tools import command_line as _infra_line, run_infra
        desc = f"infra: {_infra_line(content)}"
        if _plan_mode_turn(disabled_tools) and asks_every_time("infra", content):
            # `B2727`, as a host fix (`B2673`): plan mode looks and does not change.
            result = {"error": "infra: plan mode only reads. Put the change in the plan; "
                               "it runs once the plan is approved.", "exit_code": 1}
        else:
            from src.host_jobs import heard_by      # `B3063`
            with heard_by(progress_cb):
                result = await run_infra(content, owner=owner, session_id=session_id,
                                         agent_id=getattr(tool_policy, "agent_id", None),
                                         station_workspace=station_workspace,
                                         shown=approved_card)
    elif tool == "telemetry":
        # `B2595`. By name, with the owner: whether they may read telemetry.
        from src.agent_tools.telemetry_tools import command_line as _tel_line, run_telemetry
        desc = f"telemetry: {_tel_line(content)}"
        result = await run_telemetry(content, owner=owner, agent_id=getattr(tool_policy, "agent_id", None))
    elif tool == "connections":
        # `P27-09`. By name, with the owner, the agent and the workspace: whose
        # vault, which agent's grants, and where a test runs.
        from src.agent_tools.connections_tools import command_line as _conn_line, run_connections
        desc = f"connections: {_conn_line(content)}"
        result = await run_connections(content, owner=owner, agent_id=getattr(tool_policy, "agent_id", None),
                                       station_workspace=station_workspace)
    elif tool == "shell_with_login":
        # `P27-07`. By name, with the owner and the turn's workspace: whose
        # vault, and where their shell runs, are the whole question.
        from src.agent_tools.login_shell_tools import command_line as _login_line, run_with_login
        desc = f"shell_with_login: {_login_line(content)}"
        result = await run_with_login(content, owner=owner, station_workspace=station_workspace,
                                      session_id=session_id, agent_id=getattr(tool_policy, "agent_id", None))
    elif tool == "git":
        # `P25-03`. By name, with the owner and the turn's workspace: whose git,
        # as whom, and in which folder are the whole question.
        from src.agent_tools.git_tools import command_line as _git_line, run_git
        desc = f"git: {_git_line(content)}"
        result = await run_git(content, owner=owner, station_workspace=station_workspace,
                               session_id=session_id, agent_id=getattr(tool_policy, "agent_id", None))
    elif tool == "lsp":
        # `code-ide` P6 (`B2325`). By name, with the owner and the turn's
        # workspace: which project's language servers is the whole question.
        from src.agent_tools.lsp_tools import command_line as _lsp_line, run_lsp
        desc = f"lsp: {_lsp_line(content)}"
        result = await run_lsp(content, owner=owner, station_workspace=station_workspace)
    elif tool == "code":
        # `code-ide` P20 (`B2434`). By name, with the owner, the turn's
        # workspace and the agent: whose projects, and who the Code page
        # follows, is the whole question.
        from src.agent_tools.code_tools import command_line as _code_line, run_code
        desc = f"code: {_code_line(content)}"
        result = await run_code(content, owner=owner, station_workspace=station_workspace,
                                session_id=session_id, agent=getattr(tool_policy, "agent_id", None))
    elif tool == "debug":
        # `code-ide` P7 (`B2327`). By name, with the owner and the turn's
        # workspace: whose program, in which project, is the whole question.
        from src.agent_tools.debug_tools import command_line as _debug_line, run_debug
        desc = f"debug: {_debug_line(content)}"
        result = await run_debug(content, owner=owner, station_workspace=station_workspace,
                                 session_id=session_id)
    elif tool == "subtask":
        # `code-ide` P9 (`B2329`). By name: whose chat hands the work on, in
        # which project, and which of the chat's tools are switched off this
        # turn (a child is never given one) is the whole question.
        from src.code_children import command_line as _subtask_line, run_subtask
        desc = f"subtask: {_subtask_line(content)}"
        result = await run_subtask(content, owner=owner, session_id=session_id,
                                   station_workspace=station_workspace,
                                   disabled_tools=disabled_tools)
    elif tool == "manage_bg_jobs":
        # Inspect/kill detached `bash` jobs; needs session_id to scope to chat.
        desc = f"manage_bg_jobs: {content.split(chr(10))[0][:80]}"
        result = await _direct_fallback(tool, content, session_id=session_id, owner=owner) \
            or {"error": "manage_bg_jobs: execution failed", "exit_code": 1}
    elif tool in ("create_document", "update_document", "edit_document",
                  "suggest_document", "manage_documents"):
        desc = f"{tool}: {content.split(chr(10))[0][:80]}"
        result = await _document_tool_dispatch(
            tool,
            content,
            session_id,
            owner,
            document_id=approved_document_id,
            document_version=approved_document_version,
            document_digest=approved_document_digest,
        ) \
            or {"error": f"{tool}: execution failed", "exit_code": 1}
        if tool in ("edit_document", "suggest_document") and "title" in (result or {}):
            desc = f"{tool}: {result.get('title', '')}"
    elif tool == "search_chats":
        query = content.split("\n")[0].strip()
        desc = f"search_chats: {query[:80]}"
        result = await do_search_chats(query, owner=owner)
    elif tool in ("chat_with_model", "ask_teacher", "list_models"):
        # Migrated to the agent_tools registry (#3629): dispatched through
        # TOOL_HANDLERS with the owner/session ctx these tools need, instead
        # of the legacy dispatch_ai_tool elif. The impls live in
        # src/agent_tools/model_interaction_tools.py.
        first_line = content.split(chr(10))[0].strip()[:60]
        desc = f"{tool}: {first_line}" if first_line else tool
        result = await _document_tool_dispatch(tool, content, session_id, owner) \
            or {"error": f"{tool}: execution failed", "exit_code": 1}
    elif tool == "apollo":
        # Apollo's records (`src/apollo/tool.py`), dispatched through
        # TOOL_HANDLERS with the owner/session ctx, as the session tools are.
        first_line = content.split(chr(10))[0].strip()[:60]
        desc = f"apollo: {first_line}" if first_line else "apollo"
        result = await _document_tool_dispatch(tool, content, session_id, owner) \
            or {"error": "apollo: execution failed", "exit_code": 1}
    elif tool == "board":
        # `B2465`. Pantheon Boards, by name with the owner, the session (Apollo's
        # chat, or a goal's run) and the agent: who acts decides what they may.
        from src.boards.tool import board as _board, command_line as _board_line
        desc = f"board: {_board_line(content)}"
        result = await _board(content, owner=owner, session_id=session_id,
                              agent_id=getattr(tool_policy, "agent_id", None))
    elif tool == "fleet":
        # An Apollo lead's team (`src/apollo/fleet_tool.py`). The task comes
        # from the run's own session, never from the arguments.
        first_line = content.split(chr(10))[0].strip()[:60]
        desc = f"fleet: {first_line}" if first_line else "fleet"
        result = await _document_tool_dispatch(tool, content, session_id, owner) \
            or {"error": "fleet: execution failed", "exit_code": 1}
    elif tool in ("create_session", "list_sessions", "send_to_session", "manage_session", "read_chat"):
        # Migrated to the agent_tools registry (#3629): dispatched through
        # TOOL_HANDLERS with the owner/session ctx these tools need. The impls
        # live in src/agent_tools/session_tools.py.
        first_line = content.split(chr(10))[0].strip()[:60]
        desc = f"{tool}: {first_line}" if first_line else tool
        result = await _document_tool_dispatch(tool, content, session_id, owner) \
            or {"error": f"{tool}: execution failed", "exit_code": 1}
    elif tool in ("pipeline", "manage_memory", "ui_control"):
        from src.ai_interaction import dispatch_ai_tool
        desc, result = await dispatch_ai_tool(tool, content, session_id, owner=owner)
    elif tool == "manage_tasks":
        desc = "manage_tasks"
        result = await do_manage_tasks(content, owner=owner, session_id=session_id)
    elif tool == "manage_workflows":
        # `B1878`. Read, test and explain workflows; never a person's check,
        # fix or answer (`src/tools/workflows.py`).
        from src.tool_implementations import do_manage_workflows
        desc = "manage_workflows"
        result = await do_manage_workflows(content, owner=owner)
    elif tool == "manage_skills":
        desc = "manage_skills"
        result = await do_manage_skills(content, owner=owner)
    elif tool == "use_skill":
        # `B1737`. Read-only: open or search the skills, chosen by the model.
        desc = "use_skill"
        result = await do_use_skill(content, owner=owner)
    elif tool == "find_tools":
        # `B1755`. Read-only: search the tool register; the loop loads the hits.
        desc = "find_tools"
        result = await do_find_tools(content, owner=owner)
    elif tool == "api_call":
        first_line = content.split("\n")[0].strip()[:60]
        desc = f"api_call: {first_line}"
        result = await do_api_call(content, owner=owner)   # `P27-02`
    elif tool in ("manage_endpoints", "manage_mcp", "manage_webhooks", "manage_tokens", "manage_settings"):
        # Registry-dispatched (agent_tools.admin_tools); owner threaded for ownership/admin checks.
        desc = tool
        result = await _direct_fallback(tool, content, owner=owner) \
            or {"error": f"{tool}: execution failed", "exit_code": 1}
    elif tool == "manage_notes":
        desc = "manage_notes"
        result = await do_manage_notes(content, owner=owner)
    elif tool == "collab":
        # `B2572`. Groups, notifications, shares, templates and signatures, by the
        # rules the pages keep (`src/tools/collab.py`).
        from src.tools.collab import do_collab, command_line as _collab_line
        desc = f"collab: {_collab_line(content)}"
        result = await do_collab(content, owner=owner, session_id=session_id)
    elif tool == "ledger_table":
        # `P24-30`. The finance agents' table: add, list, sum, update, delete, import.
        desc = "ledger_table"
        result = await do_ledger_table(content, owner=owner)
    elif tool == "manage_calendar":
        desc = "manage_calendar"
        result = await do_manage_calendar(content, owner=owner)
    elif tool == "download_model":
        desc = "download_model"
        result = await do_download_model(content, owner=owner)
    elif tool == "serve_model":
        desc = "serve_model"
        result = await do_serve_model(content, owner=owner)
    elif tool == "list_served_models":
        desc = "list_served_models"
        result = await do_list_served_models(content, owner=owner)
    elif tool == "stop_served_model":
        desc = "stop_served_model"
        result = await do_stop_served_model(content, owner=owner)
    elif tool == "tail_serve_output":
        desc = "tail_serve_output"
        result = await do_tail_serve_output(content, owner=owner)
    elif tool == "list_downloads":
        desc = "list_downloads"
        result = await do_list_downloads(content, owner=owner)
    elif tool == "cancel_download":
        desc = "cancel_download"
        result = await do_cancel_download(content, owner=owner)
    elif tool == "search_hf_models":
        desc = "search_hf_models"
        result = await do_search_hf_models(content, owner=owner)
    elif tool == "list_cached_models":
        desc = "list_cached_models"
        result = await do_list_cached_models(content, owner=owner)
    elif tool == "app_api":
        desc = "app_api"
        result = await do_app_api(content, owner=owner)
    elif tool == "list_serve_presets":
        desc = "list_serve_presets"
        result = await do_list_serve_presets(content, owner=owner)
    elif tool == "serve_preset":
        desc = "serve_preset"
        result = await do_serve_preset(content, owner=owner)
    elif tool == "adopt_served_model":
        desc = "adopt_served_model"
        result = await do_adopt_served_model(content, owner=owner)
    elif tool == "list_cookbook_servers":
        desc = "list_cookbook_servers"
        result = await do_list_cookbook_servers(content, owner=owner)
    elif tool == "edit_image":
        desc = "edit_image"
        result = await do_edit_image(content, owner=owner)
    elif tool == "edit_file":
        result = await _direct_fallback(tool, content) or {"error": "edit failed", "exit_code": 1}
        desc = result.get("output") or result.get("error") or "edit_file"
    elif tool == "trigger_research":
        desc = "trigger_research"
        result = await do_trigger_research(content, owner=owner)
    elif tool == "manage_research":
        desc = "manage_research"
        result = await do_manage_research(content, owner=owner)
    elif tool == "resolve_contact":
        desc = "resolve_contact"
        result = await do_resolve_contact(content, owner=owner)
    elif tool == "manage_contact":
        desc = "manage_contact"
        result = await do_manage_contact(content, owner=owner)
    elif tool == "vault_search":
        desc = "vault_search"
        result = await do_vault_search(content, owner=owner, agent=getattr(tool_policy, "agent_id", None))
    elif tool == "vault_get":
        desc = "vault_get"
        result = await do_vault_get(content, owner=owner, agent=getattr(tool_policy, "agent_id", None))
    elif tool == "vault_unlock":
        desc = "vault_unlock"
        result = await do_vault_unlock(content, owner=owner)
    elif tool in BUILTIN_EMAIL_TOOLS:
        # Bare email tool name from fenced-block models (e.g. Ollama) — route to MCP email server.
        # Non-admin owners never reach here: BUILTIN_EMAIL_TOOLS ⊆ NON_ADMIN_BLOCKED_TOOLS,
        # so is_public_blocked_tool() above already rejected them.
        mcp = get_mcp_manager()
        qualified = f"mcp__email__{tool}"
        desc = f"email: {tool}"
        if mcp:
            _raw = content.strip()
            args = {}
            _args_error = None
            if _raw:
                # A non-empty body is always meant to be the call's arguments,
                # and every email tool takes a JSON object. Anything that
                # isn't one is a correctable error — NOT a silent empty-args
                # call, which would read the DEFAULT mailbox/folder instead of
                # the one the model meant (#3966 class). Only an EMPTY body
                # keeps the no-arg path (e.g. ```list_email_accounts```).
                try:
                    parsed = json.loads(_raw)
                except (json.JSONDecodeError, TypeError) as _je:
                    # Covers both `{account: "work"}` (looks like JSON, bad)
                    # and `account: work` (not JSON at all).
                    _args_error = (
                        f"'{tool}' arguments are not valid JSON ({_je}). "
                        'Send a JSON object, e.g. {"account": "work"} — '
                        "keys and string values need double quotes."
                    )
                else:
                    if isinstance(parsed, dict):
                        args = _without_reserved_args(parsed)   # `B1922`
                    else:
                        _args_error = (
                            f"'{tool}' arguments must be a JSON object, "
                            'e.g. {"uid": "..."} — got a JSON array/value instead.'
                        )
            if _args_error is not None:
                result = {"error": _args_error, "exit_code": 1}
            else:
                if owner:
                    args = dict(args)
                    args[_EMAIL_MCP_OWNER_ARG] = owner
                result = await mcp.call_tool(qualified, args)
        else:
            result = {"error": "MCP manager not available", "exit_code": 1}
    elif tool.startswith("mcp__"):
        # MCP tool dispatch
        mcp = get_mcp_manager()
        if mcp:
            desc = f"mcp: {tool}"
            args, parse_error = _parse_qualified_mcp_args(tool, content)
            refused = None if parse_error else _manage_rag_refusal(tool, args, owner)   # `B1923`
            if parse_error:
                result = {"error": parse_error, "exit_code": 1}
            elif refused:
                result = refused
            elif tool == "mcp__image_gen__generate_image" and nobody_mode.keeps_nothing():
                # `B2097`: as the bare name's call — made here, kept nowhere.
                result = await _image_keeping_nothing(args, session_id, owner)
            else:
                # `B1922`: the image server is told whom it draws for too,
                # and `B1923` the RAG server whose index it reads.
                if owner and _server_takes_the_owner(tool):
                    args = dict(args)
                    args[_EMAIL_MCP_OWNER_ARG] = owner
                result = await mcp.call_tool(tool, args)
                if tool == "mcp__image_gen__generate_image":
                    _promote_image_fields(result)   # as the bare name's call does
        else:
            desc = f"mcp: {tool}"
            result = {"error": "MCP manager not available", "exit_code": 1}


    elif tool in dynamic_handlers:
        first_line = content.split(chr(10))[0][:80]
        desc = f"registry: {tool} {first_line}".strip()
        res = await _direct_fallback(tool, content, progress_cb=progress_cb)

        if isinstance(res, tuple):
            desc, result = res
        else:
            result = res or {"error": f"{tool}: execution failed", "exit_code": 1}

    else:
        desc = f"unknown: {tool}"
        result = {
            "error": f"Unknown tool: {tool}",
            "exit_code": 1
        }

    # `B2097`: a Nobody turn's command, query or prompt is not written to the
    # log — only which tool ran.
    _logged = desc if nobody_mode.current_policy().log_user_text else tool   # `B2400`
    logger.info(f"Tool executed: {_logged} -> exit_code={result.get('exit_code', 'n/a')}")
    return desc, result


# ---------------------------------------------------------------------------
# Result formatting
# ---------------------------------------------------------------------------

# Keys handled by the dedicated branches below — never echo them as raw JSON.
_FORMATTER_HANDLED_KEYS = {
    "stdout", "stderr", "exit_code", "content", "size",
    "response", "results", "session_id", "name", "model", "session_name",
    "success", "path", "action", "title", "doc_id", "version", "applied",
    "error", "output",
    # `P20-04`. A picture reaches the model as an image part, beside this text
    # (`src/tool_result_images.py`). Serialised here it was 8,000 characters of
    # base64 per browser screenshot that no model can read as a picture.
    "images", "screenshot_caption",
    # `P22-13`. A structured `api_call`'s parsed body and status. The body is
    # already in `output` (capped at 12,000 characters); echoed here it would
    # reach the model a second time, up to 8,000 characters more of it.
    "body_json", "http_status",
    # `B2722`. The map change a card's Undo answers; the sentence beside it is
    # what the model is told.
    "infra_change",
    # `B1885`. And its headers, for a workflow's HTTP step that hands them on;
    # a model that asks for a structured reply is not handed them as text.
    "response_headers",
    # `B2340`. Said in words below, not echoed as JSON.
    FAILURE_KEY,
}


def format_tool_result(description: str, result: Dict) -> str:
    """Format a tool result into text for feeding back to the LLM."""
    parts = [f"### {description}"]

    # `B2135`. A terminal's output without what no model reads: colour codes,
    # overwritten progress lines, a line repeated, base64 too long to use.
    if "stdout" in result:
        if result["stdout"]:
            parts.append(f"**stdout:**\n```\n{shape_terminal_output(result['stdout'])}\n```")
        if result["stderr"]:
            parts.append(f"**stderr:**\n```\n{shape_terminal_output(result['stderr'])}\n```")
        parts.append(f"**exit_code:** {result.get('exit_code', 'unknown')}")
    elif "output" in result:
        # bash / python canonical result shape: {"output": ..., "exit_code": ...}
        parts.append(f"```\n{shape_terminal_output(result['output'])}\n```")
        if result.get("exit_code") not in (0, None):
            parts.append(f"**exit_code:** {result['exit_code']}")
    elif "content" in result:
        parts.append(f"**content ({result.get('size', '?')} chars):**\n```\n{result['content']}\n```")
    elif "response" in result:
        model = result.get("model", result.get("session_name", ""))
        if model:
            parts.append(f"**{model} responded:**\n{result['response']}")
        else:
            parts.append(result["response"])
    elif "results" in result:
        parts.append(result["results"])
    elif "session_id" in result and "name" in result:
        parts.append(f"Session created: **{result['name']}** (id: `{result['session_id']}`, model: {result.get('model', 'unknown')})")
    elif "success" in result:
        if result["success"]:
            parts.append(f"File written: {result['path']} ({result['size']} bytes)")
        else:
            parts.append(f"Error: {result.get('error', 'unknown')}")
    elif "action" in result:
        action = result["action"]
        if action == "create":
            parts.append(f"Document created: \"{result.get('title', '')}\" (id: {result['doc_id']}, v{result['version']})")
        elif action == "update":
            parts.append(f"Document updated: \"{result.get('title', '')}\" (v{result['version']})")
        elif action == "edit":
            parts.append(f'Document edited: "{result.get("title", "")}" (v{result.get("version", "?")}, {result.get("applied", 0)} edit(s) applied)')
    elif "error" in result:
        parts.append(f"**Error:** {result['error']}")

    # `B2340`. Why it failed and what to try, from the exit code and the error
    # output, so the next attempt fixes the cause instead of repeating the call.
    explained = failure_text(result.get(FAILURE_KEY) if isinstance(result.get(FAILURE_KEY), dict) else None)
    if explained:
        parts.append(explained)

    # Surface any additional structured payload (events, tasks, notes, calendars,
    # documents, attachments, etc.) that the dedicated branches above don't show.
    # Without this, tools that return {"response": "...", "events": [...]} would
    # silently drop the events list and the model would only see the summary line.
    extra = {k: v for k, v in result.items() if k not in _FORMATTER_HANDLED_KEYS}
    # `B2097`. A picture made in Nobody has no file, so its address is the
    # picture itself — megabytes of base64 the model cannot see as a picture
    # and the 8,000-character cap below would only cut. It is told the picture
    # was shown instead.
    if nobody_mode.is_data_url(extra.get("image_url")):
        extra["image_url"] = nobody_mode.SHOWN_NOT_SAVED
    if extra:
        try:
            # `B2135`. Compact: the indentation was a third of its tokens.
            extra_json = compact_json(extra)
            # Cap to avoid blowing the context window on huge payloads.
            if len(extra_json) > 8000:
                extra_json = extra_json[:8000] + f"\n... (truncated, {len(extra_json)} chars total)"
            parts.append(f"**data:**\n```json\n{extra_json}\n```")
        except (TypeError, ValueError):
            pass

    return "\n".join(parts)
