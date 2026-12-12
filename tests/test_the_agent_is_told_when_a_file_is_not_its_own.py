# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2528` — the agent is told when a file it wrote is root's, and why.

The owner, 2026-12-12: *"The agent is having troubles testing its own work due
to permissions constraints... Can we fix this?"* His agent wrote
`ci_pipeline.sh`, its shell's `chmod +x` was refused ("not permitted"), and it
went on guessing (`root:pw`, `-rwxrwx---`). A projects folder that cannot keep
the account's ownership (a Windows or macOS drive shared into Docker, a VM
share whose host refuses `chown`) leaves every file root's; the account can
still read, write and run it through the folder's group, but not `chmod` it.

Driven: the real daemon (`tests/helpers/workstation_daemon.py`) with the
account's uid stood in, and the real `write_file` / `edit_file` through it.
"""
from __future__ import annotations

import asyncio
import json
import os

from src.workstation_client import WorkstationClient
from workstation import protocol as P
from tests.helpers.workstation_daemon import running_workstation
from test_accept_or_deny_what_an_agent_wrote import (  # noqa: F401  (fixtures)
    _fresh, _project, code,
)


def _write(ws, account="ann"):
    client = WorkstationClient(ws.url, ws.token)
    return asyncio.run(client.write(P.account_name(account), "x/run.sh", "echo hi\n"))


def test_the_daemon_says_when_the_owner_did_not_stick(tmp_path):
    with running_workstation(tmp_path) as ws:
        ws.system.owner_uid = lambda account: os.getuid() + 4242
        assert _write(ws)["owner_kept"] is False


def test_the_daemon_says_nothing_when_the_file_is_the_accounts(tmp_path):
    with running_workstation(tmp_path) as ws:
        ws.system.owner_uid = lambda account: os.getuid()
        assert "owner_kept" not in _write(ws)
        # One user (the daemon is the account): nobody else to be.
        ws.system.owner_uid = type(ws.system).owner_uid.__get__(ws.system)
        assert "owner_kept" not in _write(ws)


def _tool(name, args, root):
    from src.agent_tools.workstation_tools import run_in_workstation
    _desc, result = asyncio.run(run_in_workstation(
        name, json.dumps(args), owner="ann", session_id="chat-1", workspace=root))
    return result


def test_write_and_edit_tell_the_agent_to_run_it_with_bash(code):
    from src.agent_tools.workstation_tools import OWNER_NOT_KEPT
    root = _project("ann", {"app.sh": "echo 1\n"})
    code.ws.system.owner_uid = lambda account: os.getuid() + 4242
    wrote = _tool("write_file", {"path": "ci.sh", "content": "echo ci\n"}, root)
    assert not wrote.get("error") and OWNER_NOT_KEPT in wrote["output"]
    assert "bash script.sh" in OWNER_NOT_KEPT and "chmod" in OWNER_NOT_KEPT
    edited = _tool("edit_file", {"path": "app.sh", "old_string": "echo 1", "new_string": "echo 2"}, root)
    assert not edited.get("error") and OWNER_NOT_KEPT in edited["output"]


def test_a_file_that_is_the_accounts_gets_no_note(code):
    from src.agent_tools.workstation_tools import OWNER_NOT_KEPT
    root = _project("ann", {})
    code.ws.system.owner_uid = lambda account: os.getuid()
    wrote = _tool("write_file", {"path": "ci.sh", "content": "echo ci\n"}, root)
    assert OWNER_NOT_KEPT not in str(wrote)
