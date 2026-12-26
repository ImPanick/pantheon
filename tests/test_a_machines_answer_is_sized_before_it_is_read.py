# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a machine answers is held to what an answer is: its size, its shape, and the
time reading it takes, whoever is in that machine now."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import stat
import time

import pytest

from src import addressing as A
from src import host_runner as R
from src import host_ssh as S
from src import hosts as H
from src.agent_tools import hosts_tools as T

HOST = {"id": "abcdef0123456789", "name": "rack-1", "backend": "runner", "local": True, "options": {}}


def _answers(monkeypatch, answer):
    async def fake(host, verb, arg=""):
        return answer
    monkeypatch.setattr(R, "run", fake)


@pytest.mark.parametrize("answer", [{"exit_code": 0, "output": "x" * 3_000_000}, {"exit_code": 0, "output": ["y"] * 500_000}, {"error": "z" * 3_000_000},
                                    {"exit_code": "0", "output": {"a": 1}, "stderr": 7}, [1], "words", {"verbs": "x"}])
def test_an_answer_is_cut_and_is_words(monkeypatch, answer):
    _answers(monkeypatch, answer)
    got = asyncio.run(H.diagnose(HOST, "uptime"))
    assert all(isinstance(got.get(k, ""), str) and len(got.get(k, "")) < 14_000 for k in ("output", "stderr", "error"))
    assert isinstance(got.get("exit_code", 0), int)
    assert T.answer_text("rack-1", "uptime", "", got)


def test_the_list_of_questions_is_a_list_of_questions(monkeypatch):
    _answers(monkeypatch, {"verbs": [{"verb": "disk", "says": "s" * 9000, "arg": None, "required": False, "more": "m"}, 4] * 5000})
    got = asyncio.run(H.verbs(HOST))
    assert len(got["verbs"]) <= H.VERBS_MOST and got["verbs"][0]["verb"] == "disk" and len(json.dumps(got)) < 100_000
    assert "disk" in T.verbs_text("rack-1", got["verbs"])


@pytest.mark.parametrize("said", ["." * 12_000, "\n" * 12_000, "1." * 6_000, ":" * 12_000])
def test_a_lookup_is_read_in_a_moment(monkeypatch, said):
    _answers(monkeypatch, {"exit_code": 0, "output": said})
    began = time.perf_counter()
    assert "finds no address" in asyncio.run(H.diagnose(HOST, "ping", "wiki.example"))["error"]
    assert time.perf_counter() - began < 0.5


def test_the_addresses_a_machine_has_seen_are_read_in_a_moment():
    net = ipaddress.ip_network("10.0.0.0/8")
    text = "\n".join(str(net[n * 7 + 1]) for n in range(20_000)) * 2
    began = time.perf_counter()
    assert len(A.addresses_in(text, net)) == 20_000 and time.perf_counter() - began < 1.5


def test_a_machine_that_never_stops_talking_is_not_heard_out(monkeypatch, tmp_path):
    talks = tmp_path / "ssh"
    talks.write_text("#!/bin/sh\nexec cat /dev/zero\n")
    talks.chmod(talks.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(S, "offered_kex", lambda: ["x"])
    monkeypatch.setattr(S, "_known_hosts_line", lambda host: "x")
    monkeypatch.setattr(S, "_argv", lambda *a: [str(talks)])
    began = time.perf_counter()
    got = asyncio.run(S.run({**HOST, "backend": "tailscale", "address": "10.0.0.5"}, "diag", "uptime", timeout=20))
    assert "longer than any answer" in got["error"] and got["exit_code"] == 1 and time.perf_counter() - began < 10
