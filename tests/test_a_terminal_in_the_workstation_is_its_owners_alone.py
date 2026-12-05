# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P1 — a terminal in a person's workstation is theirs alone.

The Code surface's terminal, and later its language servers and debug
adapters, are processes that live on in the account's workstation
(`protocol.ROUTES["proc_open"]`, `workstation/code_procs.py`). A person types
into their own shell and reads what it printed, by offset, so a page that
reloads picks up where it was; a resize reaches the program as the terminal's
size. Another person cannot read, type into, resize or close it — asking
with its id is the same `not_found` as an id that never existed. A "pipe"
process keeps stdout and stderr apart, which a language server needs.

Driven (`Law 20`): the real daemon (`tests/helpers/workstation_daemon.py`
runs `workstation/agentd.py`) over HTTP through the real `WorkstationClient`,
with a real pseudo-terminal and a real `bash`.
"""
from __future__ import annotations

import asyncio
import base64
import time

import pytest

from src.workstation_client import WorkstationClient, WorkstationError
from tests.helpers.workstation_daemon import running_workstation
from workstation import protocol as P

ANN = P.account_name("ann")
BOB = P.account_name("bob")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def ws(tmp_path):
    with running_workstation(tmp_path, with_screen=False) as w:
        yield WorkstationClient(w.url, w.token)


def _type(c, account, pid, text):
    return run(c.proc("proc_write", account, {"id": pid,
                                               "data_b64": base64.b64encode(text.encode()).decode()}))


def _read_until(c, account, pid, needle, since=0, stream="out", limit_s=15.0):
    seen = b""
    deadline = time.monotonic() + limit_s
    offset = since
    while time.monotonic() < deadline:
        got = run(c.proc("proc_read", account, {"id": pid, "since": offset, "wait_ms": 2000,
                                                 "stream": stream}))
        seen += base64.b64decode(got["data_b64"])
        offset = got["next"]
        if needle in seen:
            return seen, offset, got
        if not got["running"] and not got["data_b64"]:
            break
    raise AssertionError(f"{needle!r} never came; saw {seen[-500:]!r}")


def test_a_person_types_into_their_terminal_and_reads_what_it_printed(ws):
    c = ws
    opened = run(c.proc("proc_open", ANN, {"kind": "pty", "argv": ["bash", "--norc", "-i"],
                                            "cols": 100, "rows": 30, "title": "shell"}))
    assert opened["kind"] == "pty" and opened["running"] and opened["argv"][0] == "bash"
    pid = opened["id"]
    _type(c, ANN, pid, "echo hello-$((6*7))\n")
    seen, offset, _ = _read_until(c, ANN, pid, b"hello-42")
    # The size the terminal was opened at is the size the program sees, and a
    # resize changes it.
    _type(c, ANN, pid, "stty size\n")
    _read_until(c, ANN, pid, b"30 100", since=offset)
    resized = run(c.proc("proc_resize", ANN, {"id": pid, "cols": 132, "rows": 40}))
    assert (resized["cols"], resized["rows"]) == (132, 40)
    _type(c, ANN, pid, "stty size\n")
    _read_until(c, ANN, pid, b"40 132", since=offset)
    # A reader that comes back (a page reloaded) asks from 0 and gets it all again.
    again = run(c.proc("proc_read", ANN, {"id": pid, "since": 0}))
    assert b"hello-42" in base64.b64decode(again["data_b64"]) and not again["dropped"]
    listed = run(c.proc("proc_list", ANN))["procs"]
    assert [p["id"] for p in listed] == [pid]
    assert run(c.proc("proc_close", ANN, {"id": pid}))["closed"] is True
    assert run(c.proc("proc_list", ANN))["procs"] == []


def test_another_person_cannot_read_type_into_or_close_it(ws):
    c = ws
    pid = run(c.proc("proc_open", ANN, {"kind": "pty", "argv": ["bash", "--norc", "-i"]}))["id"]
    _type(c, ANN, pid, "echo ann-secret\n")
    _read_until(c, ANN, pid, b"ann-secret")
    for name, body in (("proc_read", {"id": pid, "since": 0}),
                       ("proc_write", {"id": pid, "data_b64": base64.b64encode(b"rm -rf ~\n").decode()}),
                       ("proc_resize", {"id": pid, "cols": 10, "rows": 10}),
                       ("proc_close", {"id": pid})):
        with pytest.raises(WorkstationError) as e:
            run(c.proc(name, BOB, body))
        assert e.value.code == "not_found", name
    # The same answer as an id that never was: nothing to learn by guessing.
    with pytest.raises(WorkstationError) as never:
        run(c.proc("proc_read", BOB, {"id": "0" * 16}))
    assert never.value.code == "not_found"
    assert run(c.proc("proc_list", BOB))["procs"] == []
    # Ann's is untouched, and still hers.
    _type(c, ANN, pid, "echo still-here\n")
    _read_until(c, ANN, pid, b"still-here")
    run(c.proc("proc_close", ANN, {"id": pid}))


def test_a_pipe_process_keeps_stdout_and_stderr_apart(ws):
    c = ws
    script = "while IFS= read -r line; do echo \"out:$line\"; echo \"err:$line\" >&2; done"
    pid = run(c.proc("proc_open", ANN, {"kind": "pipe", "argv": ["bash", "-c", script]}))["id"]
    _type(c, ANN, pid, "Content-Length: 2\n")
    out, _, _ = _read_until(c, ANN, pid, b"out:Content-Length: 2")
    err, _, _ = _read_until(c, ANN, pid, b"err:Content-Length: 2", stream="err")
    assert b"err:" not in out and b"out:" not in err
    run(c.proc("proc_close", ANN, {"id": pid}))


def test_a_process_that_ends_says_how(ws):
    c = ws
    pid = run(c.proc("proc_open", ANN, {"kind": "pipe", "command": "echo bye; exit 3"}))["id"]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        got = run(c.proc("proc_read", ANN, {"id": pid, "since": 0, "wait_ms": 1000}))
        if not got["running"]:
            break
    assert got["exit_code"] == 3 and base64.b64decode(got["data_b64"]) == b"bye\n"
    with pytest.raises(WorkstationError) as e:
        run(c.proc("proc_write", ANN, {"id": pid, "data_b64": "eA=="}))
    assert e.value.code == "bad_request"


def test_a_terminal_cannot_start_outside_the_home(ws):
    with pytest.raises(WorkstationError) as e:
        run(ws.proc("proc_open", ANN, {"kind": "pty", "cwd": "/etc"}))
    assert e.value.code == "outside_home"


def test_a_reader_the_ring_passed_is_told(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "PROC_RING_BYTES", 4096)
    with running_workstation(tmp_path, with_screen=False) as w:
        c = WorkstationClient(w.url, w.token)
        pid = run(c.proc("proc_open", ANN, {"kind": "pipe",
                                             "command": "head -c 20000 /dev/zero | tr '\\0' x"}))["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            got = run(c.proc("proc_read", ANN, {"id": pid, "since": 0, "wait_ms": 500}))
            if not got["running"]:
                break
        got = run(c.proc("proc_read", ANN, {"id": pid, "since": 0}))
        assert got["dropped"] is True and got["offset"] == 20000 - 4096
        assert got["next"] == 20000
