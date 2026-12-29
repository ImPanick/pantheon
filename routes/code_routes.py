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
  POST /api/code/from-chat  a code block from a chat reply, saved into the
                          project that reply's turn ran in, never another.
  POST /api/code/entry    a new file or folder, a rename, or a delete — the
                          file tree's own actions.
  POST /api/code/search   find in files and quick open (`ROUTES["search"]`):
                          ripgrep in the workstation, honouring `.gitignore`.
  POST /api/code/watch    what changed in the project after `since`, waiting up
                          to `wait_ms` for something to (`ROUTES["watch"]`).
  POST /api/code/design/page   `code-ide` P32: the Design tab's canvas, the
                          page the editor holds with its project files inline,
                          kept briefly; `GET .../design/page/{token}` serves it
                          to the sandboxed frame (`src/code_design.py`).
  POST /api/code/design/sketch a screenshot or sketch drafted as markup by
                          the Vision model, for the Design tab to put in.

Terminals (`code-ide` P3, `B2322`) are the workstation's own processes
(`ROUTES["proc_open"]` and the five beside it), relayed as the caller:

  POST /api/code/term/open    a terminal: the account's login shell on a
                              pseudo-terminal, started in a folder of the
                              project (`project`, `path`), `cols` x `rows`.
  GET  /api/code/term/list    the account's processes, terminals and the
                              rest — what a reloaded page reattaches to.
  POST /api/code/term/read    output past `since`, waiting up to `wait_ms`.
  POST /api/code/term/write   keystrokes or a paste, base64.
  POST /api/code/term/resize  a new size.
  POST /api/code/term/close   the process group killed and the process gone.

A workstation restart ends every shell (`B2575`, `src/code_term_keep.py`):
`/term/list` also answers `revive`, the terminals it ended, each with the
tail of what it printed, and `/term/open` with `revive` (one's `key`) opens
it again in its own folder.

A process id from another account is `not_found` in the workstation itself,
so there is nothing here to check twice.

Checkpoints (`code-ide` P4, `B2323`, `src/code_checkpoints.py`) are the
project's files recorded in a shadow git repository in the caller's own home,
never the project's own `.git`:

  GET  /api/code/checkpoints          the project's checkpoints, newest first;
                                      `?session=` for one chat's.
  POST /api/code/checkpoints          record the project now (`label`); with
                                      `session` and `message`, the mark a
                                      chat's message N starts from.
  POST /api/code/checkpoints/diff     what changed from `base` to `head`, or
                                      to the files now: each file's two texts,
                                      for the review pane.
  POST /api/code/checkpoints/restore  put the project back to `to` — every
                                      file, or only `paths`. The files as they
                                      were are recorded first, and that
                                      checkpoint comes back as `undo`. With
                                      `session` and `revert_message`, the chat
                                      goes back to before its message N, and
                                      its checkpoints after that stop being
                                      listed.
                                      `keep_sessions` names the project's
                                      other open chats: what only they wrote
                                      stays (`kept`), and so does what they
                                      and this chat both wrote (`shared`).

  GET  /api/code/commands          the Code chat's slash commands for the
                                   project: its command files, the person's
                                   own, skills, Pantheon's, MCP prompts
                                   (`src/code_commands.py`).
  POST /api/code/commands/expand   the message `/name arguments` sends, its
                                   `` !`…` `` run in the project folder.
  GET  /api/code/agents            the project's own agents and the person's,
                                   from Markdown (`src/code_agents.py`).
  GET  /api/code/git/status        the Source Control view: the project's
                                   changed files, branch and upstream
                                   (`src/code_git.py`).
  GET  /api/code/git/base          a file as the index has it, the text the
                                   editor's gutter compares against.
  GET  /api/code/git/hunks         a file's changes, staged and not, hunk by hunk.
  POST /api/code/git/hunk          stage, unstage or discard one hunk.
  POST /api/code/git/files         stage, unstage or discard whole files.
  GET  /api/code/git/blame         who last changed each line.
  POST /api/code/git/commit        commit what is staged, as the person.
  GET  /api/code/git/worktrees     the repository's worktrees.
  POST /api/code/git/worktree      add or remove one (never forced).

Language servers (`code-ide` P6, `B2325`, `src/code_lsp.py`): one per project
and language, in the person's own workstation, shared with the agent so both
see the same diagnostics:

  GET  /api/code/lsp/servers   the servers Pantheon knows; which the
                               workstation has and which are running.
  POST /api/code/lsp/sync      the editor's text for a file; the diagnostics
                               its server publishes for it.
  POST /api/code/lsp/closed    the editor closed a file: the server's copy
                               goes back to the file on disk.
  POST /api/code/lsp/saved     the editor saved a file.
  POST /api/code/lsp/request   one question about a file (`action`: hover,
                               completion, definition, references, rename,
                               format, symbols, code actions, calls…; P39:
                               inlay hints, `lens` reference counts,
                               `semantic_tokens`, `supertypes`, `subtypes`).
  GET  /api/code/lsp/problems  every running server's diagnostics in the
                               project, waiting up to `wait_ms` for news.
  POST /api/code/lsp/apply     a rename's or a quick fix's edits written to
                               files the editor does not have open, after a
                               checkpoint, so one press undoes it.
  POST /api/code/lsp/restart   a server stopped (it starts again on use).

Language packs and new projects (`code-ide` P34, `B2643`–`B2645`,
`src/code_packs.py`): what a language needs, installed as the person in their
own workstation, only when they press Install:

  GET  /api/code/packs          each pack's parts, which the workstation has,
                                its size, the room free, an install's output
                                as it runs, and the new-project templates.
  POST /api/code/packs/install  run a pack's install (`pack`), or with
                                `remove`, take away what it put there.
  POST /api/code/packs/stop     stop an install that is running.
  POST /api/code/packs/new      a new project in `~/projects` from a template
                                (`template`, `name`): its folder.

Parallel attempts (`code-ide` P41, `B2652`–`B2654`, `src/code_attempts.py`):
one task tried by two to four agents on the models picked, each in a git
worktree of its own, running on the server whether the window is open or not:

  GET  /api/code/attempts            the project's sets: each attempt's agent
                                     state, its change's size and its tests.
  POST /api/code/attempts            start a set (`prompt`, `models`, the chat
                                     `session` that leads them).
  GET  /api/code/attempts/diff       one attempt's change, file by file and
                                     hunk by hunk (`set`, `n`).
  POST /api/code/attempts/test       run one attempt's tests in its folder.
  POST /api/code/attempts/take       the whole change of an attempt, or the
                                     hunks picked from any, applied to the
                                     project after a checkpoint.
  POST /api/code/attempts/publish    commit, push and open a draft pull
                                     request for one attempt.
  POST /api/code/attempts/drop       remove an attempt (or the set): its
                                     worktree, its changes and its branch.

Child sessions (`code-ide` P9, `B2329`, `src/code_children.py`): the Code
chat's sub-tasks, children on Apollo's fleet engine, each in a chat of its own:

  POST /api/code/review        (P10, `B2330`) a reviewer for what changed since
                               checkpoint `base`: reads, changes nothing, and
                               reports with `Verdict: pass` or `changes`.
  GET  /api/code/children      the chat's sub-tasks, where each stands, and
                               how many reports wait for its next turn.

Trying the app (`code-ide` P10, `B2330`, `src/code_try.py`):

  GET  /api/code/try           what would serve the project, how its Android
                               app builds, and the dev server running now.
  POST /api/code/try/web       run the dev server the person saw, wait for its
                               port, open it in the workstation's browser.
  POST /api/code/try/web/stop  stop it.
  GET  /api/code/try/page      the workstation browser's page as a picture.
  POST /api/code/try/android   install the newest built app on the person's
                               Android VM and open it.

Every agent in the Code window (`code-ide` P11, `B2331`, `src/code_presence.py`):

  GET  /api/code/agents        also the person's saved agents and the leads of
                               their open Apollo goals, for the chat's picker.
  GET  /api/code/presence      who is working in the project and what each is
                               doing, and which files an agent just wrote.
  GET  /api/code/goals         goals bound to the project, and open ones that
                               could be.
  POST /api/code/goals/bind    bind one of the person's goals to the project:
                               its leads and teammates work there, each write
                               a checkpoint the window reviews and undoes.
  POST /api/code/goals/unbind  let it go.

Code as its own page (`code-ide` P12, `B2332`, `static/js/codePage.js`):

  GET  /api/code/tree          (above) leaves out dotfiles and what `.gitignore`
                               hides unless `?all=1`, which marks each `hidden`.
  GET  /api/code/projects      the switcher's list: the folders in the person's
                               own projects folders in their workstation.
  POST /api/code/project/notes `code-ide` P27 (`B2444`): the project's AGENTS.md
                               and notes.md where missing, kept out of git.
  GET  /api/code/project/cleanup `code-ide` P29 (`B2447`): the stale build and
                               test output a clean-up would remove, with counts
                               and sizes. Removes nothing.
  POST /api/code/project/cleanup the folders the person ticked, removed only
                               when a fresh scan still offers them.
  POST /api/code/project/import `B2545`: an uploaded .zip or tarball, checked and
                               repacked here, unpacked into a new project.
  GET  /api/code/project/export `B2545`: the project as .zip, .tar.gz, .tar.xz
                               or .tar to download.

Live editing together (`code-ide` P13, `B2333`, `src/code_live.py`): one
shared document per open file, held here, edited by every editor of the file
and by agents, speaking `@codemirror/collab`'s protocol. Each takes
`{project, path, client}`; `client` is the editor's own id.

  POST /api/code/live/join     open the file's live document: its text, version
                               and who else is in it (made from disk the first
                               time). Only the caller's own workstation account.
  POST /api/code/live/push     this editor's changes, built on `version`;
                               `ok: false` when it is behind (pull, rebase, push).
  POST /api/code/live/pull     the changes after `version`, waiting up to
                               `wait_ms`, and the other editors' cursors.
  POST /api/code/live/review   inspect snapshots, discuss this file, or resolve
                               a proposal against the current shared revision.
  POST /api/code/live/save     write the document to disk now.
  POST /api/code/live/leave    this editor closed the file.
  GET  /api/code/live/kept     the project's files with unsaved text kept
                               through a restart (`B2573`).

Each file's local timeline (`code-ide` P37, `B2574`, `src/code_history.py`):

  GET  /api/code/history          the file's versions, newest first.
  GET  /api/code/history/version  one version's text (`id`).

  In a shared project (`B2565`) every editor meets in one document per
  file, keyed by the project; a viewer joins, pulls and leaves, and is
  refused a push or a save. `GET /presence` names the people with a file
  of the project open (`people`).

Review requests between people (`B2566`, `src/code_reviews.py`):
  GET  /api/code/reviews?project=   the requests the caller asked or was asked.
  POST /api/code/reviews            `{project, reviewer, files, note}`.
  POST /api/code/reviews/{id}/answer    `{verdict: approve | changes, text}`.
  POST /api/code/reviews/{id}/withdraw  the asker takes back an open one.

Accept or deny what an agent wrote (`code-ide` P14, `B2334`,
`src/code_pending.py`): each file an agent changed has a base, the text as the
person last accepted it, and the editor shows the difference hunk by hunk.

  GET  /api/code/pending            the pending files with their bases, the
                                    person's own lines ("I'll fix it myself")
                                    and the last denials.
  POST /api/code/pending/base       a file's new base (hunks accepted, the
                                    person's typing folded in), over the base
                                    the editor read (`expect`, its sha256).
  POST /api/code/pending/accept     every hunk of `paths` accepted as it is.
  POST /api/code/pending/deny       a deny with `reason` for `lines`: recorded,
                                    and the message the Code chat sends the
                                    agent that wrote them. The file is unchanged.
  POST /api/code/pending/mine       "I'll fix it myself": `lines` go on the
                                    person's own list; the agent leaves them.
  POST /api/code/pending/mine/clear take entries off that list.

Ctrl+K and watching the agent (`code-ide` P15, `B2335`, `src/code_assist.py`):

  POST /api/code/inline             the new text for the lines the person
                                    picked, from the person's own model (a
                                    paid one counts against their daily
                                    allowance). Nothing is written.
  POST /api/code/pending/inline     the edit joins the pending list over the
                                    file as it was, to accept or deny.

The editor's settings are a preference of the caller's own
(`PUT /api/prefs/code_editor`, held to a shape by `checked_settings` below).

**Refused to the agent's loopback bridge** (`src/tools/system.py`): these
routes write files as the person at the keyboard. The agent writes through its
own file tools, which go through its own approvals.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import posixpath
import re
import shlex
import shutil
import time
import weakref
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from src.auth_helpers import require_user
from src import code_live as LV
from src import code_term_keep as TK
from src.workstation_client import WorkstationError
from workstation import protocol as P

logger = logging.getLogger(__name__)

#: The largest file the editor opens as text. Past this a file is a log or a
#: dump, and the editor says so rather than freeze the tab drawing it.
#: `B2603` (`code-ide` P38): 16 MB, so a 10 MB file opens with room to grow; it
#: was 5 MB. The editor builds a file over `LARGE` (`codeEditor.js`) without
#: the extras it can't afford, and the budget test holds the round trip.
EDITOR_MAX_BYTES = 16_000_000
#: Bytes read to tell text from binary: a NUL here, or bytes that are not
#: UTF-8, and the file is shown as binary.
_SNIFF = 8000
#: How long a project the caller opened is taken as vetted. Opening one asks
#: the workstation twice (its health, then the folder); every request after
#: that would ask again for an answer that does not change from one keypress to
#: the next.
_VETTED_S = 30.0
_vetted: Dict[Tuple[str, str], Tuple[float, str]] = {}
#: When each workstation was last asked who edits which shared project, by a
#: route that names none, and how often one is.
_shares_asked: Dict[str, float] = {}
_SHARES_S = 5.0

