# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2525` — in a chat set to Auto, a `write_file` over a project file the Code
window's checkpoint holds runs without a card.

The owner, 2026-12-12, in a Code chat set to Auto, after approving the plan:
*"I had this on full-auto... and already approved the plan. Why was I prompted
for a permission box?"* The agent rewrote the project's `index.html`. `B1660`
makes a write over a file that was there before the run destructive, and
Auto's one exception (`B1341`) asks before anything destructive, because it
"cannot be undone from inside Pantheon". In a workstation project that is no
longer true of a write: every write tool is checkpointed (`code-ide` P4), and
the review pane puts the file back.

So the loop's look before the call (`RunFiles.look`) records the project and
asks whether the checkpoint now holds the file exactly as it is
(`kept_by_checkpoint`); when it does, Auto runs the write. Everything else
keeps asking: Manual approve, a file git ignores (no checkpoint holds it), a
file outside the project, a path never looked at, and every other
destructive call. Driven against the real workstation daemon
(`tests/helpers/workstation_daemon.py`) and the real gate.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess

import pytest

from src import code_checkpoints as C
from src.run_files import IN_WORKSTATION, RunFiles
from src.tool_capabilities import ToolRunSecurityContext
from tests.test_a_chat_decides_whether_it_asks import HOSTILE_PAGE
from tests.test_the_agents_hands_are_in_the_workstation import (  # noqa: F401 — fixtures
    _home, _on, people, settings, ws,
)

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="git not on PATH")

PAGE = "<!doctype html><title>Keystone</title>"


def _call(path: str, text: str) -> str:
    return json.dumps({"path": path, "content": text})


@pytest.fixture
def project(ws, settings, people):
    """A Code project in Ann's workstation: a page, an ignored secret, and a
    file beside the project in her home."""
    _on(settings, ws)
    home = _home(ws, "ann")
    proj = home / "keystone"
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "index.html").write_text(PAGE, encoding="utf-8")
    (proj / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
    (proj / "secret.txt").write_text("token", encoding="utf-8")
    (home / "notes.md").write_text("Ana's notes", encoding="utf-8")
    return home, proj


def _run(files: RunFiles, *, auto: bool) -> ToolRunSecurityContext:
    run = ToolRunSecurityContext(auto_approved=auto, files=files)
    run.observe_prompt_context([HOSTILE_PAGE])
    return run


def _looked(files: RunFiles, *paths: str) -> None:
    async def go():
        for path in paths:
            await files.look("write_file", _call(path, ""))
    asyncio.run(go())


def test_auto_runs_a_rewrite_of_a_checkpointed_project_file(project):
    home, proj = project
    files = RunFiles(str(proj), "ann", session_id="s1")
    run = _run(files, auto=True)
    # Not looked at yet: unknown, so destructive, so Auto asks (`B1660`).
    assert run.decision_for("write_file", _call("index.html", "<p>new</p>")).allowed is False
    _looked(files, "index.html")
    key = files.key("index.html", IN_WORKSTATION)
    assert files.seen.get(key) is True and files.kept.get(key) is True
    assert files.restorable(_call("index.html", "<p>new</p>"))
    decision = run.decision_for("write_file", _call("index.html", "<p>new</p>"))
    assert decision.allowed is True, decision.reason
    # The checkpoint that makes it undoable is there, holding the page as it was.
    gdir = C.git_dir(str(home), str(proj))
    shown = subprocess.run(["git", f"--git-dir={gdir}", "show", "HEAD:index.html"],
                           capture_output=True, text=True)
    assert shown.returncode == 0 and shown.stdout == PAGE, shown.stderr


def test_manual_approve_still_asks_before_the_same_rewrite(project):
    _home_dir, proj = project
    files = RunFiles(str(proj), "ann", session_id="s1")
    _looked(files, "index.html")
    assert files.kept.get(files.key("index.html", IN_WORKSTATION)) is True
    assert _run(files, auto=False).decision_for(
        "write_file", _call("index.html", "<p>new</p>")).allowed is False


def test_a_file_no_checkpoint_holds_still_asks_under_auto(project):
    """An ignored file and a file outside the project cannot be put back."""
    _home_dir, proj = project
    files = RunFiles(str(proj), "ann", session_id="s1")
    _looked(files, "secret.txt", "../notes.md")
    run = _run(files, auto=True)
    for path in ("secret.txt", "../notes.md"):
        assert files.kept.get(files.key(path, IN_WORKSTATION)) is not True, path
        assert run.decision_for("write_file", _call(path, "gone")).allowed is False, path


def test_a_run_resumed_from_a_card_carries_what_was_kept(project):
    _home_dir, proj = project
    files = RunFiles(str(proj), "ann", session_id="s1")
    _looked(files, "index.html")
    resumed = RunFiles(str(proj), "ann", carried=files.carried(), session_id="s1")
    assert _run(resumed, auto=True).decision_for(
        "write_file", _call("index.html", "<p>new</p>")).allowed is True


def test_a_deletion_still_asks_under_auto(project):
    """Only a write over a kept file is lifted: a shell's `rm` is not."""
    _home_dir, proj = project
    files = RunFiles(str(proj), "ann", session_id="s1")
    _looked(files, "index.html")
    run = _run(files, auto=True)
    assert run.decision_for("bash", "rm index.html").allowed is False
