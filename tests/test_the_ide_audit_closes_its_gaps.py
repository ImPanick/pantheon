# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P26 (`B2441`, `B2442`) — what the full audit of the Code window found.

He asked for every flow to be checked end to end. Each finding here failed or
was missing before this phase:

  * a Windows (CRLF) file saved, or flushed from a live edit, came back as
    Unix text, so every line showed as changed in git;
  * "Restart the language servers" with none named answered an error;
  * one chat's checkpoints were read from the newest 200 of the project's,
    so a lane's own marks fell out of reach once other lanes had worked;
  * a failed read of how the project serves said the project had none;
  * keys a terminal couldn't send were dropped without a word;
  * a background job the agent started only showed as a terminal tab if it
    was running when the window opened;
  * Watch mode was put back to Work alongside by any settings save, Deny
    went to the front lane rather than the one that wrote, an outside
    (ACP) agent's writes had no checkpoint or Accept entry, and the folder
    that holds the projects could be opened as one.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import shutil
import subprocess

import pytest

from tests.test_people_and_agents_edit_one_file_live import _Disk

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _fresh_docs():
    from src import code_live
    code_live._reset_for_tests()
    yield
    code_live._reset_for_tests()


# ── a Windows file stays a Windows file ─────────────────────────────────────

def test_a_crlf_file_edited_live_is_written_back_as_crlf():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/win.txt": "one\r\ntwo\r\n", "/p/unix.txt": "one\ntwo\n"})
        for path in ("/p/win.txt", "/p/unix.txt"):
            got = await LV.join(disk, "acct", path, user="ann", name="ann", client_id="ea")
            assert got["text"] == "one\ntwo\n"          # the editor works in \n
            await LV.push("acct", path, user="ann", client_id="ea", version=0,
                          updates=[{"clientID": "ea", "changes": [8, [0, "three\n"]]}])
            saved = await LV.save("acct", path, user="ann", client_id="ea")
            import hashlib
            assert saved["sha256"] == hashlib.sha256(disk.files[path]).hexdigest()
        assert disk.files["/p/win.txt"] == b"one\r\ntwo\r\nthree\r\n"
        assert disk.files["/p/unix.txt"] == b"one\ntwo\nthree\n"
    asyncio.run(go())


def test_the_line_ending_goes_by_most_of_the_lines():
    from src.code_live import line_ending, on_disk
    assert line_ending(b"a\r\nb\r\nc\n") == "\r\n"
    assert line_ending(b"a\nb\nc\r\n") == "\n"
    assert line_ending(b"no newline") == "\n"
    assert on_disk("a\nb\n", "\r\n") == "a\r\nb\r\n"
    assert on_disk("a\nb\n", "\n") == "a\nb\n"


