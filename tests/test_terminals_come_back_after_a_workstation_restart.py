# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P37 (`B2575`): a workstation restart ends every shell, so Pantheon
keeps each Code-page terminal's title, folder and the tail of what it printed,
sealed, and offers it back as a new shell in the same folder once the
workstation is a new run. Closing the tab lets the copy go."""
from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _fresh(tmp_path):
    from src import code_term_keep as TK
    TK._reset_for_tests(str(tmp_path / "terms"))
    yield TK
    TK._reset_for_tests(str(tmp_path / "terms"))


def _proc(pid="a1", cwd="/home/ann/projects/web", title="Terminal"):
    return {"id": pid, "kind": "pty", "title": title, "cwd": cwd, "running": True}


def _read(data: bytes, offset: int):
    return {"data_b64": base64.b64encode(data).decode(), "offset": offset,
            "next": offset + len(data)}


def _flush(TK):
    for c in list(TK._live.values()):
        TK._write(c)


def test_a_terminal_comes_back_after_the_workstation_restarts(_fresh):
    TK = _fresh
    TK.opened("ann", "run-1", _proc())
    TK.output("ann", "a1", _read(b"$ npm test\r\n12 passed\r\n", 0))
    _flush(TK)
    assert TK.revivable("ann", "run-1", ["a1"]) == [], "the same run still has the shell"
    TK._live.clear()   # Pantheon restarted too: only the data folder is left
    back = TK.revivable("ann", "run-2", [])
    assert len(back) == 1
    assert back[0]["title"] == "Terminal" and back[0]["cwd"] == "/home/ann/projects/web"
    assert base64.b64decode(back[0]["tail_b64"]) == b"$ npm test\r\n12 passed\r\n"
    taken = TK.take("ann", back[0]["key"])
    assert taken == {"title": "Terminal", "cwd": "/home/ann/projects/web"}
    assert TK.revivable("ann", "run-2", []) == [], "it comes back once"


def test_the_tail_is_sealed_at_rest_and_the_accounts_alone(_fresh):
    TK = _fresh
    TK.opened("ann", "run-1", _proc())
    TK.output("ann", "a1", _read(b"export TOKEN=hunter2\r\n", 0))
    _flush(TK)
    [fp] = TK.store_files()
    assert b"hunter2" not in Path(fp).read_bytes() and b"aHVudGVyMg" not in Path(fp).read_bytes()
    assert oct(os.stat(fp).st_mode & 0o777) == "0o600"
    assert TK.revivable("bob", "run-2", []) == []
    key = TK.key_for("ann", "a1")
    assert TK.take("bob", key) is None, "another account can't take it back"
    assert TK.take("ann", "../../etc/passwd") is None


def test_a_replay_after_a_reload_adds_nothing_twice(_fresh):
    TK = _fresh
    TK.opened("ann", "run-1", _proc())
    TK.output("ann", "a1", _read(b"one\r\n", 0))
    TK.output("ann", "a1", _read(b"one\r\ntwo\r\n", 0))   # the page reloaded and read from 0
    TK.output("ann", "a1", _read(b"three\r\n", 10))
    back = TK.revivable("ann", "run-2", [])
    assert base64.b64decode(back[0]["tail_b64"]) == b"one\r\ntwo\r\nthree\r\n"


def test_only_the_last_of_a_long_output_is_kept(_fresh, monkeypatch):
    TK = _fresh
    monkeypatch.setattr(TK, "TAIL_BYTES", 8)
    TK.opened("ann", "run-1", _proc())
    TK.output("ann", "a1", _read(b"0123456789abcdef", 0))
    assert bytes(TK._live[("ann", "a1")]["tail"]) == b"89abcdef"


def test_closing_the_tab_lets_it_go(_fresh):
    TK = _fresh
    TK.opened("ann", "run-1", _proc())
    TK.closed("ann", "a1")
    assert TK.store_files() == [] and TK.revivable("ann", "run-2", []) == []


def test_terminals_the_page_found_running_are_kept_but_not_other_processes(_fresh):
    TK = _fresh
    TK.seen("ann", "run-1", [_proc("t1"), {"id": "l1", "kind": "pipe", "title": "lsp", "cwd": "/"},
                             {**_proc("t2"), "running": False}])
    assert [r["key"] for r in TK.revivable("ann", "run-2", [])] == [TK.key_for("ann", "t1")]


def test_nothing_is_offered_while_the_run_is_unknown(_fresh):
    TK = _fresh
    TK.opened("ann", None, _proc())
    assert TK.store_files() == []
    TK.opened("ann", "run-1", _proc())
    assert TK.revivable("ann", None, []) == [] and TK.revivable("ann", "", []) == []


def test_old_copies_and_too_many_are_let_go(_fresh, monkeypatch):
    TK = _fresh
    monkeypatch.setattr(TK, "PER_ACCOUNT_MAX", 2)
    for i in range(4):
        TK.opened("ann", "run-1", _proc(f"t{i}"))
    assert len(TK.store_files()) == 2
    for c in TK._live.values():
        c["at"] -= TK.KEEP_DAYS * 86400 + 1
    _flush(TK)
    assert TK.revivable("ann", "run-2", []) == [] and TK.store_files() == []


def test_a_key_rotation_reseals_the_tails(_fresh):
    TK = _fresh
    TK.opened("ann", "run-1", _proc())
    from src import key_rotation
    assert TK.store_files()[0] in key_rotation.json_stores()


def test_the_output_is_written_soon_without_holding_up_the_read(_fresh, monkeypatch):
    TK = _fresh
    monkeypatch.setattr(TK, "WRITE_DELAY_S", 0.01)

    async def go():
        TK.opened("ann", "run-1", _proc())
        TK.output("ann", "a1", _read(b"hello\r\n", 0))
        await asyncio.sleep(0.2)

    asyncio.run(go())
    TK._live.clear()
    back = TK.revivable("ann", "run-2", [])
    assert base64.b64decode(back[0]["tail_b64"]) == b"hello\r\n"


def test_the_routes_and_the_panel_bring_terminals_back():
    routes = (ROOT / "routes" / "code_routes.py").read_text()
    assert "TK.take," in routes and "TK.revivable," in routes and "TK.closed," in routes
    assert "TK.output(" in routes and "TK.opened," in routes and "TK.seen," in routes
    js = (ROOT / "static" / "js" / "codeTerminal.js").read_text()
    assert "revive: r.key" in js and "The workstation restarted" in js
