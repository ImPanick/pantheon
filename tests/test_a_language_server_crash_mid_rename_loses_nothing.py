# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P38 fault test (`B2601`): the language server dies in the middle
of a rename, and nothing is lost or half-done.

A rename is the language server's riskiest question: its answer rewrites
every file that uses the name. If the server dies while working it out, the
editor must say so in a sentence, no file may change, and the next question
must reach a fresh server that sees the editor's unsaved text, not the file's
older one, so the rename it then offers is computed against what the person
is looking at.

Driven (`Law 20`): the real routes, the real workstation daemon, and the fake
language server (`tests/helpers/fake_lsp_server.py`) running as a real process
in it, which ends itself mid-request when asked to rename to a name starting
"crash", with no answer and no exit notice, as a server that runs out of
memory does.
"""
from __future__ import annotations

from test_the_editor_and_the_agent_share_one_language_server import (  # noqa: F401
    GOOD, _client, _post, _servers_running, station)
from fastapi.testclient import TestClient
import asyncio

#: The editor's text: one unsaved line on top of the file.
UNSAVED = GOOD + "half: int = area(1, 1)\n"
AT = {"line": 0, "character": 5}   # on `area`


def test_a_rename_the_server_dies_in_says_so_and_changes_no_file(station):
    root = station.root
    with TestClient(station.app) as c:
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "rename",
                                 "position": AT, "new_name": "crash_mid_rename", "text": UNSAVED})
        assert r.status_code == 503, r.text
        assert "language server stopped" in r.json()["detail"]
        assert (station.home / "proj/shapes.py").read_text() == GOOD, "no file changed"

        # The next question starts a fresh server, which is given the editor's
        # text: the rename covers the unsaved line too (three uses, not two).
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "rename",
                                 "position": AT, "new_name": "surface", "text": UNSAVED})
        assert r.status_code == 200, r.text
        files = r.json()["files"]
        assert list(files) == ["shapes.py"] and len(files["shapes.py"]) == 3
        assert (station.home / "proj/shapes.py").read_text() == GOOD, \
            "a rename is edits until it is applied"

        client, account = _client()
        running = asyncio.run(_servers_running(client, account))
        assert len(running) == 1, "the dead server is not left behind beside the new one"


def test_the_problems_list_survives_the_crash(station):
    """What the server had said about the file is not taken as the last word
    once it is dead: the fresh server's diagnostics replace it."""
    root = station.root
    with TestClient(station.app) as c:
        r = _post(c, "sync", {"project": root, "path": "shapes.py", "text": "def (\n"})
        assert r.status_code == 200, r.text
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "rename",
                                 "position": AT, "new_name": "crash_again", "text": "def (\n"})
        assert r.status_code == 503, r.text
        r = _post(c, "sync", {"project": root, "path": "shapes.py", "text": GOOD})
        assert r.status_code == 200, r.text
        r = c.get("/api/code/lsp/problems", params={"project": root},
                  headers={"x-test-user": "ann"})
        assert r.status_code == 200, r.text
        assert not r.json()["files"].get("shapes.py"), "the fixed file shows no stale error"