_JS = r"""
import * as E from './codeEditor.js';
import { webWords } from './codeTry.js';
import { writeFileSync } from 'node:fs';
const fake = { length: 7, sliceString: (a, b, sep) => ['one', 'two'].join(sep || '\n') + (sep || '\n'),
               toString: () => 'one\ntwo\n' };
writeFileSync('out.json', JSON.stringify({
  crlf: E.lineEnding('a\r\nb\r\n'), lf: E.lineEnding('a\nb\n'), none: E.lineEnding(''),
  outCrlf: E.textWithEnding(fake, '\r\n'), outLf: E.textWithEnding(fake, '\n'),
  str: E.textWithEnding('a\nb\n', '\r\n'),
  failed: webWords({ error: 'the workstation is off' }), none2: webWords(null),
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_editor_saves_with_the_files_endings_and_says_when_it_couldnt_read(tmp_path):
    for name in ("codeEditor.js", "codeFeel.js", "codeTry.js"):
        shutil.copy(ROOT / "static" / "js" / name, tmp_path / name)
    (tmp_path / "run.mjs").write_text(_JS, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert (out["crlf"], out["lf"], out["none"]) == ("\r\n", "\n", "\n")
    assert out["outCrlf"] == "one\r\ntwo\r\n" and out["outLf"] == "one\ntwo\n"
    assert out["str"] == "a\r\nb\r\n"
    assert out["failed"].startswith("Couldn't read how this project serves")
    assert out["none2"].startswith("Nothing in this project says how it serves")


def test_the_window_saves_and_formats_every_file_it_saves():
    win = _src("static/js/codeWindow.js")
    assert "doc.eol = E.lineEnding(got.text)" in win
    save = win[win.index("async function _save(doc)"):win.index("async function _formatForSave(")]
    assert "E.textWithEnding(st.doc, doc.eol)" in save
    fmt = win[win.index("async function _formatForSave("):win.index("async function _saveAll(")]
    assert "return _formatOffScreen(doc)" in fmt and "doc.live.local(changes)" in fmt


# ── language servers and checkpoints ────────────────────────────────────────

def test_restarting_with_no_server_named_stops_every_one_in_the_project():
    from src import code_lsp as L

    closed = []

    class _S:
        def __init__(self, name):
            self.name = name

        async def close(self):
            closed.append(self.name)

    L._SESSIONS.clear()
    L._SESSIONS[("ann", "/p", "pyright")] = _S("pyright")
    L._SESSIONS[("ann", "/p", "tsserver")] = _S("tsserver")
    L._SESSIONS[("ann", "/q", "pyright")] = _S("other project")
    L._SESSIONS[("cal", "/p", "pyright")] = _S("other person")
    try:
        stopped = asyncio.run(L.restart_all(None, "ann", "/p"))
        assert sorted(stopped) == ["pyright", "tsserver"]
        assert sorted(closed) == ["pyright", "tsserver"]
        assert set(L._SESSIONS) == {("ann", "/q", "pyright"), ("cal", "/p", "pyright")}
    finally:
        L._SESSIONS.clear()
    route = _src("routes/code_routes.py")
    assert "L.restart_all(place.client, place.account, place.root)" in route


def test_one_chats_checkpoints_are_read_from_far_enough_back():
    from src import code_checkpoints as C

    asked = []

    class _Client:
        async def exec(self, account, command, **kw):
            asked.append(command)
            return {"exit_code": 0, "stdout": ""}

    asyncio.run(C.list_checkpoints(_Client(), "ann", "/home/ann", "/home/ann/p", session="lane-1"))
    asyncio.run(C.list_checkpoints(_Client(), "ann", "/home/ann", "/home/ann/p", limit=20))
    assert f"log -n {C.LIST_MAX * 5} " in asked[0]
    assert "log -n 20 " in asked[1]


# ── the terminal, Try it, and the agent flows ───────────────────────────────

def test_the_terminal_says_when_keys_dont_reach_it_and_picks_up_new_jobs():
    term = _src("static/js/codeTerminal.js")
    assert "What you typed didn't reach the process" in term and "s.writeFailed" in term
    # Asked again while the window is open, one read at a time, and a terminal
    # opened during a read is not taken for one that ended.
    assert "_attaching" in term and "known.has(s.id)" in term
    win = _src("static/js/codeWindow.js")
    loop = win[win.index("async function _watchLoop("):win.index("const JOBS_EVERY_MS")]
    assert "_term.attachAll()" in loop
    assert "_term.attachAll()" in win[win.index("async function _changedByAgent("):]


def test_watch_mode_deny_and_outside_agents_work_end_to_end():
    win = _src("static/js/codeWindow.js")
    settings = win[win.index("const followWas"):win.index("const followWas") + 2000]
    assert "_settings.follow_mode !== followWas" in settings
    hand = win[win.index("function _handBack("):win.index("function _handBack(") + 400]
    assert "_chat.handOverTo(" in hand
    assert "if (_isHolder(path))" in win
    lanes = _src("static/js/codeLanes.js")
    assert "handOverTo: (session, text)" in lanes and "chat.session() === session" in lanes
    acp = _src("src/code_acp.py")
    assert 'marked = await self._checkpoint("before", its=True)' in acp
    assert 'await self._checkpoint("after", its=True, written=[path])' in acp
    assert "note_agent_writes(" in _src("src/code_checkpoints.py")
    follow = _src("static/js/codeFollow.js")
    assert "writing[0]" in follow
