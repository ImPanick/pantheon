# SPDX-License-Identifier: AGPL-3.0-or-later
"""A command streamed to the page ends when the page stops reading it.

*Stop*, a closed tab and a dropped connection all end the request. The route
looked for that only while the command was quiet, so one that kept printing
went on running with nobody to stop it, and so did whatever it had started.
(A command meant to outlive the page is started with `use_tmux`.)

Driven through the real route on a real server, inside a middleware of the
kind the app has, by a client that really hangs up.
"""
from __future__ import annotations

import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware

from core.platform_compat import IS_WINDOWS, pid_alive

pytestmark = pytest.mark.skipif(IS_WINDOWS, reason="a POSIX shell's process group")


@pytest.fixture
def server(monkeypatch):
    from routes import shell_routes
    monkeypatch.setattr(shell_routes, "require_admin", lambda request: None)
    app = FastAPI()
    app.include_router(shell_routes.setup_shell_routes())

    async def through(request, call_next):
        return await call_next(request)
    app.add_middleware(BaseHTTPMiddleware, dispatch=through)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    until = time.time() + 10
    while not srv.started and time.time() < until:
        time.sleep(0.05)
    assert srv.started
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5)


def _gone(pid, within=6.0):
    until = time.time() + within
    while time.time() < until:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return False


LOUD = "sleep 60 & echo child=$!; echo shell=$$; while :; do echo still here; sleep 0.05; done"
QUIET = "sleep 60 & echo child=$!; echo shell=$$; wait"


@pytest.mark.parametrize("use_pty", [False, True], ids=["pipe", "pty"])
@pytest.mark.parametrize("command", [LOUD, QUIET], ids=["printing", "quiet"])
def test_a_command_and_what_it_started_end_with_the_request(server, command, use_pty):
    pids = {}
    with httpx.stream("POST", f"{server}/api/shell/stream", timeout=20, trust_env=False,
                      json={"command": command, "use_pty": use_pty}) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            for name in ("child", "shell"):
                if f'"{name}=' in line:
                    pids[name] = int(line.split(f'{name}=')[1].split('"')[0])
            if len(pids) == 2:
                break
    try:
        assert _gone(pids["shell"]), "the command ran on with nobody reading it"
        assert _gone(pids["child"]), "what the command started ran on"
    finally:
        for pid in pids.values():
            try:
                os.kill(pid, 9)
            except OSError:  # gone, as it should be
                pass


@pytest.mark.parametrize("use_pty", [False, True], ids=["pipe", "pty"])
def test_a_command_that_is_read_to_its_end_answers_as_it_did(server, use_pty):
    r = httpx.post(f"{server}/api/shell/stream", timeout=20, trust_env=False,
                   json={"command": "echo one; echo two; exit 3", "use_pty": use_pty})
    assert '"data": "one"' in r.text and '"data": "two"' in r.text
    assert r.text.rstrip().endswith('data: {"exit_code": 3}')
