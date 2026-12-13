# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P37 hot exit (`B2573`): unsaved text in a live document is kept in
Pantheon's data folder, sealed, and comes back unsaved when the file is next
opened after a restart, merged with whatever changed in the file meanwhile.
It goes away the moment the file holds it, or the person lets it go."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    from src import code_hot_exit as HX
    from src import code_live as LV
    LV._reset_for_tests()
    HX._reset_for_tests(str(tmp_path / "kept"))
    monkeypatch.setattr(HX, "KEEP_DELAY_S", 0.02)
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.02)
    yield
    LV._reset_for_tests()


class _Disk:
    def __init__(self, files):
        self.files = {k: v.encode() for k, v in files.items()}

    async def read(self, account, path, max_bytes=0):
        from src.workstation_client import WorkstationError
        if path not in self.files:
            raise WorkstationError("not_found", "no such file")
        return {"data": self.files[path], "truncated": False}

    async def write(self, account, path, data, make_dirs=False):
        self.files[path] = bytes(data)
        return {"path": path}


def _type(cid, at, text, length):
    return [{"clientID": cid, "changes": [at, [0, text], length - at]}]


async def _settle():
    for _ in range(40):
        await asyncio.sleep(0.02)


def _restart():
    """Pantheon stops: every live document in memory is gone, the data folder stays."""
    from src import code_live as LV
    LV._docs.clear()


def _kept_files():
    from src import code_hot_exit as HX
    return HX.store_files()


def test_unsaved_text_comes_back_after_a_restart_sealed_meanwhile():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "x = 1\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0  # the secret sauce", 6), autosave=False)
        await _settle()
        files = _kept_files()
        assert len(files) == 1
        raw = Path(files[0]).read_text()
        assert "secret sauce" not in raw and "x = 1" not in raw, "kept text is sealed at rest"
        assert oct(os.stat(files[0]).st_mode & 0o777) == "0o600"
        assert disk.files["/p/a.py"] == b"x = 1\n", "nothing was written to the file"

        _restart()
        got = await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="eb",
                            autosave=False)
        assert got["text"] == "x = 10  # the secret sauce\n"
        assert got["unsaved"] is True and got["disk"] == "x = 1\n"
        assert got["restored"]["merged"] is False and got["restored"]["at"] > 0
        # Said once: the next editor to open it isn't told again.
        again = await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ec",
                              autosave=False)
        assert "restored" not in again and again["text"] == got["text"]

    asyncio.run(go())


def test_saving_lets_the_copy_go():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "x = 1\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0", 6), autosave=False)
        await _settle()
        assert len(_kept_files()) == 1
        await LV.save("acct", "/p/a.py", user="ann", client_id="ea")
        assert _kept_files() == []
        _restart()
        got = await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="eb")
        assert got["text"] == "x = 10\n" and got["unsaved"] is False and "restored" not in got

    asyncio.run(go())


def test_autosave_writes_it_and_no_copy_is_left():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "x = 1\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea", autosave=True)
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0", 6), autosave=True)
        await _settle()
        assert disk.files["/p/a.py"] == b"x = 10\n"
        assert _kept_files() == []

    asyncio.run(go())


def test_dont_save_lets_the_copy_go_too():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "x = 1\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0", 6), autosave=False)
        await _settle()
        assert len(_kept_files()) == 1
        await LV.leave("acct", "/p/a.py", user="ann", client_id="ea", save=False)
        assert _kept_files() == [] and disk.files["/p/a.py"] == b"x = 1\n"

    asyncio.run(go())


def test_typing_back_to_what_the_file_holds_lets_the_copy_go():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "x = 1\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0", 6), autosave=False)
        await _settle()
        assert len(_kept_files()) == 1
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=1,
                      updates=[{"clientID": "ea", "changes": [5, [1], 1]}], autosave=False)
        await _settle()
        assert _kept_files() == []

    asyncio.run(go())


def test_a_file_changed_meanwhile_is_merged_into_what_comes_back():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "one\ntwo\nthree\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea", autosave=False)
        # She adds a line at the top and doesn't save.
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=[{"clientID": "ea", "changes": [[0, "zero\n"], 14]}], autosave=False)
        await _settle()
        _restart()
        # Meanwhile a terminal (or git) changed the last line.
        disk.files["/p/a.py"] = b"one\ntwo\nTHREE\n"
        got = await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="eb",
                            autosave=False)
        assert got["text"] == "zero\none\ntwo\nTHREE\n"
        assert got["restored"]["merged"] is True and got["disk"] == "one\ntwo\nTHREE\n"

    asyncio.run(go())


