# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2920`. An update, a backup or a copy is not cut off after five minutes, nor by a
connection that breaks: it runs on the host as a job of its own, and Pantheon asks how it
ended. `dpkg` stopped in the middle leaves a machine half installed.

Everything started here is `echo`, `sleep`, `exit` or `true`, in a folder of the test's own."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from netagent import change as C
from src import hosts as H

ROOT = Path(__file__).resolve().parents[1]
KEY = "b" * 32


@pytest.fixture()
def here(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(C, "HOLD_PATHS", (tmp_path / "hold",))
    monkeypatch.setattr(H, "LONG_ASK_SECONDS", 0.2)
    return tmp_path


def start(do, minutes=5, key=KEY):
    return C.run("@long " + json.dumps({"id": key, "do": do, "minutes": minutes}))


def ended(key=KEY, most=8.0):
    ends = time.monotonic() + most
    while time.monotonic() < ends:
        got = C.run(f"@ended {key}")
        if got.get("long") != "running":
            return got
        time.sleep(0.05)
    raise AssertionError("still running")


def test_it_outlives_what_a_change_may_take_and_says_how_it_ended(here):
    assert start("sleep 1.6; echo all of it")["long"] == "running"
    assert C.run(f"@ended {KEY}")["long"] == "running"
    got = ended()
    assert (got["exit_code"], got["output"].strip()) == (0, "all of it")
    assert C.run("sleep 1.6", timeout=1)["timed_out"] is True       # the same thing as an ordinary change
    start("exit 7", key="c" * 32)
    assert ended("c" * 32)["exit_code"] == 7
    assert start("echo again").get("allowed") is False              # one name, one job


def test_it_goes_on_when_the_connection_that_asked_is_gone(here):
    """As a forced command runs it: that process answers and ends, and the job does not."""
    said = subprocess.run([sys.executable, "-m", "netagent.change"], cwd=ROOT, capture_output=True, text=True, timeout=20, env={
        **os.environ, "HOME": str(here), "SSH_ORIGINAL_COMMAND": "@long " + json.dumps({"id": KEY, "do": f"sleep 1; echo done > {here}/f"})})
    assert json.loads(said.stdout)["long"] == "running" and not (here / "f").exists()
    assert ended()["exit_code"] == 0 and (here / "f").read_text() == "done\n"


def test_the_guard_and_the_hold_are_asked_before_it_starts(here, monkeypatch):
    asked = []

    def check(command):
        asked.append(command)
        return SimpleNamespace(allowed=False, reason="not here", rule="r")
    with monkeypatch.context() as m:
        m.setattr(C.guard, "check", check)
        assert start("true")["rule"] == "r" and asked == ["true"]
    for not_one in ("@guarded {}", ""):
        assert start(not_one)["allowed"] is False
    assert not list((here / C.GUARD_DIR).glob("*.running"))
    (here / "hold").touch()
    assert start("true")["held"] is True


def test_one_cut_off_by_a_restart_is_not_called_running(here, monkeypatch):
    start("sleep 2")
    time.sleep(0.2)
    monkeypatch.setattr(C, "_boot", lambda: "another start")
    got = C.run(f"@ended {KEY}")
    assert got["long"] == "lost" and "not known" in got["output"]
    assert C.run("@ended " + "d" * 32)["long"] == "unknown"


@pytest.mark.parametrize("command,long", [
    ("sudo -n apt-get -y upgrade", True), ("apt-get update && apt-get -y dist-upgrade", True), ("DEBIAN_FRONTEND=noninteractive apt-get install -y nginx", True),
    ("sudo -n dnf -y upgrade --security", True), ("pacman -Syu --noconfirm", True), ("vzdump 101 --mode snapshot", True), ("rsync -a /a/ /b/", True),
    ("qmrestore /x.vma.zst 901", True), ("docker compose pull", True), ("softwareupdate -i -a", True),
    ("systemctl restart nginx", False), ("apt-get clean", False), ("qm snapshot 101 before", False), ("zfs list", False), ("docker restart web", False),
    ("ip addr show dev eth0", False), ("journalctl --vacuum-time=7d", False)])
def test_what_takes_long_is_known_by_its_name(command, long):
    assert H.takes_long(command) is long


@pytest.mark.parametrize("wrote,runs", [
    ("qm resize 101 scsi0 +20G", "sudo -n qm resize 101 scsi0 +20G"),
    ("journalctl --vacuum-time=7d && systemctl start nginx", "sudo -n journalctl --vacuum-time=7d && sudo -n systemctl start nginx"),
    ("DEBIAN_FRONTEND=noninteractive apt-get -y upgrade", "sudo -n DEBIAN_FRONTEND=noninteractive apt-get -y upgrade"),
    ("cd /srv; /usr/sbin/zfs snapshot a@b", "cd /srv; sudo -n /usr/sbin/zfs snapshot a@b"),
    ("echo x 2>&1; pct start 3", "echo x 2>&1; sudo -n pct start 3")])
def test_what_only_root_can_do_is_asked_as_root(wrote, runs):
    """`B2917`. Three right changes of two local models ended in “Permission denied” after the person's yes."""
    assert H.as_root(wrote) == runs and H.as_root(runs) == runs


@pytest.mark.parametrize("same", [
    "sudo -n x && qm start 1", "echo 'a; qm start 1'", "docker restart web", "zfs list", "ip addr show", "ufw status", "nft list ruleset",
    "systemctl is-active nginx", "systemctl status nginx", "journalctl -u nginx", "curl -X POST 'http://a/?x=1&qm start 1'", "touch /tmp/a", "echo 'open"])
def test_everything_else_is_left_as_it_was_written(same):
    assert H.as_root(same) == same


def _through(monkeypatch, sent):
    monkeypatch.setattr(H, "_sent", sent)
    monkeypatch.setattr(H, "backend_refusal", lambda *a: None)
    from src import oob, zones
    monkeypatch.setattr(oob, "host_refusal", lambda *a, **k: None)
    monkeypatch.setattr(zones, "host_refusal", lambda *a, **k: None)
    return lambda command: asyncio.run(H.change({"name": "box", "backend": "ssh"}, command))


def test_pantheon_waits_through_a_connection_that_breaks(here, monkeypatch):
    lines = []

    async def sent(host, line, *, root):
        lines.append(line.split()[0])
        if len(lines) in (2, 3):
            return {"error": "The connection was lost.", "exit_code": 255}
        return C.run(line.replace("rsync", "sleep 1; echo"))
    got = _through(monkeypatch, sent)("rsync the lot")
    assert got["exit_code"] == 0 and got["output"].strip() == "the lot" and "long" not in got
    assert lines[0] == "@long" and set(lines[1:]) == {"@ended"}


def test_a_host_set_up_before_it_runs_it_the_way_it_did(here, monkeypatch):
    lines = []

    async def sent(host, line, *, root):
        lines.append(line.split()[0])
        return {"allowed": False, "error": "That is not a guarded change."} if line.startswith("@") else {"allowed": True, "exit_code": 0, "output": "ok"}
    assert _through(monkeypatch, sent)("apt-get -y upgrade")["output"] == "ok" and lines == ["@long", "apt-get"]


def test_one_that_never_reached_the_host_is_not_called_unknown(here, monkeypatch):
    async def sent(host, line, *, root):
        return ({"error": "The connection was lost.", "exit_code": 255} if line.startswith("@long") else
                {"allowed": True, "exit_code": 1, "output": "No job by that name was started here.", "long": "unknown"})
    got = _through(monkeypatch, sent)("apt-get -y upgrade")
    assert "nothing was run" in got["error"] and not got.get("unknown")


def _clock(monkeypatch):
    now, really = [0.0], asyncio.sleep

    async def sleep(seconds, *a):
        now[0] += seconds
        await really(0)
    monkeypatch.setattr(H.asyncio, "sleep", sleep)
    monkeypatch.setattr(H, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    return now


def test_a_machine_that_never_answers_is_not_waited_for_for_two_hours(here, monkeypatch):
    async def sent(host, line, *, root):
        return {"error": "“box” is not reachable: Connection refused.", "exit_code": 1}
    now = _clock(monkeypatch)
    got = _through(monkeypatch, sent)("apt-get -y upgrade")
    assert "Connection refused" in got["error"] and got["unknown"] and now[0] < 90


def test_a_hold_does_not_hide_how_a_job_ended(here, monkeypatch):
    start("sleep 1.5; echo all")
    time.sleep(0.5)         # held before it began, it would not have begun
    (here / "hold").touch()
    assert C.run(f"@ended {KEY}")["long"] == "running" and ended()["output"].strip() == "all"
    assert C.run("@ended " + KEY, also_held=True)["long"] == "ended" and C.run("true")["held"] is True and C.run("@state " + KEY)["held"] is True

    async def sent(host, line, *, root):        # a host set up before it answered while held
        return {"allowed": True, "exit_code": 0, "long": "running"} if line.startswith("@long") else {"allowed": False, "error": C.HELD, "held": True}
    now = _clock(monkeypatch)
    got = _through(monkeypatch, sent)("apt-get -y upgrade")
    assert got["unknown"] and "goes on there by itself" in got["error"] and now[0] < 90


def test_nothing_was_run_is_only_said_once_it_would_have_begun(here, monkeypatch):
    """The connection broke, and the host was slow to begin what it had been sent."""
    asked = []

    async def sent(host, line, *, root):
        if line.startswith("@long"):
            return {"error": "The connection was lost.", "exit_code": 255}
        asked.append(line)
        return ({"allowed": True, "exit_code": 1, "output": "No job", "long": "unknown"} if len(asked) < 3 else
                {"allowed": True, "exit_code": 0, "output": "it ran", "stderr": "", "long": "ended"})
    _clock(monkeypatch)
    assert _through(monkeypatch, sent)("apt-get -y upgrade")["output"] == "it ran"


def test_another_process_with_the_same_number_is_not_the_job(here):
    folder = C._guard_dir()
    going = {"since": time.time(), "until": time.time() + 7200, "boot": C._boot(), "pid": os.getpid()}
    (folder / f"{KEY}.running").write_text(json.dumps({**going, "born": C._born(os.getpid())}))
    assert C.run(f"@ended {KEY}")["long"] == "running"
    if C._born(os.getpid()):
        (folder / f"{KEY}.running").write_text(json.dumps({**going, "born": "1"}))
        assert C.run(f"@ended {KEY}")["long"] == "lost"