#: One save of a file at a time: whether it is still as it was opened is asked
#: of the workstation, and so is the write, and two saves in between each other
#: both passed. Held only while a save uses it.
_save_turns: "weakref.WeakValueDictionary[Tuple[str, str], asyncio.Lock]" = weakref.WeakValueDictionary()


def _save_turn(account: str, full: str) -> asyncio.Lock:
    return _save_turns.setdefault((account, full), asyncio.Lock())

ENTRY_ACTIONS = ("new_file", "new_folder", "rename", "delete")

#: A Ctrl+K edit's writer on the pending list, before the model's name (`B2335`).
INLINE_BY = "inline:"


def inline_name(writer: Any) -> str:
    """How a Ctrl+K writer is named to the person."""
    return f"{str(writer)[len(INLINE_BY):] or 'The model'} (Ctrl+K)"


#: `PUT /api/prefs/code_editor`. Each setting, what it may be, and its default.
SETTING_CHOICES: Dict[str, Tuple[Any, ...]] = {
    # `B2337`: "vscode" is the standard keys plus VS Code's own (Ctrl+L, Ctrl+U…).
    "keymap": ("default", "vscode", "vim", "emacs"),
    "autosave": ("off", "focus", "delay"),
    "whitespace": ("none", "trailing", "all"),
    # `B2335`: work alongside the agent, or watch it work and follow it.
    "follow_mode": ("alongside", "watch"),
    # `B2337`: the editor's font. Each is a stack that ends in the app's own
    # monospace, so a font that isn't installed falls back rather than breaks.
    "font_family": ("default", "jetbrains", "fira", "cascadia", "source", "consolas", "menlo", "system"),
}
SETTING_SWITCHES = ("word_wrap", "minimap", "sticky_scroll", "line_numbers",
                    "indent_with_tabs", "bracket_matching", "close_brackets",
                    "highlight_active_line", "fold_gutter",
                    # `B2336`: Tab completions (they also need a model).
                    "tab_complete",
                    # `B2337`: the file's language server formats it as it saves.
                    "format_on_save",
                    # `B2522`: the terminal keeps a text copy a screen reader can read.
                    "screen_reader",
                    # `B2578`: indent guides and brackets coloured by depth.
                    "indent_guides", "bracket_colours",
                    # `B2579`: one press of the tree opens a preview tab.
                    "preview_tabs",
                    # `code-ide` P39: what the language server draws into the editor,
                    # and the preview before a rename or a refactor is applied.
                    "inlay_hints", "code_lens", "semantic_colours", "lightbulb",
                    "refactor_preview")
SETTING_NUMBERS: Dict[str, Tuple[int, int]] = {
    "font_size": (9, 32),
    "tab_size": (1, 8),
    # `B2336`: how long the typing pauses before a completion is asked for, ms.
    "complete_delay": (150, 3000),
}
DEFAULT_SETTINGS: Dict[str, Any] = {
    "keymap": "default", "autosave": "off", "whitespace": "none",
    "word_wrap": False, "minimap": True, "sticky_scroll": True, "line_numbers": True,
    "indent_with_tabs": False, "bracket_matching": True, "close_brackets": True,
    "highlight_active_line": True, "fold_gutter": True,
    "font_size": 14, "tab_size": 4, "follow_mode": "alongside",
    "tab_complete": True, "complete_model": "", "complete_delay": 400,
    "recent_projects": [],
    "font_family": "default", "editor_theme": "app", "format_on_save": False,
    "screen_reader": False,
    "indent_guides": True, "bracket_colours": True, "preview_tabs": True,
    "inlay_hints": True, "code_lens": True, "semantic_colours": True, "lightbulb": True,
    "refactor_preview": True,
}
#: `B2337`: "app" (the app's own theme), or the name of one of its themes for
#: the editor alone. The names live in `static/js/theme.js`; one the editor
#: doesn't know falls back to "app" there.
_THEME_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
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
        elif key == "complete_model":
            # `B2336`: "endpoint id|model", or empty for the admin's default.
            if not isinstance(raw, str) or len(raw) > 400 or (raw and "|" not in raw):
                raise ValueError("“complete_model” is a model picked from the list, or "
                                 "empty for the default.")
            out[key] = raw
        elif key == "editor_theme":
            if not isinstance(raw, str) or not _THEME_NAME.match(raw):
                raise ValueError("“editor_theme” is “app” or the name of one of the app’s themes.")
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


#: `B2444`: shown at a project's top though `.gitignore` lists them.
_NOTES_SHOWN = frozenset({"AGENTS.md", "notes.md", "LAWS.md", "DEVLOG.md", "IDEAS.md"})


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

    def __init__(self, client, account: str, root: str, *, shared: Optional[Dict[str, Any]] = None,
                 role: str = "owner"):
        self.client = client
        self.account = account
        self.root = root
        # `B2564`: the shared project this is in, and the caller's role on it.
        self.shared = shared
        self.role = role

    def path(self, rel: str) -> str:
        from src.agent_tools.workstation_tools import _sensitive, _sensitive_message
        full = posixpath.join(self.root, rel) if rel else self.root
        if _sensitive(full):
            raise HTTPException(403, "The Code surface does not open this: "
                                     + _sensitive_message(rel or self.root) + ".")
        return full

    def person_write(self, *paths: str):
        """`B2943`: around every change the person makes here (`paths`, full;
        none is the whole project), so an outside agent at work in the project
        is never credited with it (`code_acp.person_write`)."""
        from src import code_acp
        return code_acp.person_write(self.account, self.root, *paths)

    def rel(self, full: str) -> str:
        return "" if full == self.root else posixpath.relpath(full, self.root)

    def landed(self, rel: str, resolved: str) -> None:
        """`code-ide` P19 (`B2433`): refuse a path whose links led it into
        Pantheon's own folders or a private one. The workstation answers with
        the path it resolved, so a symlink in the project that points at
        `~/.local/share/pantheon` is caught here even though its own name is
        harmless."""
        from src.agent_tools.workstation_tools import _sensitive, _sensitive_message
        if resolved and _sensitive(str(resolved)):
            raise HTTPException(403, "The Code surface does not open this: "
                                     + _sensitive_message(str(resolved)) + ".")

    async def real(self, rel: str, full: str) -> str:
        """Where `full` really is in the workstation, following its links,
        and refused by `landed` when that is a folder no project reaches. A
        path not made yet is judged by the nearest folder above it that is
        there, since that is where the write would land."""
        probe = full
        while True:
            try:
                got = await self.client.read(self.account, probe, max_bytes=0)
                resolved = str(got.get("path") or probe)
                break
            except WorkstationError as e:
                if e.code != "not_found":
                    raise _http(e)
            try:
                got = await self.client.list(self.account, probe, max_entries=1)
                resolved = str(got.get("path") or probe)
                break
            except WorkstationError as e:
                if e.code != "not_found":
                    raise _http(e)
            up = posixpath.dirname(probe)
            if probe == self.root or up == probe:
                return full
            probe = up
        if probe != full:
            resolved = posixpath.join(resolved, posixpath.relpath(full, probe))
        self.landed(rel, resolved)
        return resolved


async def _place(request: Request, project: Any, *, read: bool = False) -> _Place:
    """The caller's workstation and the project folder `project` names in it.

    `B2564`: or a shared Code project (`src.code_projects`) the caller may
    open, asked on every request so a share taken back stops at once. An
    editor works in it as their own account; a viewer's request is answered
    through its owner's, and only where `read` says the route changes nothing."""
    from src import code_projects as CPJ
    from src.agent_tools.workstation_tools import vet_workspace
    from src.workstation_access import sync_config, workstation_for
    owner = require_user(request)
    auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
    if not isinstance(project, str) or not project.strip().startswith("/"):
        raise HTTPException(400, "Open a project first: a folder in your workstation, "
                                 "written from /.")
    shared = await asyncio.to_thread(CPJ.opened, owner, project)   # `B1223`
    role, as_who, info = "owner", owner, None
    if shared is not None:
        info, role = shared
        if role is None or not info.get("owner"):
            raise HTTPException(404, CPJ.NOT_YOURS)
        if role == "viewer":
            if not read:
                raise HTTPException(403, CPJ.READ_ONLY)
            as_who = info["owner"]
    try:
        client, account = workstation_for(as_who, auth_manager=auth)
    except WorkstationError as e:
        raise _http(e)
    key = (as_who, project.strip())
    now = time.monotonic()
    hit = _vetted.get(key)
    if hit is not None and now - hit[0] < _VETTED_S:
        return _Place(client, account, hit[1], shared=info, role=role)
    try:
        await sync_config(client)   # `B987`: the admin's `sudo` before any file is read
        root = await vet_workspace(as_who, project)
    except WorkstationError as e:
        raise _http(e)
    if root is None:
        raise HTTPException(404, CPJ.OWN_MACHINE if info is not None else CPJ.NOT_YOURS)
    if len(_vetted) > 1024:
        _vetted.clear()
    _vetted[key] = (now, root)
    return _Place(client, account, root, shared=info, role=role)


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


#: The most a single keystroke batch or paste may carry, as base64.
TERM_WRITE_MAX_B64 = 1_400_000
#: The longest title a terminal tab may carry.
TERM_TITLE_MAX = 80


async def _station(request: Request):
    """The caller's workstation and account, for routes that name no project."""
    from src.workstation_access import sync_shares, workstation_for
    owner = require_user(request)
    auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
    try:
        client, account = workstation_for(owner, auth_manager=auth)
    except WorkstationError as e:
        raise _http(e)
    # A terminal open in a shared project ends when the project is taken back.
    now = time.monotonic()
    if now - _shares_asked.get(client.base, -_SHARES_S) >= _SHARES_S:
        _shares_asked[client.base] = now
        try:
            await sync_shares(client)
        except WorkstationError as e:
            logger.debug("shared projects not checked, the call itself says why: %s", e.message)
    return client, account


def _proc_id(body: Dict[str, Any]) -> str:
    pid = body.get("id")
    if not isinstance(pid, str) or not pid or len(pid) > 64:
        raise HTTPException(400, "“id” names a terminal.")
    return pid


async def _checkpoint_call(place: _Place, fn, *args, **kwargs):
    """Run one of `src.code_checkpoints`' calls in the caller's home."""
    from src import code_checkpoints as C
    from src.agent_tools.workstation_tools import _home_path
    try:
        home = await _home_path(place.client, place.account)
        return await fn(place.client, place.account, home, place.root, *args, **kwargs)
    except WorkstationError as e:
        raise _http(e)
    except C.CheckpointError as e:
        raise HTTPException(e.status, e.message)