def test_a_copy_that_says_nothing_new_is_let_go():
    from src import code_hot_exit as HX
    from src import code_live as LV

    async def go():
        HX.keep("acct", "/p/a.py", text="same\n", base="old\n", eol="\n")
        disk = _Disk({"/p/a.py": "same\n"})
        got = await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea")
        assert got["text"] == "same\n" and "restored" not in got and got["unsaved"] is False
        assert _kept_files() == []

    asyncio.run(go())


def test_a_copy_comes_back_only_to_its_own_room():
    from src import code_hot_exit as HX
    from src import code_live as LV

    async def go():
        HX.keep("ann-acct", "/home/ann/projects/p/a.py", text="mine\n", base="x\n", eol="\n")
        disk = _Disk({"/home/ann/projects/p/a.py": "x\n"})
        got = await LV.join(disk, "bob-acct", "/home/ann/projects/p/a.py", user="bob", name="bob",
                            client_id="eb")
        assert got["text"] == "x\n" and "restored" not in got
        assert HX.kept_in("bob-acct") == []
        assert [r["path"] for r in HX.kept_in("ann-acct", "/home/ann/projects/p")] == \
            ["/home/ann/projects/p/a.py"]
        assert HX.kept_in("ann-acct", "/home/ann/projects/other") == []
        # A folder whose name starts the same is another folder.
        assert HX.kept_in("ann-acct", "/home/ann/projects/p2") == []

    asyncio.run(go())


def test_a_copy_no_key_opens_is_ignored_not_shown_as_empty():
    from src import code_hot_exit as HX
    HX.keep("acct", "/p/a.py", text="mine\n", base="x\n", eol="\n")
    fp = HX.store_files()[0]
    body = json.loads(Path(fp).read_text())
    body["text"] = "enc:not-a-token"
    Path(fp).write_text(json.dumps(body))
    assert HX.recall("acct", "/p/a.py") is None


def test_an_empty_file_and_text_that_looks_sealed_round_trip():
    from src import code_hot_exit as HX
    HX.keep("acct", "/p/a.txt", text="enc:looks sealed\n", base="", eol="\n")
    got = HX.recall("acct", "/p/a.txt")
    assert got["text"] == "enc:looks sealed\n" and got["base"] == ""


def test_old_copies_are_let_go(monkeypatch):
    import time
    from src import code_hot_exit as HX
    HX.keep("acct", "/p/a.py", text="mine\n", base="x\n", eol="\n")
    real = time.time
    monkeypatch.setattr(HX.time, "time", lambda: real() + (HX.KEEP_DAYS + 1) * 86400)
    assert HX.recall("acct", "/p/a.py") is None
    assert HX.store_files() == []


def test_a_key_rotation_reseals_every_copy():
    from src import code_hot_exit as HX
    from src import key_rotation
    HX.keep("acct", "/p/a.py", text="mine\n", base="x\n", eol="\n")
    assert HX.store_files()[0] in key_rotation.json_stores()


# ── the route and the Code page ─────────────────────────────────────────────

def test_the_route_lists_this_projects_kept_files_as_project_paths():
    src = (ROOT / "routes" / "code_routes.py").read_text()
    body = src[src.index('@router.get("/live/kept")'):src.index('@router.post("/live/push")')]
    assert "_place(request, project, read=True)" in body
    assert "HX.kept_in, room, place.root" in body
    assert "place.rel(r[\"path\"])" in body


def test_the_code_page_reopens_kept_files_and_says_what_came_back():
    js = (ROOT / "static" / "js" / "codeWindow.js").read_text()
    assert "if (gen === _gen) await _openKept(gen);" in js
    assert "`/api/code/live/kept?project=${_q(_project)}`" in js
    assert "if (got.restored) _saidRestored(doc, got.restored);" in js
    assert "got.unsaved && typeof got.disk === 'string' ? got.disk : shared" in js
    assert "Brought back your unsaved changes to" in js
