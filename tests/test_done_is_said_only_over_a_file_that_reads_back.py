# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2501`. "Done" is said of a file only when the file reads back.

`write_file` and `edit_file` answered "Wrote N bytes" from the call they made,
not from the file. Now they read the file back once the write returns, here
and in the workstation: a file that holds what was meant is `matches`; one that
holds something else fails the step and puts Pantheon's own line under the
answer; one that cannot be read keeps its success and says it was not checked.
A step whose effect is outside this app is said to have reported success, not
to have been checked.

Driven (`Law 20`): the real dispatcher and the real tools, here and in the real
workstation daemon, with only the disk (or the daemon's write) made to keep
less than it was given.
"""
from __future__ import annotations

import builtins
import os
from pathlib import Path

import pytest

import src.agent_tools.filesystem_tools as fs
from src import file_readback as fr
from src.workstation_client import WorkstationClient
from tests.test_the_agents_hands_are_in_the_workstation import (  # noqa: F401 — fixtures
    _call, _home, _on, people, settings, ws,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    return Path(os.path.realpath(d))


def _host(tool, content, folder):
    return _call(tool, content, "boss", workspace=str(folder))[1]


# ── here ─────────────────────────────────────────────────────────────────────


def test_a_write_that_reads_back_says_so_and_is_otherwise_as_it_was(folder, people):
    r = _host("write_file", {"path": "a.txt", "content": "alpha\nbeta\n"}, folder)
    assert r["exit_code"] == 0 and r["readback"] == fr.MATCHES, r
    assert r["output"] == f"Wrote 11 bytes to {folder / 'a.txt'}"
    assert r["readback_path"] == str(folder / "a.txt")

    r = _host("write_file", {"path": "a.txt", "content": "gamma\n", "append": True}, folder)
    assert r["exit_code"] == 0 and r["readback"] == fr.MATCHES, r
    assert (folder / "a.txt").read_text() == "alpha\nbeta\ngamma\n"

    r = _host("edit_file", {"path": "a.txt", "old_string": "beta", "new_string": "delta"}, folder)
    assert r["exit_code"] == 0 and r["readback"] == fr.MATCHES, r


def _disk_that_keeps_less(monkeypatch):
    """`open` in the file tools' module, where a text write keeps all but the
    last character — a disk that took the call and kept less."""
    real = builtins.open

    class _Short:
        def __init__(self, f):
            self.f = f

        def write(self, text):
            return self.f.write(text[:-1])

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.f.close()

    def _open(path, mode="r", *a, **kw):
        f = real(path, mode, *a, **kw)
        return _Short(f) if mode in ("w", "a") else f

    monkeypatch.setattr(fs, "open", _open, raising=False)


def test_a_write_the_file_does_not_hold_fails_and_says_so(folder, people, monkeypatch):
    _disk_that_keeps_less(monkeypatch)
    r = _host("write_file", {"path": "b.txt", "content": "hello\n"}, folder)
    assert r["exit_code"] == 1 and r["readback"] == fr.DIFFERS, r
    assert "cannot be counted as done" in r["error"] and str(folder / "b.txt") in r["error"]
    assert r.get("diff"), "the diff of what was meant still shows"
    line = fr.answer_line([{"tool": "write_file", "status": "error", **fr.event_fields(r)}])
    assert line == (f"_Pantheon read back `{folder / 'b.txt'}` after writing and it does "
                    f"not hold what was written._")


def test_an_edit_the_file_does_not_hold_fails(folder, people, monkeypatch):
    (folder / "c.txt").write_text("one\ntwo\n")
    _disk_that_keeps_less(monkeypatch)
    r = _host("edit_file", {"path": "c.txt", "old_string": "two", "new_string": "three"}, folder)
    assert r["exit_code"] == 1 and r["readback"] == fr.DIFFERS, r


def test_a_file_that_cannot_be_read_back_keeps_its_write_and_says_it_was_not_checked(
        folder, people, monkeypatch):
    real = builtins.open
    wrote = []

    def _open(path, mode="r", *a, **kw):
        if mode == "r" and wrote:
            raise PermissionError(13, "Permission denied", path)
        f = real(path, mode, *a, **kw)
        if mode in ("w", "a"):
            wrote.append(path)
        return f

    monkeypatch.setattr(fs, "open", _open, raising=False)
    r = _host("write_file", {"path": "d.txt", "content": "x\n"}, folder)
    assert r["exit_code"] == 0 and r["readback"] == fr.UNREADABLE, r
    assert "has not checked what the file now holds" in r["output"]
    assert (folder / "d.txt").read_text() == "x\n"


def test_carriage_returns_do_not_count():
    import io
    assert fr.read_back(lambda: io.StringIO("a\r\nb\r\n"), "a\nb\n") == fr.MATCHES
    assert fr.read_back(lambda: io.StringIO("old\na\r\n"), "a\n", append=True) == fr.MATCHES
    assert fr.read_back(lambda: io.StringIO("a\n"), "a\nb\n") == fr.DIFFERS


# ── in the workstation ────────────────────────────────────────────────────────


def test_the_workstation_reads_back_the_same_way(ws, settings, people, monkeypatch):
    _on(settings, ws)
    home = _home(ws, "ann")
    _, r = _call("write_file", {"path": "proj/a.txt", "content": "alpha\n"}, "ann")
    assert r["exit_code"] == 0 and r["readback"] == fr.MATCHES, r
    assert r["output"] == f"Wrote 6 bytes to {home}/proj/a.txt"
    _, r = _call("edit_file", {"path": "proj/a.txt", "old_string": "alpha", "new_string": "beta"},
                 "ann")
    assert r["exit_code"] == 0 and r["readback"] == fr.MATCHES, r

    real_write = WorkstationClient.write

    async def _short(self, account, path, data, **kw):
        return await real_write(self, account, path, data[:-1], **kw)

    monkeypatch.setattr(WorkstationClient, "write", _short)
    _, r = _call("write_file", {"path": "proj/b.txt", "content": "hello\n"}, "ann")
    assert r["exit_code"] == 1 and r["readback"] == fr.DIFFERS, r


# ── the answer's closing line ────────────────────────────────────────────────


def test_a_step_outside_this_app_is_said_to_have_reported_success_not_to_have_been_checked():
    events = [
        {"tool": "send_email", "status": "ok", "effects": ["network_egress", fr.OUTSIDE_EFFECT]},
        {"tool": "send_email", "status": "ok", "effects": [fr.OUTSIDE_EFFECT]},
        {"tool": "http_request", "status": "error", "effects": [fr.OUTSIDE_EFFECT]},
        {"tool": "read_file", "status": "ok", "effects": ["read_workspace"]},
        {"tool": "write_file", "status": "ok", "readback": fr.MATCHES,
         "effects": ["write_workspace"]},
    ]
    assert fr.answer_line(events) == (
        "_`send_email` reported success outside Pantheon; Pantheon has not checked that "
        "independently._")


def test_nothing_to_say_is_nothing():
    assert fr.answer_line([]) == ""
    assert fr.answer_line([{"tool": "write_file", "status": "ok", "readback": fr.MATCHES}]) == ""


def test_the_answer_and_the_card_carry_it():
    src = (ROOT / "src" / "agent_loop.py").read_text(encoding="utf-8")
    assert src.count("_file_readback.event_fields(result)") == 2, "live and persisted"
    assert "_readback_line = _file_readback.answer_line(tool_events)" in src
    assert src.index("_readback_line = _file_readback.answer_line") < src.index(
        "# --- Final metrics ---")