def _label(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 120:
        raise HTTPException(400, "“label” is a short line of text.")
    return value



#: The most projects the switcher lists from one folder.
PROJECTS_MAX = 200


async def workstation_projects(client, account: str, roots) -> list:
    """`code-ide` P12 (`B2332`). The folders directly in each of `roots`, in
    the account's own workstation, as the switcher lists them: `{name, path,
    root}`, sorted by name, dotfolders left out; a root that is not there is
    skipped."""
    out, seen = [], set()
    for root in roots:
        try:
            listing = await client.list(account, root)
        except WorkstationError:
            continue
        base = str(listing.get("path") or root)
        dirs = sorted((str(e.get("path") or "") for e in listing.get("entries") or ()
                       if e.get("type") == "dir"), key=str.lower)
        from src.agent_tools.workstation_tools import is_system_folder
        for name in dirs[:PROJECTS_MAX]:
            # `code-ide` P19 (`B2433`): a system folder is not a project.
            if not name or "/" in name or is_system_folder(name):
                continue
            path = posixpath.join(base, name)
            if path not in seen:
                seen.add(path)
                out.append({"name": name, "path": path, "root": base})
    return out

def setup_code_routes() -> APIRouter:
    router = APIRouter(prefix="/api/code", tags=["code"])

    @router.get("/tree")
    async def code_tree(request: Request, project: str = "", path: str = "", all: bool = False):
        """One folder of the project. `code-ide` P12 (`B2332`): a dotfile and
        what `.gitignore` hides are left out unless `all` asks for everything,
        when each comes back marked `hidden` so the tree can draw it dimmed;
        `hidden_count` says how many were left out either way."""
        place = await _place(request, project, read=True)
        full = place.path(_rel(path))
        from src import code_git as GV
        # `code-ide` P25 (`B2439`): the listing and git's word on what it
        # ignores are asked together, not one after the other: a folder opens
        # in the time of the slower of the two, not their sum.
        asked = asyncio.ensure_future(GV.ignored_here(place.client, place.account, full))
        try:
            listing = await place.client.list(place.account, full)
        except WorkstationError as e:
            asked.cancel()
            raise _http(e)
        names = [str(e.get("path") or "") for e in listing.get("entries") or ()]
        try:
            ignored = await asked
        except (WorkstationError, asyncio.CancelledError):
            ignored = set()   # git could not answer: the tree hides only dotfiles
        if not any(n and "/" not in n and not n.startswith(".") for n in names):
            ignored = set()
        entries = []
        hidden = 0
        for e in listing.get("entries") or ():
            name = str(e.get("path") or "")
            if not name or "/" in name:
                continue
            kind = e.get("type") if e.get("type") in P.ENTRY_TYPES else "other"
            out = {"name": name, "type": kind, "size": e.get("size"), "mtime": e.get("mtime")}
            # `B2444`: the agents' rules and notes at the project's top stay in
            # view though `.gitignore` keeps them out of git.
            if name in _NOTES_SHOWN and full.rstrip("/") == place.root.rstrip("/"):
                ignored = ignored - {name}
            if name.startswith(".") or name in ignored:
                hidden += 1
                if not all:
                    continue
                out["hidden"] = True
                out["ignored"] = name in ignored
            entries.append(out)
        entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        return {"project": place.root, "path": place.rel(str(listing.get("path") or full)),
                "entries": entries, "truncated": bool(listing.get("truncated")),
                "hidden_count": hidden, "all": bool(all)}

    @router.get("/projects")
    async def code_projects(request: Request):
        """`code-ide` P12 (`B2332`): the switcher's list. The folders in the
        caller's own projects folders in their own workstation (their mounted
        projects folder, and `~/projects`), each `{name, path}`; never another
        person's, since the workstation and the account are the caller's."""
        from src.agent_tools.workstation_tools import _home_path, project_roots
        from src.workstation_access import sync_config, workstation_for
        owner = require_user(request)
        auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
        try:
            client, account = workstation_for(owner, auth_manager=auth)
            await sync_config(client)
            home = await _home_path(client, account)
            daemon = await client.health()
        except WorkstationError as e:
            raise _http(e)
        roots = project_roots(daemon, account, home)
        # `B2564`: and the shared projects the caller owns or can open.
        from core.database import SessionLocal
        from src import code_projects as CPJ

        def listed():
            db = SessionLocal()
            try:
                return CPJ.mine_and_shared(db, owner)
            finally:
                db.close()

        shared = await asyncio.to_thread(listed)   # `B1223`: off the loop
        # `code-ide` P19 (`B2433`): the folders that hold projects, which the
        # window never opens as one.
        return {"home": home, "roots": roots,
                "projects": await workstation_projects(client, account, roots),
                "shared": shared}

    # ── shared projects (`B2564`, team collaboration plan phase 8) ──────────

    def _share_run(user: str, work):
        from core.database import SessionLocal
        from src.design_access import AccessRefused
        db = SessionLocal()
        try:
            out = work(db)
            db.commit()
            return out
        except AccessRefused as e:
            db.rollback()
            raise HTTPException(e.status, e.sentence)
        finally:
            db.close()

    @router.post("/projects/share")
    async def code_project_share(request: Request):
        """Move one of the caller's own projects into a shared folder, so it
        can be shared with people and groups. Answers `{id, name, path, partly}`."""
        from src import code_projects as CPJ
        from src.design_access import AccessRefused
        owner = require_user(request)
        body = await _json(request)
        auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
        project = body.get("project")
        if not isinstance(project, str) or not project.strip().startswith("/"):
            raise HTTPException(400, "Name the project to share: its folder, written from /.")
        place = await _place(request, project)
        if place.shared is not None:
            raise HTTPException(409, CPJ.ALREADY)
        await _one_project(place)   # its own project, not the home or a holder
        try:
            got = await CPJ.make_shared(owner, project.strip(), auth=auth)
        except AccessRefused as e:
            raise HTTPException(e.status, e.sentence)
        except WorkstationError as e:
            raise _http(e)
        _vetted.clear()
        return got

    @router.get("/projects/{project_id}/shares")
    async def code_project_shares(request: Request, project_id: str):
        from src import code_projects as CPJ
        user = require_user(request)
        return {"shares": _share_run(user, lambda db: CPJ.shares(db, user, project_id))}

    @router.post("/projects/{project_id}/shares")
    async def code_project_share_with(request: Request, project_id: str):
        from src import code_projects as CPJ
        user = require_user(request)
        body = await _json(request)
        shares = _share_run(user, lambda db: CPJ.share(db, user, project_id, body))
        _vetted.clear()
        return {"shares": shares}

    @router.delete("/projects/{project_id}/shares/{share_id}")
    async def code_project_unshare(request: Request, project_id: str, share_id: str):
        from src import code_projects as CPJ
        user = require_user(request)
        _share_run(user, lambda db: CPJ.unshare(db, user, project_id, share_id))
        _vetted.clear()
        return {"shares": _share_run(user, lambda db: CPJ.shares(db, user, project_id))}

    # ── review requests between people (`B2566`, plan phase 8) ─────────────

    def _review_run(work):
        from src.design_access import AccessRefused
        try:
            return work()
        except AccessRefused as e:
            raise HTTPException(e.status, e.sentence)

    @router.get("/reviews")
    async def code_reviews(request: Request, project: str = ""):
        """The review requests in a shared project that the caller asked for
        or was asked, newest first."""
        from src import code_reviews as CR
        user = require_user(request)
        return {"reviews": _review_run(lambda: CR.listed(user, project))}

    @router.post("/reviews")
    async def code_review_ask(request: Request):
        """Ask someone who can open the shared project to review files:
        `{project, reviewer, files, note}`. They hear of it in their inbox."""
        from src import code_reviews as CR
        user = require_user(request)
        body = await _json(request)
        return _review_run(lambda: CR.ask(user, body.get("project"), body))

    @router.post("/reviews/{request_id}/answer")
    async def code_review_answer(request: Request, request_id: str):
        """The reviewer answers: `{verdict: approve | changes, text}`."""
        from src import code_reviews as CR
        user = require_user(request)
        body = await _json(request)
        return _review_run(lambda: CR.answer(user, request_id, body))

    @router.post("/reviews/{request_id}/withdraw")
    async def code_review_withdraw(request: Request, request_id: str):
        from src import code_reviews as CR
        user = require_user(request)
        return _review_run(lambda: CR.withdraw(user, request_id))

    @router.post("/project/notes")
    async def code_project_notes(request: Request):
        """`code-ide` P27 (`B2444`): the project gets its `AGENTS.md` and
        `notes.md` where missing, both listed in its `.gitignore`
        (`src/code_notes.py`). The Code window asks as a project opens. A
        folder that holds projects (home, the projects folder) is refused."""
        from src import code_notes as CN
        body = await _json(request)
        place = await _place(request, body.get("project"))
        await _one_project(place)
        try:
            return await CN.scaffold(place.client, place.account, place.root)
        except WorkstationError as e:
            raise _http(e)
        except CN.NotesError as e:
            raise HTTPException(400, str(e))

    async def _one_project(place):
        """Refuse a folder that holds projects (home, the projects folder)."""
        from src.agent_tools.workstation_tools import _home_path, project_roots
        try:
            home = await _home_path(place.client, place.account)
            daemon = await place.client.health()
        except WorkstationError as e:
            raise _http(e)
        holders = {posixpath.normpath(h) for h in [home, *project_roots(daemon, place.account, home)]}
        if posixpath.normpath(place.root) in holders:
            raise HTTPException(409, "That folder holds your projects; open one of them.")

    @router.get("/project/cleanup")
    async def code_project_cleanup_scan(request: Request, project: str = ""):
        """`code-ide` P29 (`B2447`): what a clean-up would remove. Nothing
        is removed here (`src/code_cleanup.py`)."""
        from src import code_cleanup as CC
        place = await _place(request, project)
        await _one_project(place)
        try:
            return await CC.scan(place.client, place.account, place.root)
        except WorkstationError as e:
            raise _http(e)

    @router.post("/project/cleanup")
    async def code_project_cleanup(request: Request):
        """`code-ide` P29 (`B2447`): remove the folders the person ticked
        and confirmed. `confirm` must be the JSON `true`; each path is removed
        only when a fresh scan still offers it, the rest come back refused."""
        from src import code_cleanup as CC
        body = await _json(request)
        if body.get("confirm") is not True:
            raise HTTPException(400, "Confirm the clean-up first.")
        paths = body.get("paths")
        if not isinstance(paths, list) or not all(isinstance(x, str) for x in paths):
            raise HTTPException(400, "Name the folders to remove.")
        place = await _place(request, body.get("project"))
        await _one_project(place)
        try:
            return await CC.remove(place.client, place.account, place.root, paths)
        except WorkstationError as e:
            raise _http(e)
        except CC.CleanupError as e:
            raise HTTPException(400, str(e))

    @router.post("/project/import")
    async def code_project_import(request: Request, file: UploadFile = File(...),
                                  name: str = Form(""), root: str = Form("")):
        """`B2545`: an archive the person uploads (.zip or a tarball) becomes
        a new project in their projects folder. It is checked and written
        again as a plain tar of safe members here (`src/code_archive.py`
        `repack`), and only that is unpacked in the workstation. Answers the
        new project's path, what came in and what was left out with why."""
        import tempfile
        from src import code_archive as CA
        from src.agent_tools.workstation_tools import _home_path, project_roots, vet_workspace
        from src.workstation_access import sync_config
        owner = require_user(request)
        client, account = await _station(request)
        try:
            await sync_config(client)
            home = await _home_path(client, account)
            daemon = await client.health()
        except WorkstationError as e:
            raise _http(e)
        roots = project_roots(daemon, account, home)
        where = (root or "").strip() or roots[0]
        if where not in roots:
            raise HTTPException(400, "A project is imported into one of your projects folders.")
        with tempfile.TemporaryDirectory(prefix="pantheon-import-") as tmp:
            up = os.path.join(tmp, "upload")
            got = 0
            with open(up, "wb") as fh:
                while True:
                    chunk = await file.read(1 << 20)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > CA.MAX_ARCHIVE_BYTES:
                        raise HTTPException(413, f"The archive is over {CA.MAX_ARCHIVE_BYTES >> 20:,} MB.")
                    fh.write(chunk)
            out = os.path.join(tmp, "safe.tar")
            try:
                with open(out, "wb") as sink:
                    packed = await asyncio.to_thread(CA.repack, up, sink, filename=file.filename or "",
                                                     archive_bytes=got)
                label = (CA.project_name(name) or CA.project_name(packed.top)
                         or CA.project_name(file.filename or "") or "imported-project")
                dest = await CA.import_into(client, account, where, out, name=label)
            except CA.ArchiveError as e:
                raise HTTPException(e.status, e.message)
            except WorkstationError as e:
                raise _http(e)
        try:
            opened = await vet_workspace(owner, dest)
        except WorkstationError as e:
            raise _http(e)
        if opened is None:
            raise HTTPException(500, "The project was unpacked but could not be opened.")
        dest = opened
        return {"project": dest, "name": posixpath.basename(dest), "top": packed.top,
                **packed.summary()}

    @router.get("/project/export")
    async def code_project_export(request: Request, project: str = "", format: str = "zip",
                                  deps: bool = False):
        """`B2545`: the project as one archive to download: `.zip` (the
        default), `.tar.gz`, `.tar.xz` or `.tar`, its folder the archive's top.
        Dependency and cache folders stay out unless `deps` asks for them."""
        import tempfile
        from fastapi.responses import FileResponse
        from starlette.background import BackgroundTask
        from src import code_archive as CA
        from src.agent_tools.workstation_tools import _home_path
        try:
            fmt = CA.export_format(format)
        except CA.ArchiveError as e:
            raise HTTPException(e.status, e.message)
        place = await _place(request, project)
        await _one_project(place)
        tmp = tempfile.mkdtemp(prefix="pantheon-export-")
        # The files on the server have fixed names: the chosen format only
        # names the download, never a path here.
        tgz, out = os.path.join(tmp, "packed.tar.gz"), os.path.join(tmp, "packed.out")
        try:
            home = await _home_path(place.client, place.account)
            with open(tgz, "wb") as sink:
                await CA.export_from(place.client, place.account, home, place.root, sink, deps=bool(deps))
            with open(tgz, "rb") as src, open(out, "wb") as sink:
                await asyncio.to_thread(CA.convert, src, sink, fmt)
        except BaseException as e:
            shutil.rmtree(tmp, ignore_errors=True)
            if isinstance(e, CA.ArchiveError):
                raise HTTPException(e.status, e.message)
            if isinstance(e, WorkstationError):
                raise _http(e)
            raise
        os.unlink(tgz)
        name = posixpath.basename(place.root.rstrip("/")) or "project"
        return FileResponse(out, media_type=CA.media_type(fmt), filename=f"{name}.{fmt}",
                            background=BackgroundTask(shutil.rmtree, tmp, ignore_errors=True))

    @router.post("/from-chat")
    async def code_from_chat(request: Request):
        """A code block from a chat reply, saved into the project that chat's
        turn ran in (`src/code_from_chat.py`) and never into another: the
        project is read from the reply's own turn, not taken from the page.
        A name already taken gets a number (`app-2.py`); nothing is
        overwritten. Answers `{project, path}` for the Code window to open."""
        import routes.session_routes as SR
        from src import code_from_chat as CFC
        body = await _json(request)
        sid, mid, text = body.get("session_id"), body.get("message_id"), body.get("code")
        if not isinstance(sid, str) or not sid or not isinstance(mid, str) or not mid:
            raise HTTPException(400, "Name the chat and the reply the block is from.")
        if not isinstance(text, str):
            raise HTTPException(400, "“code” is the block's text.")
        data = text.encode("utf-8")
        if len(data) > EDITOR_MAX_BYTES:
            raise HTTPException(413, f"The editor saves files up to {EDITOR_MAX_BYTES:,} bytes.")
        require_user(request)
        await asyncio.to_thread(SR._verify_session_owner, request, sid)
        manager = getattr(getattr(request.app, "state", None), "session_manager", None)
        try:
            sess = await asyncio.to_thread(manager.get_session, sid)
            project = CFC.reply_project(getattr(sess, "history", None) or [], mid)
        except (KeyError, LookupError, AttributeError):
            raise HTTPException(404, "That reply is not in this chat any more.")
        if not project:
            raise HTTPException(409, "This reply wasn't written in a project, so it has no "
                                     "project of its own to go to. Pick a workspace for the "
                                     "chat, then ask again.")
        place = await _place(request, project)
        await _one_project(place)
        want = CFC.snippet_path(body.get("file"))
        for n in range(1, 100):
            rel = CFC.numbered(want, n)
            full = place.path(rel)
            await place.real(rel, full)
            if await _current(place, full) is None:
                break
        else:
            raise HTTPException(409, f"{want} and 98 numbered copies are already in the project.")
        try:
            async with place.person_write(full):
                await place.client.write(place.account, full, data, make_dirs=True)
        except WorkstationError as e:
            raise _http(e)
        return {"project": place.root, "path": rel}

    @router.get("/file")
    async def code_file(request: Request, project: str = "", path: str = ""):
        rel = _rel(path)
        if not rel:
            raise HTTPException(400, "Name a file to open.")
        place = await _place(request, project, read=True)
        full = place.path(rel)
        want_bytes = request.query_params.get("as") == "bytes"
        limit = P.MAX_FILE_BYTES if want_bytes else EDITOR_MAX_BYTES
        try:
            got = await place.client.read(place.account, full, max_bytes=limit)
        except WorkstationError as e:
            raise _http(e)
        place.landed(rel, str(got.get("path") or ""))   # `B2433`: a link into Pantheon's own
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
        await place.real(rel, full)   # `B2433`: never through a link into Pantheon's own
        async with _save_turn(place.account, full):
            now = None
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
                async with place.person_write(full):
                    await place.client.write(place.account, full, data, make_dirs=True)
            except WorkstationError as e:
                raise _http(e)
        await _into_timeline(place, full, data, before=now, who=require_user(request))
        return {"path": rel, "size": len(data), "sha256": _sha256(data)}

    async def _into_timeline(place: "_Place", full: str, data: bytes, *, before: Optional[bytes],
                             who: str) -> None:
        """`B2574`: a save goes into the file's local timeline too
        (`src/code_history.py`); a timeline that can't be written never fails
        the save."""
        from src import code_history as H
        from src.agent_tools.workstation_tools import _home_path
        try:
            home = await _home_path(place.client, place.account)
            await H.record(place.client, place.account, home, full, data, kind="save", who=who,
                           before=before)
        except Exception as e:  # noqa: BLE001 — the file is saved; its timeline misses a step
            logger.info("code save: %s not put in its timeline: %s", full, type(e).__name__)

    # ── each file's local timeline (`code-ide` P37, `B2574`, `src/code_history.py`) ──

    async def _history_place(request: Request, project: str, path: str):
        from src.agent_tools.workstation_tools import _home_path
        rel = _rel(path)
        if not rel:
            raise HTTPException(400, "Name the file.")
        place = await _place(request, project, read=True)
        full = place.path(rel)
        await place.real(rel, full)   # `B2433`
        try:
            home = await _home_path(place.client, place.account)
        except WorkstationError as e:
            raise _http(e)
        return place, full, home

    # `code-ide` P32: the Design tab's canvas (`src/code_design.py`). The page
    # the editor holds, its project files put inline, kept for its frame;
    # the frame is served sandboxed and fetches nothing (`core/middleware.py`).
    @router.post("/design/page")
    async def code_design_page(request: Request):
        from src import code_design as CD
        body = await _json(request)
        rel = _rel(body.get("path"))
        html = body.get("html")
        if not rel or not isinstance(html, str):
            raise HTTPException(400, "Name the file and send its page.")
        if len(html) > EDITOR_MAX_BYTES:
            raise HTTPException(413, "That page is too large to draw.")
        place = await _place(request, body.get("project"), read=True)

        async def read(p: str):
            try:
                got = await place.client.read(place.account, place.path(p), max_bytes=CD.REFS_BYTES)
            except (WorkstationError, HTTPException):
                return None
            if got.get("truncated"):
                return None
            place.landed(p, str(got.get("path") or ""))
            return got["data"]

        owner = require_user(request)
        got = await CD.draw(owner, rel, html, read)
        got["tailwind"] = await CD.tailwind(owner, str(body.get("project") or ""), read)
        return got

    @router.post("/design/sketch")
    async def code_design_sketch(request: Request):
        """A screenshot or sketch drafted as markup by the model set in
        Settings → Vision: `{markup, model}`. The Design tab puts it in the
        file at the selection, as an edit the person can undo."""
        from src import code_design as CD
        body = await _json(request)
        if not _rel(body.get("path")):
            raise HTTPException(400, "Name the file the picture is for.")
        await _place(request, body.get("project"), read=True)
        try:
            raw, media = CD.picture(body.get("image"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        try:
            return await asyncio.to_thread(CD.sketch, raw, media, require_user(request))
        except CD.SketchRefused as e:
            raise HTTPException(409, str(e))

    @router.get("/design/page/{token}")
    async def code_design_frame(request: Request, token: str):
        from fastapi.responses import HTMLResponse
        from src import code_design as CD
        page = CD.kept(require_user(request), token)
        if page is None:
            raise HTTPException(404, "That drawing has gone; draw the page again.")
        return HTMLResponse(page, headers={"Cache-Control": "no-store"})

    @router.get("/history")
    async def code_history(request: Request, project: str = "", path: str = ""):
        """The file's local timeline, newest first: when, what wrote it
        (`before`, `save`, `auto`, `agent`) and, for an agent, which."""
        from src import code_history as H
        place, full, home = await _history_place(request, project, path)
        try:
            rows = await H.timeline(place.client, place.account, home, full)
        except WorkstationError as e:
            raise _http(e)
        return {"path": _rel(path), "versions": rows}

    @router.get("/history/version")
    async def code_history_version(request: Request, project: str = "", path: str = "",
                                   id: str = ""):
        """One version's text, to show against the file and put back."""
        from src import code_history as H
        place, full, home = await _history_place(request, project, path)
        try:
            data = await H.version(place.client, place.account, home, full, id)
        except H.HistoryError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(415, "That version isn't text the editor can show.")
        return {"id": id, "text": text.replace("\r\n", "\n").replace("\r", "\n")}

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
        await place.real(rel, full)   # `B2433`: never through a link into Pantheon's own
        q = shlex.quote
        if action == "new_file":
            if await _current(place, full) is not None:
                raise HTTPException(409, f"{rel} is already there.")
            try:
                async with place.person_write(full):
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
            # The taken name is checked before and after, in the one shell:
            # `mv -n` skips a taken name with exit 0 on today's coreutils and
            # moves nothing, and a later look at the source could not tell
            # that from a source that was never a folder (`B2328`, found by
            # CI on the P2 branch, where a rename onto a file answered 200).
            dest, taken = q(place.path(to)), q(f"{body.get('to')} is already there.")
            command = (f"if [ -e {dest} ] || [ -L {dest} ]; then echo {taken} >&2; exit 1; fi; "
                       f"mv -n -T -- {q(full)} {dest} || exit 1; "
                       f"if [ -e {q(full)} ] || [ -L {q(full)} ]; then echo {taken} >&2; exit 1; fi")
        else:
            command = f"rm -rf -- {q(full)}"
        changed = [full] + ([place.path(to)] if action == "rename" else [])
        try:
            async with place.person_write(*changed):
                done = await place.client.exec(place.account, command, cwd=place.root, timeout_s=60)
        except WorkstationError as e:
            raise _http(e)
        if done.get("exit_code") != 0:
            said = (done.get("stderr") or "").strip().splitlines()
            raise HTTPException(409, said[-1] if said else "The workstation refused that.")
        if action == "rename":
            return {"path": _rel(body.get("to")), "from": rel}
        return {"path": rel, "action": action}

    @router.post("/search")
    async def code_search(request: Request):
        body = await _json(request)
        place = await _place(request, body.get("project"), read=True)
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
        place = await _place(request, body.get("project"), read=True)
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

    # ── terminals (`code-ide` P3, `B2322`) ───────────────────────────────────

    @router.post("/term/open")
    async def code_term_open(request: Request):
        body = await _json(request)
        place = await _place(request, body.get("project"))
        title = body.get("title")
        if title is None:
            title = "Terminal"
        if not isinstance(title, str) or not title.strip() or len(title) > TERM_TITLE_MAX:
            raise HTTPException(400, f"A terminal's title is text, up to {TERM_TITLE_MAX} "
                                     "characters.")
        rel = _rel(body.get("path"))
        revive = body.get("revive")
        back = None
        if revive is not None:
            # `B2575`: a terminal a workstation restart ended, opened again in
            # its own folder when that is still in this project.
            back = await asyncio.to_thread(TK.take, place.account, revive)
            if back is None:
                raise HTTPException(404, "That terminal is no longer kept.")
            cwd = back["cwd"]
            if cwd == place.root or cwd.startswith(place.root.rstrip("/") + "/"):
                rel = _rel(place.rel(cwd))
        # `B2433`: the terminal starts in the project, never through a link
        # into Pantheon's own folders.
        ask: Dict[str, Any] = {"kind": "pty", "cwd": await place.real(rel, place.path(rel)),
                               "title": title.strip()}
        for k in ("cols", "rows"):
            if k in body:
                ask[k] = body[k]
        try:
            proc = await place.client.proc("proc_open", place.account, ask)
        except WorkstationError as e:
            raise _http(e)
        if isinstance(proc, dict):
            await asyncio.to_thread(TK.opened, place.account,
                                    getattr(place.client, "daemon_run", None), proc)
        return proc

    @router.get("/term/list")
    async def code_term_list(request: Request):
        from src.code_dap import TITLE_PREFIX as DAP_PREFIX
        from src.code_lsp import TITLE_PREFIX
        client, account = await _station(request)
        try:
            got = await client.proc("proc_list", account, {})
        except WorkstationError as e:
            raise _http(e)
        # A language server or a debug adapter is a process of the account's
        # too, but not a terminal: each has its own panel and no tab. A program
        # a debugger runs in a terminal (`runInTerminal`) is a tab.
        if isinstance(got, dict) and isinstance(got.get("procs"), list):
            got = {**got, "procs": [p for p in got["procs"] if not str(
                (p or {}).get("title") or "").startswith((TITLE_PREFIX, DAP_PREFIX))]}
            # `B2575`: every terminal is kept from now on, and the ones a
            # workstation restart ended are offered back.
            run = getattr(client, "daemon_run", None)
            procs = got["procs"]
            await asyncio.to_thread(TK.seen, account, run, procs)
            back = await asyncio.to_thread(TK.revivable, account, run,
                                           [str((p or {}).get("id")) for p in procs])
            got = {**got, "revive": back}
        return got

    @router.post("/term/read")
    async def code_term_read(request: Request):
        body = await _json(request)
        ask: Dict[str, Any] = {"id": _proc_id(body)}
        for k in ("since", "wait_ms", "stream", "max_bytes"):
            if k in body:
                ask[k] = body[k]
        client, account = await _station(request)
        try:
            got = await client.proc("proc_read", account, ask)
        except WorkstationError as e:
            raise _http(e)
        if isinstance(got, dict) and ask.get("stream", "out") == "out":
            TK.output(account, ask["id"], got)   # `B2575`: the tail a restart keeps
        return got

    @router.post("/term/write")
    async def code_term_write(request: Request):
        body = await _json(request)
        ask = {"id": _proc_id(body), "data_b64": body.get("data_b64")}
        if not isinstance(ask["data_b64"], str) or len(ask["data_b64"]) > TERM_WRITE_MAX_B64:
            raise HTTPException(400, "“data_b64” is the bytes to type, in base64, up to "
                                     "about a megabyte at a time.")
        client, account = await _station(request)
        try:
            return await client.proc("proc_write", account, ask)
        except WorkstationError as e:
            raise _http(e)

    @router.post("/term/resize")
    async def code_term_resize(request: Request):
        body = await _json(request)
        ask = {"id": _proc_id(body), "cols": body.get("cols"), "rows": body.get("rows")}
        client, account = await _station(request)
        try:
            return await client.proc("proc_resize", account, ask)
        except WorkstationError as e:
            raise _http(e)

    @router.post("/term/close")
    async def code_term_close(request: Request):
        body = await _json(request)
        ask = {"id": _proc_id(body)}
        client, account = await _station(request)
        try:
            got = await client.proc("proc_close", account, ask)
        except WorkstationError as e:
            raise _http(e)
        await asyncio.to_thread(TK.closed, account, ask["id"])   # `B2575`: nothing to bring back
        return got

    @router.get("/checkpoints")
    async def code_checkpoints(request: Request, project: str = "", session: str = "",
                               limit: int = 100):
        from src import code_checkpoints as C
        place = await _place(request, project)
        from src import code_presence as CP
        rows = await _checkpoint_call(place, C.list_checkpoints, session=session or None,
                                      limit=max(1, min(int(limit), C.LIST_MAX)))
        # `code-ide` P11 (`B2331`): each checkpoint names the agent whose tool made it.
        rows = await asyncio.to_thread(CP.named_rows, require_user(request), rows)
        return {"project": place.root, "checkpoints": rows}

    @router.post("/checkpoints")
    async def code_checkpoint_now(request: Request):
        from src import code_checkpoints as C
        body = await _json(request)
        place = await _place(request, body.get("project"))
        message = body.get("message")
        if message is not None and (isinstance(message, bool) or not isinstance(message, int)
                                    or not 1 <= message <= 1_000_000):
            raise HTTPException(400, "“message” is the chat's message number, counted from 1.")
        session = _label(body.get("session"))
        if message is not None and not session:
            raise HTTPException(400, "A message's checkpoint names its chat (“session”).")
        # A message's mark is recorded even when no file changed: a revert to
        # that message goes back to it.
        made = await _checkpoint_call(place, C.checkpoint,
                                      when="message" if message is not None else "manual",
                                      session=session, message=message or "",
                                      tool=_label(body.get("label")) or (
                                          "before message" if message else "saved by you"),
                                      force=message is not None)
        return {"checkpoint": made, "unchanged": made is None}

    @router.post("/checkpoints/diff")
    async def code_checkpoint_diff(request: Request):
        from src import code_checkpoints as C
        body = await _json(request)
        from src import code_presence as CP
        place = await _place(request, body.get("project"))
        got = await _checkpoint_call(place, C.diff, body.get("base"), body.get("head"),
                                     names_only=body.get("names_only") is True)
        if got.get("files") and body.get("names_only") is not True:
            # `code-ide` P11 (`B2331`): who wrote each file, in words.
            got["files"] = await asyncio.to_thread(CP.named_authors, require_user(request), got["files"])
        return got

    @router.post("/checkpoints/restore")
    async def code_checkpoint_restore(request: Request):
        from src import code_checkpoints as C
        body = await _json(request)
        place = await _place(request, body.get("project"))
        paths = body.get("paths")
        if paths is not None:
            if not isinstance(paths, list) or not paths or len(paths) > 500:
                raise HTTPException(400, "“paths” lists files from the project's folder.")
            paths = [_rel(p) for p in paths]
            for rel in paths:
                place.path(rel)   # a private folder is refused here, as everywhere
        # `code-ide` P24 (`B2438`): the project's other chats open in the Code
        # window, whose work an undo here leaves alone.
        keep = body.get("keep_sessions")
        if keep is not None:
            if (not isinstance(keep, list) or len(keep) > 32
                    or not all(isinstance(k, str) and 0 < len(k) <= 120 for k in keep)):
                raise HTTPException(400, "“keep_sessions” lists the project's other chats.")
            if paths is not None:
                raise HTTPException(400, "Name the files, or the chats whose files stay, not both.")
        # What a goal at work in the project wrote stays too: an undo in the
        # Code chat is that chat's, not the goal's.
        if paths is None:
            owner = require_user(request)
            session = _label(body.get("session"))

            def kept():
                from core.database import SessionLocal
                from src.apollo import code_project as CP
                db = SessionLocal()
                try:
                    return CP.keep_for_undo(db, owner, place.root, session, keep)
                finally:
                    db.close()
            keep = await asyncio.to_thread(kept)
        async with place.person_write(*[place.path(p) for p in paths or []]):
            return await _checkpoint_call(place, C.restore, body.get("to"),
                                          session=_label(body.get("session")), paths=paths,
                                          revert_message=body.get("revert_message"),
                                          keep_sessions=keep or None)

    @router.get("/commands")
    async def code_commands(request: Request, project: str = ""):
        from src import code_commands as K
        place = await _place(request, project)
        try:
            listed = await K.commands_for(require_user(request), place.root)
        except WorkstationError as e:
            raise _http(e)
        return {"commands": [c.listed() for c in listed]}

    @router.post("/commands/expand")
    async def code_command_expand(request: Request):
        from src import code_commands as K
        body = await _json(request)
        place = await _place(request, body.get("project"))
        arguments = body.get("arguments") or ""
        if not isinstance(arguments, str) or len(arguments) > 20_000:
            raise HTTPException(400, "“arguments” is the text after the command's name.")
        try:
            return await K.expand(require_user(request), place.root, body.get("name"), arguments)
        except K.CommandError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    @router.get("/agents")
    async def code_agents_list(request: Request, project: str = ""):
        from src import code_agents as A
        from src.agent_tools.workstation_tools import _home_path
        place = await _place(request, project)
        try:
            home = await _home_path(place.client, place.account)
            listed = await A.read_agents(place.client, place.account, home, place.root)
        except WorkstationError as e:
            raise _http(e)
        # `code-ide` P11 (`B2331`): the person's saved agents and the leads of
        # their open Apollo goals, picked as the project's own are.
        from core.database import SessionLocal
        from src import code_children as K

        def _roster():
            db = SessionLocal()
            try:
                return K.roster(db, require_user(request))
            finally:
                db.close()
        team = await asyncio.to_thread(_roster)
        return {"agents": [a.listed() for a in listed], "saved": team["saved"], "leads": team["leads"]}

    # ── who's working where, goals bound to a project (`code-ide` P11, `B2331`) ──

    @router.get("/presence")
    async def code_presence(request: Request, project: str = ""):
        from core.database import SessionLocal
        from src import code_acp as ACP
        from src import code_checkpoints as C
        from src import code_presence as CP
        place = await _place(request, project, read=True)
        owner = require_user(request)
        writes = await _checkpoint_call(place, C.recent_writes, seconds=C.RECENT_MAX_S)
        acp = ACP.sessions(place.account, place.root)

        def _strip():
            db = SessionLocal()
            try:
                return CP.strip(db, owner, place.root, writes=writes, acp=acp, now=time.time())
            finally:
                db.close()
        # `B2565`: the people with a file of it open, beside the agents.
        room = f"project:{place.shared['id']}" if place.shared is not None else place.account
        people = [{**p, "you": p["name"] == owner} for p in LV.people_in(room, place.root)]
        return {"project": place.root, **(await asyncio.to_thread(_strip)), "people": people}

    @router.get("/focus")
    async def code_focus_latest(request: Request, since: int = 0):
        """`code-ide` P19 (`B2433`): the project an agent of the caller's is
        working in now, newer than `since`, or null. The Code window opens it
        when no project is open and offers to switch when another one is."""
        from src import code_focus as CF
        owner = require_user(request)
        return {"focus": CF.latest(owner, since=max(0, int(since or 0)))}

    @router.get("/goals")
    async def code_goals(request: Request, project: str = ""):
        """The person's goals bound to this project, and their open goals that
        could be: what the Code window's "Bind a goal" lists."""
        from sqlalchemy import or_
        from core.database import ApolloTask, SessionLocal
        from src import code_children as K
        place = await _place(request, project)
        owner = require_user(request)

        def _read():
            db = SessionLocal()
            try:
                bound = K.bound_goals(db, owner, place.root)
                taken = {g["goal"] for g in bound}
                open_ = (db.query(ApolloTask)
                         .filter(ApolloTask.owner == owner, ApolloTask.parent_id.is_(None),
                                 ApolloTask.state != "done",
                                 or_(ApolloTask.kind.is_(None), ApolloTask.kind != K.KIND))
                         .order_by(ApolloTask.updated_at.desc()).limit(50).all())
                return {"bound": bound,
                        "open": [{"goal": t.id, "title": t.title, "state": t.state}
                                 for t in open_ if t.id not in taken]}
            finally:
                db.close()
        return {"project": place.root, **(await asyncio.to_thread(_read))}

    async def _goal_call(request: Request, fn_name: str):
        from core.database import SessionLocal
        from src import code_children as K
        body = await _json(request)
        owner = require_user(request)
        place = await _place(request, body.get("project")) if fn_name == "bind_goal" else None

        def _do():
            db = SessionLocal()
            try:
                if place is not None:
                    got = K.bind_goal(db, owner, body.get("goal"), place.root)
                else:
                    got = {"unbound": K.unbind_goal(db, owner, body.get("goal"))}
                db.commit()
                return got
            except K.ChildRefused:
                db.rollback()
                raise
            finally:
                db.close()
        try:
            return await asyncio.to_thread(_do)
        except K.ChildRefused as refused:
            raise HTTPException(refused.status, refused.sentence)

    @router.post("/goals/bind")
    async def code_goal_bind(request: Request):
        return await _goal_call(request, "bind_goal")

    @router.post("/goals/unbind")
    async def code_goal_unbind(request: Request):
        return await _goal_call(request, "unbind_goal")

    # ── Source Control (`code-ide` P5) ─────────────────────────────────────

    async def _repo(request: Request, project: Any, *, read: bool = False):
        from src import code_git as GV
        place = await _place(request, project, read=read)
        try:
            repo = await GV.open_repo(place.client, place.account, place.root)
        except WorkstationError as e:
            raise _http(e)
        return place, repo

    async def _git_call(fn, *args, **kwargs):
        from src import code_git as GV
        try:
            return await fn(*args, **kwargs)
        except GV.GitViewError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    def _need(repo):
        if repo is None:
            raise HTTPException(409, "This project is not in a git repository.")
        return repo

    @router.get("/git/status")
    async def code_git_status(request: Request, project: str = ""):
        from src import code_git as GV
        _place_, repo = await _repo(request, project, read=True)
        if repo is None:
            return {"repo": False, "files": []}
        return await _git_call(GV.status, repo)

    @router.get("/git/base")
    async def code_git_base(request: Request, project: str = "", path: str = ""):
        from src import code_git as GV
        place, repo = await _repo(request, project, read=True)
        rel = _rel(path)
        place.path(rel)
        if repo is None or not rel:
            return {"path": rel, "base": None}
        return {"path": rel, "base": await _git_call(GV.base_text, repo, rel)}

    @router.get("/git/hunks")
    async def code_git_hunks(request: Request, project: str = "", path: str = ""):
        from src import code_git as GV
        place, repo = await _repo(request, project)
        rel = _rel(path)
        place.path(rel)
        return await _git_call(GV.hunks, _need(repo), rel)

    @router.post("/git/hunk")
    async def code_git_hunk(request: Request):
        from src import code_git as GV
        body = await _json(request)
        place, repo = await _repo(request, body.get("project"))
        rel = _rel(body.get("path"))
        place.path(rel)
        hunk_id = body.get("id")
        if not isinstance(hunk_id, str) or not hunk_id.isalnum() or len(hunk_id) > 64:
            raise HTTPException(400, "“id” names a hunk as the view listed it.")
        async with place.person_write(place.path(rel)):   # a discard changes the file
            return await _git_call(GV.apply_hunk, _need(repo), rel, hunk_id, str(body.get("op") or ""))

    @router.post("/git/files")
    async def code_git_files(request: Request):
        from src import code_git as GV
        body = await _json(request)
        place, repo = await _repo(request, body.get("project"))
        paths = body.get("paths")
        if not isinstance(paths, list) or not paths or len(paths) > 2000:
            raise HTTPException(400, "“paths” is a list of files in the project.")
        rels = []
        for p in paths:
            rel = _rel(p)
            if not rel:
                raise HTTPException(400, "Name a file, not the project folder.")
            place.path(rel)
            rels.append(rel)
        async with place.person_write(*[place.path(rel) for rel in rels]):
            return await _git_call(GV.file_op, _need(repo), rels, str(body.get("op") or ""))

    @router.get("/git/blame")
    async def code_git_blame(request: Request, project: str = "", path: str = ""):
        from src import code_git as GV
        place, repo = await _repo(request, project, read=True)
        rel = _rel(path)
        place.path(rel)
        return await _git_call(GV.blame, _need(repo), rel)

    @router.post("/git/commit")
    async def code_git_commit(request: Request):
        from src import code_git as GV
        body = await _json(request)
        _place_, repo = await _repo(request, body.get("project"))
        message = body.get("message")
        if not isinstance(message, str):
            raise HTTPException(400, "“message” is the commit's message.")
        return await _git_call(GV.commit, _need(repo), require_user(request), message,
                               amend=body.get("amend") is True)

    @router.get("/git/worktrees")
    async def code_git_worktrees(request: Request, project: str = ""):
        from src import code_git as GV
        _place_, repo = await _repo(request, project)
        if repo is None:
            return {"worktrees": []}
        return await _git_call(GV.worktrees, repo)

    @router.post("/git/worktree")
    async def code_git_worktree(request: Request):
        from src import code_git as GV
        from src.agent_tools.workstation_tools import _sensitive, vet_workspace
        body = await _json(request)
        _place_, repo = await _repo(request, body.get("project"))
        repo = _need(repo)
        op = str(body.get("op") or "")
        folder = body.get("folder")
        if not isinstance(folder, str) or not folder.strip().startswith("/"):
            raise HTTPException(400, "“folder” is the worktree's folder, written from /.")
        folder = posixpath.normpath(folder.strip())
        owner = require_user(request)
        try:
            if op == "add":
                # A new folder: its parent is one of the person's own, and
                # its name a plain one (`B1647`: never another person's).
                parent = await vet_workspace(owner, posixpath.dirname(folder))
                name = posixpath.basename(folder)
                if parent is None or not name or name.startswith((".", "-")):
                    raise HTTPException(404, "A worktree goes in a folder of yours in your "
                                             "workstation, under a plain name.")
                folder = posixpath.join(parent, name)
            else:
                vetted = await vet_workspace(owner, folder)
                if vetted is None:
                    raise HTTPException(404, "That worktree is not in a folder of yours.")
                folder = vetted
        except WorkstationError as e:
            raise _http(e)
        if _sensitive(folder):
            raise HTTPException(403, "A worktree does not go in a private folder like .ssh.")
        branch = body.get("branch")
        if branch is not None and not isinstance(branch, str):
            raise HTTPException(400, "“branch” is a branch's name.")
        return await _git_call(GV.worktree, repo, op, folder, branch or None,
                               create=body.get("create") is True)

    # ── language packs and new projects (`code-ide` P34, `B2643`) ─────────

    async def _home_station(request: Request):
        """The caller's own workstation, account and home: a pack or a new
        project needs no project open."""
        from src.agent_tools.workstation_tools import _home_path
        from src.workstation_access import sync_config, workstation_for
        owner = require_user(request)
        auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
        try:
            client, account = workstation_for(owner, auth_manager=auth)
            await sync_config(client)
            return client, account, await _home_path(client, account)
        except WorkstationError as e:
            raise _http(e)

    async def _packs_call(fn, *args, **kwargs):
        from src import code_packs as PK
        try:
            return await fn(*args, **kwargs)
        except PK.PackError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    @router.get("/packs")
    async def code_packs(request: Request):
        from src import code_packs as PK
        client, account, _home = await _home_station(request)
        return await _packs_call(PK.status, client, account)

    @router.post("/packs/install")
    async def code_packs_install(request: Request):
        from src import code_packs as PK
        body = await _json(request)
        client, account, home = await _home_station(request)
        kind = "remove" if body.get("remove") is True else "install"
        return await _packs_call(PK.run, client, account, home, body.get("pack"), kind)

    @router.post("/packs/stop")
    async def code_packs_stop(request: Request):
        from src import code_packs as PK
        body = await _json(request)
        client, account, _home = await _home_station(request)
        return {"stopped": await _packs_call(PK.stop, client, account, body.get("pack"))}

    @router.post("/packs/new")
    async def code_packs_new(request: Request):
        from src import code_packs as PK
        body = await _json(request)
        client, account, home = await _home_station(request)
        return await _packs_call(PK.create, client, account, home, body.get("template"),
                                 body.get("name"))

    # ── language servers (`code-ide` P6, `B2325`) ──────────────────────────

    async def _lsp_call(fn, *args, **kwargs):
        from src import code_lsp as L
        try:
            return await fn(*args, **kwargs)
        except L.LspError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    def _lsp_text(body: Dict[str, Any], required: bool) -> Optional[str]:
        from src import code_lsp as L
        text = body.get("text")
        if text is None and not required:
            return None
        if not isinstance(text, str) or len(text) > L.DOC_MAX:
            raise HTTPException(400, f"“text” is the file's text, up to {L.DOC_MAX:,} characters.")
        return text

    def _lsp_pos(value: Any, name: str = "position") -> Optional[Dict[str, int]]:
        if value is None:
            return None
        if (not isinstance(value, dict) or not all(
                isinstance(value.get(k), int) and not isinstance(value.get(k), bool)
                and 0 <= value[k] <= 10_000_000 for k in ("line", "character"))):
            raise HTTPException(400, f"“{name}” is {{line, character}}, counted from 0.")
        return {"line": value["line"], "character": value["character"]}

    def _lsp_range(value: Any) -> Optional[Dict[str, Any]]:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise HTTPException(400, "“range” is {start, end}.")
        return {"start": _lsp_pos(value.get("start"), "range.start"),
                "end": _lsp_pos(value.get("end"), "range.end")}

    @router.get("/lsp/servers")
    async def code_lsp_servers(request: Request, project: str = ""):
        from src import code_lsp as L
        place = await _place(request, project)
        return {"servers": await _lsp_call(L.servers, place.client, place.account, place.root)}

    @router.post("/lsp/sync")
    async def code_lsp_sync(request: Request):
        from src import code_lsp as L
        body = await _json(request)
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file.")
        place = await _place(request, body.get("project"))
        place.path(rel)
        return await _lsp_call(L.sync_editor, place.client, place.account, place.root, rel,
                               _lsp_text(body, True))

    @router.post("/lsp/closed")
    async def code_lsp_closed(request: Request):
        from src import code_lsp as L
        body = await _json(request)
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file.")
        place = await _place(request, body.get("project"))
        full = place.path(rel)
        now = await _current(place, full)
        disk = None
        if now is not None and len(now) <= L.DOC_MAX and _is_text(now):
            disk = now.decode("utf-8")
        await _lsp_call(L.closed_in_editor, place.client, place.account, place.root, rel,
                        disk_text=disk)
        return {"ok": True}

    @router.post("/lsp/saved")
    async def code_lsp_saved(request: Request):
        from src import code_lsp as L
        body = await _json(request)
        rel = _rel(body.get("path"))
        place = await _place(request, body.get("project"))
        place.path(rel)
        await _lsp_call(L.saved_in_editor, place.client, place.account, place.root, rel)
        return {"ok": True}

    @router.post("/lsp/request")
    async def code_lsp_request(request: Request):
        from src import code_lsp as L
        body = await _json(request)
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file.")
        action = body.get("action")
        if action not in L.ACTIONS:
            raise HTTPException(400, f"“action” is one of {', '.join(L.ACTIONS)}.")
        new_name = body.get("new_name") or ""
        query = body.get("query") or ""
        if not isinstance(new_name, str) or not isinstance(query, str) or len(query) > 200:
            raise HTTPException(400, "“new_name” and “query” are short text.")
        place = await _place(request, body.get("project"))
        place.path(rel)
        return await _lsp_call(L.ask, place.client, place.account, place.root, rel, action,
                               text=_lsp_text(body, False), position=_lsp_pos(body.get("position")),
                               new_name=new_name, query=query, range_=_lsp_range(body.get("range")))

    @router.get("/lsp/problems")
    async def code_lsp_problems(request: Request, project: str = "", since: int = 0,
                                wait_ms: int = 0):
        from src import code_lsp as L
        place = await _place(request, project)
        wait = max(0, min(int(wait_ms), 25_000)) / 1000
        return await L.problems(place.account, place.root, since=max(0, int(since)), wait_s=wait)

    @router.post("/lsp/apply")
    async def code_lsp_apply(request: Request):
        """A WorkspaceEdit's files written as the person: each file read, its
        edits applied, written back — all or none checked first, and a
        checkpoint recorded before, so the change is one restore away."""
        from src import code_checkpoints as C
        from src import code_lsp as L
        body = await _json(request)
        files = body.get("files")
        if (not isinstance(files, dict) or not files or len(files) > 500
                or not all(isinstance(v, list) and len(v) <= 5000 for v in files.values())):
            raise HTTPException(400, "“files” maps up to 500 files to their edits.")
        place = await _place(request, body.get("project"))
        planned = []
        for raw, edits in files.items():
            rel = _rel(raw)
            if not rel:
                raise HTTPException(400, "An edit names a file.")
            full = place.path(rel)
            now = await _current(place, full)
            if now is None or not _is_text(now) or len(now) > EDITOR_MAX_BYTES:
                raise HTTPException(409, f"{rel} is not a text file Pantheon can change.")
            try:
                text = L.apply_edits(now.decode("utf-8"), edits)
            except L.LspError as e:
                raise HTTPException(e.status, e.message)
            except (TypeError, ValueError, AttributeError):
                raise HTTPException(400, f"The edits for {rel} are not text edits.")
            planned.append((rel, full, text))
        before = await _checkpoint_call(place, C.checkpoint, when="tool",
                                        tool=_label(body.get("label")) or "language server edit")
        try:
            async with place.person_write(*[full for _, full, _ in planned]):
                for _, full, text in planned:
                    await place.client.write(place.account, full, text.encode("utf-8"), make_dirs=False)
        except WorkstationError as e:
            raise _http(e)
        return {"changed": [r for r, _, _ in planned], "checkpoint": before}

    @router.post("/lsp/restart")
    async def code_lsp_restart(request: Request):
        from src import code_lsp as L
        body = await _json(request)
        server = body.get("server")
        place_project = body.get("project")
        if server is None:
            # `B2442`: none named is every server running in the project.
            place = await _place(request, place_project)
            return {"stopped": await L.restart_all(place.client, place.account, place.root)}
        if server not in {s.id for s in L.SERVERS}:
            raise HTTPException(400, "“server” names one of Pantheon's language servers.")
        place = await _place(request, place_project)
        stopped = await L.restart(place.client, place.account, place.root, server)
        return {"stopped": stopped}

    # ── debugging, tasks (`code-ide` P7, `B2327`) ──────────────────────────

    async def _dap_call(fn, *args, **kwargs):
        from src import code_dap as D
        try:
            return await fn(*args, **kwargs)
        except D.DapError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    def _dap_session_id(value: Any) -> str:
        if not isinstance(value, str) or not value or len(value) > 64:
            raise HTTPException(400, "“session” names one of your debug sessions.")
        return value

    def _dap_line(value: Any, name: str = "line") -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10_000_000:
            raise HTTPException(400, f"“{name}” counts from 1.")
        return value

    @router.get("/dap/adapters")
    async def code_dap_adapters(request: Request, project: str = ""):
        from src import code_dap as D
        place = await _place(request, project)
        return {"adapters": await _dap_call(D.adapters, place.client, place.account, place.root)}

    @router.get("/dap/configs")
    async def code_dap_configs(request: Request, project: str = ""):
        from src import code_dap as D
        place = await _place(request, project)
        return await _dap_call(D.configs, place.client, place.account, place.root)

    @router.get("/dap/tasks")
    async def code_dap_tasks(request: Request, project: str = ""):
        from src import code_dap as D
        place = await _place(request, project)
        return await _dap_call(D.tasks, place.client, place.account, place.root)

    @router.get("/dap/breakpoints")
    async def code_dap_breakpoints(request: Request, project: str = ""):
        from src import code_dap as D
        place = await _place(request, project)
        return {"files": D.breakpoints_state(place.account, place.root)}

    @router.post("/dap/breakpoints")
    async def code_dap_set_breakpoints(request: Request):
        from src import code_dap as D
        body = await _json(request)
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file.")
        place = await _place(request, body.get("project"))
        place.path(rel)
        return await _dap_call(D.set_breakpoints, place.account, place.root, rel,
                               body.get("breakpoints"))

    @router.post("/dap/start")
    async def code_dap_start(request: Request):
        from src import code_dap as D
        body = await _json(request)
        config = body.get("config")
        if not isinstance(config, dict) or len(json.dumps(config)) > 100_000:
            raise HTTPException(400, "“config” is a launch configuration.")
        rel = _rel(body.get("file"))
        line = body.get("line") or 0
        if line:
            _dap_line(line)
        process = body.get("process")
        if process is not None and (isinstance(process, bool) or not isinstance(process, int)
                                    or process <= 0):
            raise HTTPException(400, "“process” is a process id.")
        place = await _place(request, body.get("project"))
        if rel:
            place.path(rel)
        from src.agent_tools.workstation_tools import _home_path
        home = await _dap_call(_home_path, place.client, place.account)
        s = await _dap_call(D.start, place.client, place.account, place.root, config,
                            rel_file=rel, line=line, home=home,
                            process=str(process) if process else "", by="person")
        return {"session": s.describe()}

    @router.get("/dap/sessions")
    async def code_dap_sessions(request: Request, project: str = ""):
        from src import code_dap as D
        if project:
            place = await _place(request, project)
            return {"sessions": D.sessions(place.account, place.root)}
        _, account = await _station(request)
        return {"sessions": D.sessions(account)}

    @router.post("/dap/request")
    async def code_dap_request(request: Request):
        from src import code_dap as D
        body = await _json(request)
        sid = _dap_session_id(body.get("session"))
        command = body.get("command")
        if not isinstance(command, str):
            raise HTTPException(400, "“command” is a debug request's name.")
        _, account = await _station(request)
        return {"body": await _dap_call(D.ask, account, sid, command, body.get("arguments"))}

    @router.get("/dap/poll")
    async def code_dap_poll(request: Request, session: str = "", since: int = 0, seq: int = -1,
                            wait_ms: int = 0):
        from src import code_dap as D
        sid = _dap_session_id(session)
        _, account = await _station(request)
        wait = max(0, min(int(wait_ms), 25_000)) / 1000
        return await _dap_call(D.poll, account, sid, since=max(0, int(since)), seq=int(seq),
                               wait_s=wait)

    @router.post("/dap/run_to")
    async def code_dap_run_to(request: Request):
        from src import code_dap as D
        body = await _json(request)
        sid = _dap_session_id(body.get("session"))
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file.")
        line = _dap_line(body.get("line"))
        _, account = await _station(request)
        await _dap_call(D.run_to, account, sid, rel, line)
        return {"ok": True}

    @router.post("/dap/stop")
    async def code_dap_stop(request: Request):
        from src import code_dap as D
        body = await _json(request)
        sid = _dap_session_id(body.get("session"))
        _, account = await _station(request)
        await _dap_call(D.stop, account, sid)
        return {"ok": True}

    @router.get("/dap/processes")
    async def code_dap_processes(request: Request):
        """The person's own processes in the workstation, for attaching to one."""
        from src import code_dap as D
        client, account = await _station(request)
        return {"processes": await _dap_call(D.processes, client, account)}

    # ── the test explorer (`code-ide` P7, `B2327`) ──────────────────────────

    async def _tests_call(fn, *args, **kwargs):
        from src import code_tests as T
        try:
            return await fn(*args, **kwargs)
        except T.TestsError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    # ── `code-ide` P9 (`B2329`): outside agents ──────────────────────────

    async def _acp_call(fn, *args, **kwargs):
        from src import code_acp as A
        try:
            return await fn(*args, **kwargs)
        except A.AcpError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    def _acp_session_id(value: Any) -> str:
        if not isinstance(value, str) or not value or len(value) > 64:
            raise HTTPException(400, "“session” names one of your outside agents.")
        return value

    @router.get("/acp/agents")
    async def code_acp_agents(request: Request, project: str = ""):
        """The outside agents, and which the person's workstation has."""
        from src import code_acp as A
        place = await _place(request, project)
        return {"agents": await _acp_call(A.agents, place.client, place.account, place.root),
                "sessions": A.sessions(place.account, place.root)}

    @router.post("/acp/start")
    async def code_acp_start(request: Request):
        """Start an outside agent in the project. Its file access and the
        permissions it asks for are put to the person's own gate."""
        from src import code_acp as A
        from src.auth_helpers import is_delegated_credential
        body = await _json(request)
        place = await _place(request, body.get("project"))
        s = await _acp_call(A.start, place.client, place.account, place.root, body.get("agent"),
                            owner=require_user(request),
                            by_token=is_delegated_credential(request))
        return {"session": s.describe()}

    @router.post("/acp/prompt")
    async def code_acp_prompt(request: Request):
        from src import code_acp as A
        body = await _json(request)
        sid = _acp_session_id(body.get("session"))
        _, account = await _station(request)
        text = body.get("text")
        if not isinstance(text, str):
            raise HTTPException(400, "“text” is what the agent should do.")
        s = await _acp_call(_acp_session, account, sid)
        # `B3010`. An agent from outside knows nothing of Apollo, so Pantheon
        # reads for it whom the words are for.
        from src.apollo import passback
        door = None
        if s.status == "idle":
            door = await passback.typed(
                request, require_user(request), text, how={"door": "outside", "session": sid},
                talk=passback.Talk(agent_id="", name=s.agent.name, job="reads, writes and changes the code of the "
                                   "project open in the Code window"), seconds=passback.LOOK_SECONDS)
        if door is not None and door.gone:
            return {"session": s.describe(), "handed": passback.handed(door)}
        await _acp_call(s.prompt, passback.for_agent(door, text))
        return {"session": s.describe(), **({"handed": passback.handed(door)} if door and door.note else {})}

    async def _outside_door(request: Request, *, words: str, how: Dict[str, Any]) -> None:
        _, account = await _station(request)
        s = await _acp_call(_acp_session, account, _acp_session_id(how.get("session")))
        await _acp_call(s.prompt, words)

    from src.apollo.passback import DOORS as _passback_doors
    _passback_doors["outside"] = _outside_door

    async def _acp_session(account, sid):
        from src import code_acp as A
        return A.session(account, sid)

    @router.post("/acp/answer")
    async def code_acp_answer(request: Request):
        """The person's answer to an outside agent's card. Only a person answers
        one, as only a person answers Pantheon's own (`B70`, `B1005`)."""
        from src.auth_helpers import ONLY_A_PERSON_ANSWERS, request_is_a_person
        if not request_is_a_person(request):
            raise HTTPException(403, ONLY_A_PERSON_ANSWERS)
        body = await _json(request)
        sid = _acp_session_id(body.get("session"))
        _, account = await _station(request)
        s = await _acp_call(_acp_session, account, sid)
        answer = body.get("answer")
        ask = body.get("ask")
        try:
            s.answer(ask if isinstance(ask, str) else "", answer if isinstance(answer, str) else "")
        except Exception as e:  # noqa: BLE001 — an AcpError says what was wrong
            raise HTTPException(getattr(e, "status", 400), getattr(e, "message", str(e)))
        return {"ok": True}

    @router.post("/acp/cancel")
    async def code_acp_cancel(request: Request):
        body = await _json(request)
        sid = _acp_session_id(body.get("session"))
        _, account = await _station(request)
        s = await _acp_call(_acp_session, account, sid)
        await _acp_call(s.cancel)
        return {"ok": True}

    @router.get("/acp/poll")
    async def code_acp_poll(request: Request, session: str = "", since: int = 0,
                            wait_ms: int = 0):
        from src import code_acp as A
        sid = _acp_session_id(session)
        _, account = await _station(request)
        wait = max(0, min(int(wait_ms), 25_000)) / 1000
        return await _acp_call(A.poll, account, sid, since=max(0, int(since)), wait_s=wait)

    @router.post("/acp/stop")
    async def code_acp_stop(request: Request):
        from src import code_acp as A
        body = await _json(request)
        sid = _acp_session_id(body.get("session"))
        _, account = await _station(request)
        await _acp_call(A.stop, account, sid)
        return {"ok": True}

    # ── `code-ide` P41 (`B2652`–`B2654`): parallel attempts ───────────────

    async def _attempts_call(fn, *args, **kwargs):
        from src import code_attempts as AT
        try:
            return await fn(*args, **kwargs)
        except AT.AttemptError as e:
            raise HTTPException(e.status, e.message)
        except WorkstationError as e:
            raise _http(e)

    async def _attempt_set(request: Request, project: Any, set_id: Any):
        from src import code_attempts as AT
        from src.agent_tools.workstation_tools import _home_path
        place = await _place(request, project)
        home = await _attempts_call(_home_path, place.client, place.account)
        data = await _attempts_call(AT.load, place.client, place.account, home, set_id)
        if data.get("project") != place.root:
            raise HTTPException(404, "That set of attempts belongs to another project.")
        return place, home, data

    def _attempt_n(value: Any) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 8:
            raise HTTPException(400, "“n” is the attempt's number.")
        return value

    async def _attempt_summaries(owner: str, place, sets):
        from core.database import SessionLocal
        from src import code_attempts as AT

        def read():
            db = SessionLocal()
            try:
                return [AT.states(db, owner, d) for d in sets]
            finally:
                db.close()
        st = await asyncio.to_thread(read)
        return [await _attempts_call(AT.summary, place.client, place.account, d, s) for d, s in zip(sets, st)]

    @router.get("/attempts")
    async def code_attempts(request: Request, project: str = ""):
        from src import code_attempts as AT
        from src.agent_tools.workstation_tools import _home_path
        owner = require_user(request)
        place = await _place(request, project)
        home = await _attempts_call(_home_path, place.client, place.account)
        sets = await _attempts_call(AT.listing, place.client, place.account, home, place.root)
        return {"sets": await _attempt_summaries(owner, place, sets[:10])}

    @router.post("/attempts")
    async def code_attempts_start(request: Request):
        """Start a set: the worktrees first, then an agent in each on the
        fleet, led by the person's chat, and a card on the project's board."""
        from core.database import SessionLocal
        from src import code_attempts as AT
        from src import code_children as CC
        from src.agent_tools.workstation_tools import _home_path
        owner = require_user(request)
        body = await _json(request)
        session = body.get("session")
        if not isinstance(session, str) or not session or len(session) > 128:
            raise HTTPException(400, "“session” names one of your chats.")
        place = await _place(request, body.get("project"))
        try:
            await asyncio.to_thread(CC._chat, owner, session)
        except CC.ChildRefused as e:
            raise HTTPException(e.status, e.sentence)
        home = await _attempts_call(_home_path, place.client, place.account)
        data = await _attempts_call(AT.prepare, place.client, place.account, home, owner, place.root,
                                    body.get("prompt"), body.get("models"))

        def start():
            db = SessionLocal()
            try:
                runs = AT.start_agents(db, owner, data, session)
                data["card"] = AT.card_for(db, owner, data)
                db.commit()
                return runs
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
        runs = await asyncio.to_thread(start)
        await _attempts_call(AT.save, place.client, place.account, home, data)
        from src.apollo.tool import start_run
        started = [bool(await start_run(r)) if r else False for r in runs]
        return {"set": (await _attempt_summaries(owner, place, [data]))[0], "started": started}

    @router.get("/attempts/diff")
    async def code_attempts_diff(request: Request, project: str = "", set: str = "", n: int = 0):
        from src import code_attempts as AT
        place, _home, data = await _attempt_set(request, project, set)
        return await _attempts_call(AT.changes, place.client, place.account, data, _attempt_n(n), full=True)

    @router.post("/attempts/test")
    async def code_attempts_test(request: Request):
        from src import code_attempts as AT
        body = await _json(request)
        place, home, data = await _attempt_set(request, body.get("project"), body.get("set"))
        return await _attempts_call(AT.test, place.client, place.account, home, data, _attempt_n(body.get("n")))

    @router.post("/attempts/take")
    async def code_attempts_take(request: Request):
        """`picks`: `{"<n>": null}` for an attempt's whole change, or
        `{"<n>": [hunk ids]}` for some of its hunks, from one or more."""
        from src import code_attempts as AT
        from src import code_checkpoints as C
        body = await _json(request)
        place, home, data = await _attempt_set(request, body.get("project"), body.get("set"))
        raw = body.get("picks")
        if not isinstance(raw, dict) or not raw:
            raise HTTPException(400, "“picks” names the attempts, or their hunks, to take.")
        picks = {}
        for k, ids in raw.items():
            n = _attempt_n(int(k) if str(k).isdigit() else -1)
            if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) and len(i) <= 64 for i in ids)):
                raise HTTPException(400, "Hunks are named by their ids.")
            picks[n] = ids

        async def mark():
            return await _checkpoint_call(place, C.checkpoint, when="tool", tool="attempts taken", force=True)
        async with place.person_write():
            return await _attempts_call(AT.take, place.client, place.account, home, data, picks, checkpoint=mark)

    @router.post("/attempts/publish")
    async def code_attempts_publish(request: Request):
        from core.database import SessionLocal
        from src import code_attempts as AT
        owner = require_user(request)
        body = await _json(request)
        place, home, data = await _attempt_set(request, body.get("project"), body.get("set"))
        n = _attempt_n(body.get("n"))
        got = await _attempts_call(AT.publish, place.client, place.account, home, owner, data, n,
                                   body.get("title"), body.get("body"))

        def mark():
            db = SessionLocal()
            try:
                AT.card_published(db, owner, data, n)
                db.commit()
            finally:
                db.close()
        await asyncio.to_thread(mark)
        return got

    @router.post("/attempts/drop")
    async def code_attempts_drop(request: Request):
        from src import code_attempts as AT
        body = await _json(request)
        place, home, data = await _attempt_set(request, body.get("project"), body.get("set"))
        n = None if body.get("n") is None else _attempt_n(body.get("n"))
        got = await _attempts_call(AT.drop, place.client, place.account, home, data, n)
        return {"dropped": True, "set": None if got["set"] is None else
                (await _attempt_summaries(require_user(request), place, [got["set"]]))[0]}

    # ── `code-ide` P9 (`B2329`): the chat's child sessions ────────────────

    @router.get("/children")
    async def code_children_list(request: Request, session: str = ""):
        """The Code chat's sub-tasks and how many reports wait for its next
        turn. Only the caller's own chat: another person's is not found."""
        from core.database import SessionLocal
        from src import code_children as CC
        owner = require_user(request)
        if not session or len(session) > 128:
            raise HTTPException(400, "“session” names one of your chats.")

        def read():
            db = SessionLocal()
            try:
                CC._chat(owner, session)
                return {"children": CC.children(db, owner, session),
                        "reports": CC.waiting_reports(db, owner, session)}
            finally:
                db.close()
        try:
            return await asyncio.to_thread(read)
        except CC.ChildRefused as e:
            raise HTTPException(e.status, e.sentence)

    # ── `code-ide` P10 (`B2330`): a reviewer for the change a message made ─

    @router.post("/review")
    async def code_review_start(request: Request):
        """Start a review child for what changed since checkpoint `base` in
        the caller's own chat. The reviewer reads and changes nothing; its
        report, opening with its verdict, comes back to the chat once."""
        from core.database import SessionLocal
        from src import code_checkpoints as C
        from src import code_children as CC
        owner = require_user(request)
        body = await _json(request)
        session = body.get("session")
        if not isinstance(session, str) or not session or len(session) > 128:
            raise HTTPException(400, "“session” names one of your chats.")
        place = await _place(request, body.get("project"))
        got = await _checkpoint_call(place, C.diff, body.get("base"))
        files = list(got.get("files") or [])
        ask = body.get("ask") if isinstance(body.get("ask"), str) else ""

        def start():
            db = SessionLocal()
            try:
                CC._chat(owner, session)
                child, run, why = CC.start_review(db, owner, session, ask=ask, files=files,
                                                  more=int(got.get("more") or 0), workspace=place.root)
                db.commit()
                return child.id, child.title, run, why
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
        try:
            child_id, title, run, why = await asyncio.to_thread(start)
        except CC.ChildRefused as e:
            raise HTTPException(e.status, e.sentence)
        started = False
        if run:
            from src.apollo.tool import start_run
            started = bool(await start_run(run))
        return {"child": child_id, "title": title, "started": started,
                "why": why or ("" if started or not run else "Its run couldn't start just now.")}

    # ── `code-ide` P10 (`B2330`): trying the app ──────────────────────────

    async def _try_call(fn, *args, **kwargs):
        from src import code_try as TRY
        try:
            return await fn(*args, **kwargs)
        except WorkstationError as e:
            raise _http(e)
        except TRY.TryRefused as e:
            raise HTTPException(e.status, e.sentence)

    @router.get("/try")
    async def code_try_plan(request: Request, project: str = ""):
        """What would serve the project as a web app, how its Android app
        builds, and the dev server Pantheon runs for it now."""
        from src import code_try as TRY
        place = await _place(request, project)
        owner = require_user(request)
        got = await _try_call(TRY.plan_for, place.client, place.account, place.root)
        got["running"] = await _try_call(TRY.running, place.client, owner, place.account, place.root)
        got["check"] = TRY.check_page_message(got["running"]["url"]) if got["running"] else ""
        return got

    @router.post("/try/web")
    async def code_try_web(request: Request):
        """Run `command` in the project, wait for `port`, and open it in the
        workstation's browser. The person sees the command before it runs."""
        from src import code_try as TRY
        body = await _json(request)
        place = await _place(request, body.get("project"))
        owner = require_user(request)
        got = await _try_call(TRY.start_web, place.client, owner, place.account, place.root,
                              command=body.get("command"), port=body.get("port"))
        got["check"] = TRY.check_page_message(got["url"])
        return got

    @router.post("/try/web/stop")
    async def code_try_web_stop(request: Request):
        from src import code_try as TRY
        body = await _json(request)
        place = await _place(request, body.get("project"))
        owner = require_user(request)
        return {"stopped": await _try_call(TRY.stop_web, place.client, owner, place.account, place.root)}

    @router.get("/try/page")
    async def code_try_page(request: Request, project: str = ""):
        """The workstation browser's page as a picture, for the review pane."""
        from src import code_try as TRY
        place = await _place(request, project)
        return await _try_call(TRY.page, place.client, place.account)

    @router.post("/try/android")
    async def code_try_android(request: Request):
        """Install the newest app the project built on the person's Android
        VM and open it."""
        from src import code_try as TRY
        body = await _json(request)
        place = await _place(request, body.get("project"))
        got = await _try_call(TRY.install_app, place.client, place.account, place.root,
                              package=body.get("package"))
        got["check"] = TRY.tap_through_message(got["package"])
        return got

    @router.get("/tests")
    async def code_tests_list(request: Request, project: str = ""):
        """The project's tests, runner by runner, as the person's runners list them."""
        from src import code_tests as T
        place = await _place(request, project)
        got = await _tests_call(T.discover, place.client, place.account, place.root)
        got["last"] = T.last(place.account, place.root)
        return got

    @router.post("/tests/run")
    async def code_tests_run(request: Request):
        """Run the tests named, a file's, or all; each failure comes with the
        words it is handed to the agent in."""
        from src import code_tests as T
        body = await _json(request)
        ids = body.get("ids") or []
        files = body.get("files") or []
        if not isinstance(ids, list) or not all(isinstance(i, str) and len(i) < 2000 for i in ids) \
                or len(ids) > 5000:
            raise HTTPException(400, "“ids” is a list of the tests this window listed.")
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            raise HTTPException(400, "“files” is a list of the project's files.")
        place = await _place(request, body.get("project"))
        rels = []
        for f in files:
            rel = _rel(f)
            if rel:
                place.path(rel)
                rels.append(rel)
        got = await _tests_call(T.run, place.client, place.account, place.root, ids=ids,
                                files=rels, by="person")
        return {**got, "results": [{**r, "handover": T.failure_text(r)} if r["status"] == "failed"
                                   else r for r in got["results"]]}

    # ── live editing together (`code-ide` P13, `B2333`, `src/code_live.py`) ──

    async def _live_place(request: Request, body: Dict[str, Any], *, read: bool = False):
        """The place, the file, the caller, and the room its live document is
        keyed by: the caller's account, or a shared project's `project:<id>`
        (`B2565`), where a viewer comes only for what `read` allows."""
        rel = _rel(body.get("path"))
        if not rel:
            raise HTTPException(400, "Name the file.")
        place = await _place(request, body.get("project"), read=read)
        room = f"project:{place.shared['id']}" if place.shared is not None else place.account
        return place, place.path(rel), require_user(request), room

    def _owners_station(request: Request, place: "_Place"):
        """`B2565`: a shared project's documents are read and written as its
        owner, so a share taken back mid-edit leaves them working."""
        from src.workstation_access import workstation_for
        if place.shared is None or place.role == "viewer":
            return place.client, place.account   # a viewer's place is the owner's already
        auth = getattr(getattr(request.app, "state", None), "auth_manager", None)
        try:
            return workstation_for(place.shared["owner"], auth_manager=auth)
        except WorkstationError as e:
            raise _http(e)

    def _live_http(e: "LV.LiveError") -> HTTPException:
        return HTTPException(e.status, e.message)

    @router.post("/live/join")
    async def code_live_join(request: Request):
        body = await _json(request)
        place, full, owner, room = await _live_place(request, body, read=True)
        await place.real(_rel(body.get("path")), full)   # `B2433`
        client, account = _owners_station(request, place)
        try:
            return await LV.join(client, account, full, user=owner, name=owner, room=room,
                                 client_id=body.get("client"),
                                 autosave=body.get("autosave"), viewer=place.role == "viewer")
        except LV.LiveError as e:
            raise _live_http(e)
        except WorkstationError as e:
            raise _http(e)

    @router.get("/live/kept")
    async def code_live_kept(request: Request, project: str = ""):
        """`B2573`: the files in this project with unsaved text kept through a
        restart (`src/code_hot_exit.py`), newest first, so the Code page opens
        them and the person sees it again. Paths only; the text comes back
        when the file is opened."""
        from src import code_hot_exit as HX
        place = await _place(request, project, read=True)
        room = f"project:{place.shared['id']}" if place.shared is not None else place.account
        rows = await asyncio.to_thread(HX.kept_in, room, place.root)
        return {"files": [{"path": place.rel(r["path"]), "at": r["at"]} for r in rows[:50]]}

    @router.post("/live/push")
    async def code_live_push(request: Request):
        body = await _json(request)
        place, full, owner, room = await _live_place(request, body)
        try:
            return await LV.push(room, full, user=owner, client_id=body.get("client"),
                                 version=body.get("version"), updates=body.get("updates"),
                                 sel=body.get("sel"), autosave=body.get("autosave"))
        except LV.LiveError as e:
            raise _live_http(e)

    @router.post("/live/pull")
    async def code_live_pull(request: Request):
        body = await _json(request)
        place, full, owner, room = await _live_place(request, body, read=True)
        try:
            wait_s = max(0.0, min(float(body.get("wait_ms") or 0) / 1000.0, LV.PULL_WAIT_MAX_S))
        except (TypeError, ValueError):
            raise HTTPException(400, "“wait_ms” is how long to wait, in milliseconds.")
        try:
            return await LV.pull(room, full, user=owner, client_id=body.get("client"),
                                 version=body.get("version"), wait_s=wait_s, sel=body.get("sel"),
                                 seen_peers=body.get("peers_sig"))
        except LV.LiveError as e:
            raise _live_http(e)
        except WorkstationError as e:
            raise _http(e)

    @router.post("/live/review")
    async def code_live_review(request: Request):
        body = await _json(request)
        action = str(body.get("action") or "")
        place, full, owner, room = await _live_place(request, body, read=action == "inspect")
        await place.real(_rel(body.get("path")), full)
        try:
            return await LV.review(room, full, user=owner, client_id=body.get("client"),
                                   action=action, proposal=body.get("proposal"),
                                   version=body.get("version"), message=body.get("message"),
                                   viewer=place.role == "viewer")
        except LV.LiveError as e:
            raise _live_http(e)
        except WorkstationError as e:
            raise _http(e)

    @router.post("/live/save")
    async def code_live_save(request: Request):
        body = await _json(request)
        place, full, owner, room = await _live_place(request, body)
        await place.real(_rel(body.get("path")), full)   # `B2433`
        try:
            return await LV.save(room, full, user=owner, client_id=body.get("client"))
        except LV.LiveError as e:
            raise _live_http(e)
        except WorkstationError as e:
            raise _http(e)

    @router.post("/live/leave")
    async def code_live_leave(request: Request):
        body = await _json(request)
        place, full, owner, room = await _live_place(request, body, read=True)
        try:
            # A viewer's leaving never writes what an editor chose not to save,
            # and never throws away what one has not saved yet.
            return await LV.leave(room, full, user=owner, client_id=body.get("client"),
                                  save=body.get("save", True), viewer=place.role == "viewer")
        except LV.LiveError as e:
            raise _live_http(e)
        except WorkstationError as e:
            raise _http(e)

    # ── accept or deny what an agent wrote (`code-ide` P14, `B2334`) ──────

    async def _pending_call(place: _Place, fn, *args, **kwargs):
        from src import code_checkpoints as C
        from src import code_pending as PD
        from src.agent_tools.workstation_tools import _home_path
        try:
            home = await _home_path(place.client, place.account)
            return await fn(place.client, place.account, home, place.root, *args, **kwargs)
        except WorkstationError as e:
            raise _http(e)
        except PD.PendingError as e:
            raise HTTPException(e.status, e.message)
        except C.CheckpointError as e:
            raise HTTPException(e.status, e.message)

    def _pending_rel(place: _Place, raw: Any) -> str:
        rel = _rel(raw)
        if not rel:
            raise HTTPException(400, "Name a file in the project.")
        place.path(rel)   # a private folder is refused here as everywhere
        return rel

    @router.get("/pending")
    async def code_pending_list(request: Request, project: str = ""):
        from src import code_pending as PD
        from src import code_presence as CP
        owner = require_user(request)
        place = await _place(request, project)
        got = await _pending_call(place, PD.listing)
        ids = [a for f in got["files"] for a in f.get("by") or []]
        ids += [a for ask in got["asks"] for a in ask.get("by") or []]
        said = await asyncio.to_thread(CP.names, owner, [a for a in ids if not str(a).startswith(INLINE_BY)])
        said.update({str(a): inline_name(a) for a in ids if str(a).startswith(INLINE_BY)})
        for f in got["files"]:
            f["agents"] = list(f.get("by") or [])
            f["names"] = [said.get(str(a), str(a)) for a in f["agents"]]
            f["by"] = list(dict.fromkeys(f["names"]))
        for ask in got["asks"]:
            ask["by"] = [said.get(str(a), str(a)) for a in ask.get("by") or []]
        return {"project": place.root, **got}

    @router.post("/pending/base")
    async def code_pending_base(request: Request):
        from src import code_pending as PD
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        return await _pending_call(place, PD.set_base, rel, base=body.get("base"),
                                   expect=body.get("expect"), done=body.get("done") is True)

    @router.post("/pending/accept")
    async def code_pending_accept(request: Request):
        from src import code_pending as PD
        body = await _json(request)
        place = await _place(request, body.get("project"))
        paths = body.get("paths")
        if not isinstance(paths, list) or not paths or len(paths) > 500:
            raise HTTPException(400, "“paths” lists the files to accept.")
        rels = [_pending_rel(place, p) for p in paths]
        return await _pending_call(place, PD.accept_all, rels)

    @router.post("/pending/deny")
    async def code_pending_deny(request: Request):
        from src import code_pending as PD
        from src import code_presence as CP
        owner = require_user(request)
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        agent = body.get("agent")
        name = ""
        if isinstance(agent, str) and agent.startswith(INLINE_BY):
            name = inline_name(agent)
        elif isinstance(agent, str) and agent and len(agent) <= 120:
            name = (await asyncio.to_thread(CP.names, owner, [agent])).get(agent, "")
        got = await _pending_call(place, PD.deny, rel, reason=body.get("reason"),
                                  lines=body.get("lines"), removed=body.get("removed"),
                                  agent_name=name)
        # A goal lead's change goes back to that lead while it runs, not to the
        # Code chat in front (`delivered`); otherwise the window hands it over.
        session = str((got.get("ask") or {}).get("session") or "")
        if session:
            def lead_of():
                from core.database import SessionLocal
                from src.apollo import code_project as CP
                from src.apollo.chat import lead_name
                db = SessionLocal()
                try:
                    t = CP.goal_chats(db, owner, place.root).get(session)
                    return lead_name(owner, t.lead_agent) if t is not None else None
                finally:
                    db.close()
            lead = await asyncio.to_thread(lead_of)
            if lead:
                from src.apollo import code_project as CP
                got["delivered"] = CP.deny_to_lead(session, got.get("message") or "", lead)
        return got

    @router.post("/pending/mine")
    async def code_pending_mine(request: Request):
        from src import code_pending as PD
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        return await _pending_call(place, PD.add_mine, rel, lines=body.get("lines"),
                                   note=body.get("note"))

    @router.post("/pending/mine/clear")
    async def code_pending_mine_clear(request: Request):
        from src import code_pending as PD
        body = await _json(request)
        place = await _place(request, body.get("project"))
        ids = body.get("ids")
        if not isinstance(ids, list) or len(ids) > 500:
            raise HTTPException(400, "“ids” lists the entries to clear.")
        return await _pending_call(place, PD.clear_mine, [str(i)[:40] for i in ids])

    # ── Ctrl+K: edit the picked lines in place (`code-ide` P15, `B2335`) ──

    @router.post("/inline")
    async def code_inline(request: Request):
        """The model's new text for the lines the person picked. Nothing is
        written here: the editor puts it in as a pending change."""
        from src import code_assist as CA
        owner = require_user(request)
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        try:
            return await CA.inline_edit(owner, endpoint_id=body.get("endpoint_id"), model=body.get("model"),
                                        path=rel, ask=body.get("ask"), text=body.get("text"),
                                        before=body.get("before"), after=body.get("after"),
                                        denied=body.get("denied"), reason=body.get("reason"))
        except CA.AssistError as e:
            raise HTTPException(e.status, e.message)

    @router.post("/complete")
    async def code_complete(request: Request):
        """Ghost text for the cursor, from the person's completion model (or
        the admin's default). Only what the person's editor sends is used:
        the text before and after the cursor in their own file."""
        from src import code_assist as CA
        owner = require_user(request)
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        ep_id, model = CA.split_pick(body.get("pick"))
        try:
            return await CA.complete(owner, endpoint_id=ep_id, model=model, path=rel,
                                     prefix=body.get("prefix"), suffix=body.get("suffix"))
        except CA.AssistError as e:
            raise HTTPException(e.status, e.message)

    @router.post("/next_edit")
    async def code_next_edit(request: Request):
        """`B2521`: the next place the person's last edits call for, from their
        completion model, when the editor's own guess finds none. Only what
        the editor sends is used: numbered lines around the cursor in their
        own file, and their last few edits there."""
        from src import code_assist as CA
        owner = require_user(request)
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        ep_id, model = CA.split_pick(body.get("pick"))
        try:
            return await CA.next_edit(owner, endpoint_id=ep_id, model=model, path=rel,
                                      lines=body.get("lines"), first=body.get("first"),
                                      cursor=body.get("cursor"), edits=body.get("edits"))
        except CA.AssistError as e:
            raise HTTPException(e.status, e.message)

    @router.get("/complete/info")
    async def code_complete_info(request: Request):
        """The admin's default completion model and the person's allowance
        on paid models today, for the editor's settings."""
        from src import code_assist as CA
        owner = require_user(request)
        return await asyncio.to_thread(CA.allowance, owner)

    @router.post("/pending/inline")
    async def code_pending_inline(request: Request):
        """A Ctrl+K edit joins the pending list over the file as it was."""
        from src import code_pending as PD
        body = await _json(request)
        place = await _place(request, body.get("project"))
        rel = _pending_rel(place, body.get("path"))
        model = body.get("model")
        if not isinstance(model, str) or not model.strip() or len(model) > 100:
            raise HTTPException(400, "“model” names the model that made the edit.")
        return await _pending_call(place, PD.note_inline, rel, base=body.get("base"),
                                   by=INLINE_BY + model.strip())

    return router


__all__ = ["setup_code_routes", "workstation_projects", "checked_settings", "DEFAULT_SETTINGS", "EDITOR_MAX_BYTES",
           "ENTRY_ACTIONS", "TERM_TITLE_MAX", "TERM_WRITE_MAX_B64"]
