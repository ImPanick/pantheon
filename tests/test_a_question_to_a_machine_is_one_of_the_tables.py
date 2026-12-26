# SPDX-License-Identifier: AGPL-3.0-or-later
"""What is sent to a machine as a question is one name and at most one argument of the
table's, held to it here as well as there, whichever way the machine is reached."""
from __future__ import annotations

import asyncio
import shlex
from pathlib import Path

import pytest

from src import host_ssh as S
from src import hosts as H
from src.agent_tools import hosts_tools as T


@pytest.fixture
def sent(monkeypatch):
    out = []

    async def fake(host, verb, arg=""):
        out.append((verb, arg))
        return {"exit_code": 0, "output": "fine"}
    monkeypatch.setattr(H, "_asked", fake)
    import src.networks as N
    monkeypatch.setattr(N, "_raw_networks", lambda: [{"name": "cameras", "cidrs": ["10.99.0.0/24"], "trust": "untrusted"}])
    return out


def _ask(verb, arg="", backend="ssh"):
    host = {"id": "abcdef0123456789", "name": "rack-1", "backend": backend, "local": True, "options": {}}
    return asyncio.run(H.diagnose(host, verb, arg))


@pytest.mark.parametrize("backend", ["ssh", "tailscale", "runner", "netagent"])
@pytest.mark.parametrize("verb,arg", [("connects 10.99.0.14:80", ""), ("open 10.0.0.5:22", ""), ("open", "10.0.0.5:22"), ("Open", "10.0.0.5:22"), ("ping 10.99.0.14", ""),
                                      ("uptime;id", ""), ("service", "nginx;id"), ("service", "$(id)"), ("container", "web|id"), ("journal", "a&id"), ("uptime", "x"),
                                      ("log_search", "a`id`"), ("biggest", "etc"), ("nonsense", "")])
def test_anything_else_is_not_sent(sent, backend, verb, arg):
    got = _ask(verb, arg, backend)
    assert got["exit_code"] == 1 and got["error"] and sent == []


def test_a_question_goes_by_its_own_name(sent):
    assert _ask("Container Logs", "web")["output"] == "fine" and _ask("ports")["output"] == "fine"
    assert sent == [("container_logs", "web"), ("listening", "")]


def test_the_check_after_a_fix_is_held_to_the_same(sent):
    args, problem = T.parse_args({"action": "fix", "host": "rack-1", "found": "x", "steps": ["true"], "check": {"verb": "connects 10.99.0.14:80"}})
    assert problem is None
    assert _ask(args["check"]["verb"], args["check"]["arg"])["exit_code"] == 1 and sent == []


def test_over_the_tailnet_each_word_is_one_word_to_the_shell_there(monkeypatch):
    monkeypatch.setattr(S, "_bin", lambda name: "/usr/bin/ssh")
    monkeypatch.setattr(S, "_proxy_option", lambda: [])
    host = {"id": "abcdef0123456789", "name": "rack-1", "backend": "tailscale", "address": "10.0.0.5", "options": {"login": "pantheon-diag"}}
    line = S._argv(host, "diag", Path("/tmp"), "connects [::1]:22;id", ["x"])[-1]
    assert shlex.split(line) == [S.DIAG_COMMAND, "connects", "[::1]:22;id"] and "'[::1]:22;id'" in line
