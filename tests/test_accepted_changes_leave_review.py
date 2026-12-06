# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P26 (`B2440`) — an accepted change leaves review and stays accepted.

He said: "Accepting Changes" doesn't actually accept the changes. They stay
persistently in a review state. Driven against a real workstation:

  * accepting every hunk in the editor takes the file off the list even when
    the editor holds typing that isn't saved yet (it came straight back, with
    that typing shown as the agent's);
  * what a command generates (a test run's cache, installed packages) never
    waits for the person: a test run rewrites its cache every time, so an
    accepted file came back after the next run;
  * an accepted file stays accepted while the agent writes other files;
  * the window never lets a list read before an accept put the file back, the
    review pane marks accepted files and closes once nothing it shows waits,
    and the chat's "files changed" line says when they are all accepted.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
import subprocess

import pytest

from tests.test_accept_or_deny_what_an_agent_wrote import (  # noqa: F401 — fixtures
    APP, _agent_edit, _as, _fresh, _pending, _project, _read, _station, code,
)

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _agent_bash(root: str, command: str, owner: str = "ann"):
    from src.agent_tools.workstation_tools import run_in_workstation
    _desc, result = asyncio.run(run_in_workstation(
        "bash", command, owner=owner, session_id="chat-1", workspace=root))
    assert not result.get("error"), result
    return result


def test_accepting_every_hunk_takes_the_file_off_even_before_it_is_saved(code):
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2")
    c = code.client
    [f] = _pending(c, "ann", root)["files"]
    # The editor: every hunk accepted, and the person typed a line not saved yet.
    held = APP.replace("return 1", "return 2") + "# mine, not saved\n"
    got = c.post("/api/code/pending/base", headers=_as("ann"),
                 json={"project": root, "path": "app.py", "base": held, "expect": f["base_sha"], "done": True})
    assert got.status_code == 200, got.text
    assert got.json()["pending"] is False
    assert _pending(c, "ann", root)["files"] == []
    # Without `done` a base that isn't the file still waits (one hunk of many).
    _agent_edit(root, "return 'g'", "return 'G'")
    [f] = _pending(c, "ann", root)["files"]
    got = c.post("/api/code/pending/base", headers=_as("ann"),
                 json={"project": root, "path": "app.py", "base": f["base"], "expect": f["base_sha"]})
    assert got.json()["pending"] is True


def test_what_a_command_generates_never_waits_for_the_person(code):
    root = _project("ann", {"app.py": APP})
    _agent_bash(root, "mkdir -p .pytest_cache/v/cache node_modules/left-pad __pycache__ && "
                      "echo '{}' > .pytest_cache/v/cache/lastfailed && echo 'x' > node_modules/left-pad/index.js && "
                      "echo 'cache' > __pycache__/app.txt && echo 'y = 1' > made.py && echo '.' > .coverage")
    c = code.client
    assert [f["path"] for f in _pending(c, "ann", root)["files"]] == ["made.py"]
    got = c.post("/api/code/pending/accept", headers=_as("ann"), json={"project": root, "paths": ["made.py"]})
    assert got.json()["accepted"] == ["made.py"]
    # The next test run rewrites its cache: nothing comes back.
    _agent_bash(root, "echo '{\"t\": 1}' > .pytest_cache/v/cache/lastfailed")
    assert _pending(c, "ann", root)["files"] == []


def test_a_file_the_agent_names_waits_even_in_a_generated_folder():
    from src import code_pending as CP
    assert CP.generated(".pytest_cache/v/cache/lastfailed")
    assert CP.generated("web/node_modules/a/index.js")
    assert CP.generated("pkg/__pycache__/m.cpython-313.pyc")
    assert CP.generated("mypkg.egg-info/PKG-INFO")
    assert not CP.generated("src/app.py") and not CP.generated("node_modules.md")
    src = (ROOT / "src" / "agent_tools" / "workstation_tools.py").read_text(encoding="utf-8")
    assert "written=st.written" in src


def test_an_accepted_file_stays_accepted_while_the_agent_writes_others(code):
    root = _project("ann", {"app.py": APP, "b.py": "x = 1\n"})
    _agent_edit(root, "return 1", "return 2")
    c = code.client
    c.post("/api/code/pending/accept", headers=_as("ann"), json={"project": root, "paths": ["app.py"]})
    _agent_edit(root, "x = 1", "x = 2", path="b.py")
    _agent_bash(root, "true")
    assert [f["path"] for f in _pending(c, "ann", root)["files"]] == ["b.py"]
    # The agent changes the accepted file again: only that change waits.
    _agent_edit(root, "return 2", "return 3")
    got = {f["path"]: f for f in _pending(c, "ann", root)["files"]}
    assert got["app.py"]["base"] == APP.replace("return 1", "return 2")


# ── the window: pure parts in `codePending.js`, run in node ─────────────────

_JS = r"""
import * as cm from './cm.js';
import * as PD from './codePending.js';
import { writeFileSync } from 'node:fs';
const out = {};
// A list read that started before an accept is stale: it is read again.
const g = PD.loadGuard();
const t1 = g.begin();
g.bump();                       // the person accepted while it was in flight
out.stale = g.fresh(t1);
const t2 = g.begin();
out.fresh = g.fresh(t2);
// The review pane's marks: accepted once a file that waited no longer does.
const waited = new Set(['a.py', 'b.py']);
out.marks = PD.reviewMarks(['a.py', 'b.py', 'c.png'], new Set(['b.py']), waited);
out.settled = PD.reviewSettled(['a.py', 'c.png'], new Set(), new Set(['a.py']));
out.notSettled = PD.reviewSettled(['a.py', 'b.py'], new Set(['b.py']), waited);
out.line3 = PD.changedLine(3, 0);
out.line1 = PD.changedLine(1, 1);
out.line2 = PD.changedLine(2, 1);
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_window_drops_stale_reads_and_marks_what_was_accepted(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codePending.js", tmp_path / "codePending.js")
    (tmp_path / "run.mjs").write_text(_JS, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["stale"] is False and out["fresh"] is True
    assert out["marks"] == {"a.py": "accepted", "b.py": "waits", "c.png": "changed"}
    assert out["settled"] is True and out["notSettled"] is False
    assert out["line3"] == "3 files changed, all accepted"
    assert out["line1"] == "1 file changed, waiting for you"
    assert out["line2"] == "2 files changed, 1 waits for you"


def test_the_window_review_pane_and_chat_are_wired_to_it():
    win = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    load = win[win.index("async function _loadPending("):win.index("/** Put `doc`'s editors on the list's base")]
    assert "_pendingGuard.begin()" in load and "_pendingGuard.fresh(" in load
    post = win[win.index("async function _postBase("):win.index("function _acceptAt(")]
    assert "done: !left" in post and "_pendingGuard.bump()" in post
    # Nothing to post any more: the editor drops its merge view all the same.
    assert "if (!entry || !st" in post and "_applyPending(doc, true)" in post
    accept = win[win.index("async function _acceptFiles("):win.index("async function _clearMine(")]
    assert "_pendingGuard.bump()" in accept and "clearTimeout(doc.baseTimer)" in accept
    assert "_chat.pendingChanged(" in win
    review = (ROOT / "static" / "js" / "codeReview.js").read_text(encoding="utf-8")
    for needle in ("PD.reviewMarks(", "PD.reviewSettled(", "'Accepted'", "Every change here is accepted"):
        assert needle in review, needle
    chat = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
    assert "function pendingChanged(" in chat and "changedLine(" in chat
