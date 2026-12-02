# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P1 — the editor hears a file the agent or a terminal changed.

The Code surface watches the project folder it shows
(`protocol.ROUTES["watch"]`, `workstation/code_watch.py`): a file written
there, made, or removed comes back as a numbered change, so an open tab
reloads and the file tree updates without reading the whole folder again. A
folder made later is watched too. Ignored-by-everyone folders (`.git`,
`node_modules`) are not. A watch stays inside the person's jail.

Driven (`Law 20`): the real daemon over HTTP through the real
`WorkstationClient` and the kernel's real inotify; the change is made by the
daemon's own `write` route and by a real shell command, as the agent and the
terminal make them.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from src.workstation_client import WorkstationClient, WorkstationError
from tests.helpers.workstation_daemon import running_workstation
from workstation import code_watch
from workstation import protocol as P

ANN = P.account_name("ann")

pytestmark = pytest.mark.skipif(not code_watch.available(), reason="no inotify here")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def ws(tmp_path):
    with running_workstation(tmp_path, with_screen=False) as w:
        c = WorkstationClient(w.url, w.token)
        home = Path(run(c.ensure(ANN))["home"])
        (home / "proj" / "src").mkdir(parents=True)
        (home / "proj" / "src" / "a.py").write_text("x = 1\n")
        yield c, home


def _until(c, since, want, limit_s=10.0):
    seen = []
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        got = run(c.watch(ANN, {"path": "proj", "since": since, "wait_ms": 1000}))
        seen += got["events"]
        since = got["next"]
        if want(seen):
            return seen, since
    raise AssertionError(f"never heard it; heard {seen}")


def test_a_file_the_agent_writes_is_heard(ws):
    c, _ = ws
    first = run(c.watch(ANN, {"path": "proj"}))
    assert first["available"] is True and first["events"] == []
    run(c.write(ANN, "proj/src/a.py", "x = 2\n"))
    seen, since = _until(c, first["next"],
                         lambda s: any(e["path"] == "src/a.py" and e["kind"] == "modified"
                                       for e in s))
    # A new folder, and a file in it made by a command, as a terminal makes one.
    run(c.exec(ANN, "mkdir -p proj/lib/deep && echo y > proj/lib/deep/b.py"))
    seen, since = _until(c, since, lambda s: any(e["path"] == "lib/deep/b.py" for e in s))
    run(c.exec(ANN, "echo z >> proj/lib/deep/b.py"))
    _until(c, since, lambda s: any(e["path"] == "lib/deep/b.py" and e["kind"] == "modified"
                                   for e in s))
    run(c.exec(ANN, "rm proj/src/a.py"))
    _until(c, since, lambda s: any(e["path"] == "src/a.py" and e["kind"] == "deleted"
                                   for e in s))


def test_inside_git_and_node_modules_is_not_watched(ws):
    c, home = ws
    (home / "proj" / ".git").mkdir()
    (home / "proj" / "node_modules" / "pkg").mkdir(parents=True)
    start = run(c.watch(ANN, {"path": "proj"}))["next"]
    (home / "proj" / ".git" / "index").write_text("changed")
    (home / "proj" / "node_modules" / "pkg" / "i.js").write_text("changed")
    (home / "proj" / "src" / "a.py").write_text("x = 3\n")
    seen, _ = _until(c, start, lambda s: any(e["path"] == "src/a.py" for e in s))
    assert not any(e["path"].startswith((".git/", "node_modules/")) for e in seen), seen


def test_a_watch_stays_in_the_persons_jail(ws):
    c, _ = ws
    with pytest.raises(WorkstationError) as e:
        run(c.watch(ANN, {"path": "/etc"}))
    assert e.value.code == "outside_home"
