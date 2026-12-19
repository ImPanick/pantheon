# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P37 local history (`B2574`): every write from the Code page and
every agent write to an open file goes into that file's own timeline in the
person's workstation, separate from git, with the file as it was put in first.
The Code page shows any version against the file now and puts one back as an
ordinary, undoable edit."""
from __future__ import annotations

import asyncio
import posixpath
import shlex
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOME = "/home/ann"


class _Station:
    """A workstation's files, as the protocol's read, write, list and exec see them."""

    def __init__(self, files=None):
        self.files = {k: (v.encode() if isinstance(v, str) else v) for k, v in (files or {}).items()}

    async def read(self, account, path, max_bytes=0, offset=0):
        from src.workstation_client import WorkstationError
        if path not in self.files:
            raise WorkstationError("not_found", "no such file")
        return {"path": path, "data": self.files[path], "truncated": False}

    async def write(self, account, path, data, make_dirs=False, append=False):
        self.files[path] = bytes(data)
        return {"path": path}

    async def list(self, account, path=None, *, recursive=False, max_entries=None):
        from src.workstation_client import WorkstationError
        if path is None:
            return {"path": HOME, "entries": [], "truncated": False}
        pre = path.rstrip("/") + "/"
        names = sorted({p[len(pre):].split("/")[0] for p in self.files if p.startswith(pre)})
        if not names:
            raise WorkstationError("not_found", "no such folder")
        return {"path": path, "truncated": False,
                "entries": [{"path": n, "type": "file" if pre + n in self.files else "dir"}
                            for n in names]}

    async def exec(self, account, command, timeout_s=0, **_):
        words = shlex.split(command)
        assert words[:3] == ["rm", "-f", "--"], command
        for p in words[3:]:
            self.files.pop(p, None)
        return {"exit_code": 0, "stdout": "", "stderr": ""}


def _run(coro):
    return asyncio.run(coro)


def _record(st, data, *, kind, at, before=None, who="", path="/home/ann/p/a.py"):
    from src import code_history as H
    return _run(H.record(st, "acct", HOME, path, data, kind=kind, who=who, before=before, now=at))


def _timeline(st, path="/home/ann/p/a.py"):
    from src import code_history as H
    return _run(H.timeline(st, "acct", HOME, path))


def test_the_first_save_puts_the_file_as_it_was_in_first():
    from src import code_history as H
    st = _Station()
    _record(st, b"x = 2\n", kind="save", at=1000.0, before=b"x = 1\n", who="ann")
    rows = _timeline(st)
    assert [r["kind"] for r in rows] == ["save", "before"], "newest first, the old file kept"
    assert rows[0]["who"] == "ann" and rows[0]["at"] == 1000.0
    got = _run(H.version(st, "acct", HOME, "/home/ann/p/a.py", rows[1]["id"]))
    assert got == b"x = 1\n"
    folder = H.folder_for(HOME, "/home/ann/p/a.py")
    assert folder.startswith(HOME + "/.local/share/pantheon/history/"), "outside the project and git"
    assert st.files[posixpath.join(folder, "path")] == b"/home/ann/p/a.py"


def test_the_same_text_is_not_kept_twice():
    st = _Station()
    _record(st, b"a\n", kind="save", at=1000.0, before=b"")
    assert _record(st, b"a\n", kind="save", at=1001.0) is None
    assert [r["kind"] for r in _timeline(st)] == ["save", "before"], "an empty file is a version too"


def test_a_burst_of_autosaves_is_one_version():
    st = _Station()
    _record(st, b"1", kind="save", at=1000.0)
    _record(st, b"12", kind="auto", at=1010.0)
    _record(st, b"123", kind="auto", at=1020.0)
    _record(st, b"1234", kind="auto", at=1030.0)
    rows = _timeline(st)
    assert [r["kind"] for r in rows] == ["auto", "save"]
    _record(st, b"12345", kind="auto", at=1030.0 + 301)
    assert [r["kind"] for r in _timeline(st)] == ["auto", "auto", "save"], "a later burst is its own"


def test_an_agent_write_says_which_agent():
    st = _Station()
    _record(st, b"new", kind="agent", at=1000.0, before=b"old", who="Code Agent #2")
    rows = _timeline(st)
    assert rows[0]["kind"] == "agent" and rows[0]["who"] == "code-agent-2"


def test_the_oldest_versions_go_past_the_limit(monkeypatch):
    from src import code_history as H
    monkeypatch.setattr(H, "MAX_VERSIONS", 3)
    st = _Station()
    for i in range(6):
        _record(st, str(i).encode(), kind="save", at=1000.0 + i)
    rows = _timeline(st)
    assert len(rows) == 3
    got = [_run(H.version(st, "acct", HOME, "/home/ann/p/a.py", r["id"])) for r in rows]
    assert got == [b"5", b"4", b"3"]


def test_a_huge_file_has_no_timeline(monkeypatch):
    from src import code_history as H
    monkeypatch.setattr(H, "MAX_BYTES", 10)
    st = _Station()
    assert _record(st, b"x" * 11, kind="save", at=1000.0) is None
    assert _timeline(st) == []


def test_each_file_has_its_own_timeline():
    st = _Station()
    _record(st, b"a", kind="save", at=1000.0)
    _record(st, b"b", kind="save", at=1000.0, path="/home/ann/p/b.py")
    assert len(_timeline(st)) == 1 and len(_timeline(st, "/home/ann/p/b.py")) == 1
    assert _timeline(st, "/home/ann/p/c.py") == []


def test_a_version_is_named_only_from_the_timeline():
    from src import code_history as H
    st = _Station()
    for bad in ("../../.ssh/id_rsa", "path", "", "1-save-x.txt"):
        with pytest.raises(H.HistoryError) as e:
            _run(H.version(st, "acct", HOME, "/home/ann/p/a.py", bad))
        assert e.value.status == 400
    with pytest.raises(H.HistoryError) as e:
        _run(H.version(st, "acct", HOME, "/home/ann/p/a.py", "1700000000000-save-0123456789ab.txt"))
    assert e.value.status == 404


# ── the live document's writes go in it ──────────────────────────────────────

@pytest.fixture
def _live(tmp_path, monkeypatch):
    from src import code_hot_exit as HX
    from src import code_live as LV
    from src.agent_tools import workstation_tools as WT
    LV._reset_for_tests()
    HX._reset_for_tests(str(tmp_path / "kept"))
    monkeypatch.setattr(HX, "KEEP_DELAY_S", 0.02)
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.02)
    WT._HOMES.clear()
    yield LV
    LV._reset_for_tests()


def _type(cid, at, text, length):
    return [{"clientID": cid, "changes": [at, [0, text], length - at]}]


async def _settle():
    for _ in range(30):
        await asyncio.sleep(0.02)


def test_a_save_and_an_autosave_from_the_live_document_go_in(_live):
    LV = _live
    path = "/home/ann/p/a.py"

    async def go():
        st = _Station({path: "x = 1\n"})
        await LV.join(st, "acct", path, user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", path, user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0", 6), autosave=False)
        await LV.save("acct", path, user="ann", client_id="ea")
        await _settle()
        from src import code_history as H
        rows = await H.timeline(st, "acct", HOME, path)
        assert [r["kind"] for r in rows] == ["save", "before"]
        assert rows[0]["who"] == "ann"
        assert await H.version(st, "acct", HOME, path, rows[1]["id"]) == b"x = 1\n"
        assert st.files[path] == b"x = 10\n"

    asyncio.run(go())


def test_a_timeline_that_cannot_be_written_never_fails_the_save(_live):
    LV = _live
    path = "/home/ann/p/a.py"

    class _NoList(_Station):
        async def list(self, *a, **k):
            raise RuntimeError("down")

    async def go():
        st = _NoList({path: "x = 1\n"})
        await LV.join(st, "acct", path, user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", path, user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0", 6), autosave=False)
        await LV.save("acct", path, user="ann", client_id="ea")
        await _settle()
        assert st.files[path] == b"x = 10\n"

    asyncio.run(go())


def test_the_agent_and_the_plain_save_route_put_their_writes_in():
    live = (ROOT / "src" / "code_live.py").read_text()
    assert 'kind="agent"' in live, "an agent's write to an open file goes in its timeline"
    routes = (ROOT / "routes" / "code_routes.py").read_text()
    assert "await _into_timeline(place, full, data" in routes
    assert '@router.get("/history")' in routes and '@router.get("/history/version")' in routes


def test_the_code_page_shows_a_version_against_the_file_and_puts_it_back():
    js = (ROOT / "static" / "js" / "codeWindow.js").read_text()
    assert "Show this file’s timeline (local history)…" in js
    assert "/api/code/history?" in js and "/api/code/history/version?" in js
    assert "'input.restore'" in js, "putting a version back is an undoable edit, not a write"
