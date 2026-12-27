# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2920`, `B3060`. An approved command is a job of the machine it runs on: it is not cut off
by a clock, by a connection that breaks or by a Pantheon that ends, and what is said of it is
what the machine says. The owner, 2026-12-26: *"Yes, fix the cut-off"*.

Everything started here is `echo`, `sleep`, `exit` or `true`, in a folder of the test's own."""
from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from netagent import change as C
from src import hosts as H

ROOT = Path(__file__).resolve().parents[1]
KEY = "b" * 32
posix = pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell")
linux = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")


@pytest.fixture()
def here(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(C, "HOLD_PATHS", (tmp_path / "hold",))
    monkeypatch.setattr(C, "_job_folders", lambda: [C._guard_dir()])
    return tmp_path


def sent_as(key, do, wait=0.0):
    return "@long " + base64.b64encode(json.dumps({"id": key, "do": do, "wait": wait}).encode()).decode()


def start(do, key=KEY, wait=0.0):
    return C.run(sent_as(key, do, wait))


def ended(key=KEY, most=10.0):
    ends = time.monotonic() + most
    while time.monotonic() < ends:
        got = C.run(f"@ended {key} 0.5")
        if got.get("long") != "running":
            return got
    raise AssertionError("still running")


def watched(do, key=KEY):
    """A job whose watcher is a thread of this process, so its patience can be set."""
    sheet = C._Sheet.new(key, {"state": "starting", "at": time.monotonic(), "since": time.time(), "boot": C._boot(), "seq": 0, "output": ""})
    threading.Thread(target=C._watch, args=(json.dumps({"path": str(sheet.path), **C.prepared(do)}).encode(),), daemon=True).start()
    return sheet


# ── on the machine ───────────────────────────────────────────────────────────

@posix
def test_no_clock_cuts_it_off_whatever_the_command_is(here, monkeypatch):
    monkeypatch.setattr(C, "TIMEOUT_SECONDS", 1)
    assert start("sleep 1.6; echo all of it")["long"] == "running"
    got = ended()
    assert (got["exit_code"], got["output"].strip()) == (0, "all of it")
    assert C.run("sleep 1.6", timeout=1)["timed_out"] is True       # the same thing as it was
    assert start("exit 7", key="c" * 32, wait=5) | {"ran_for": 0} == {"allowed": True, "stderr": "", "exit_code": 7, "v": 2, "output": "", "asks": "",
                                                                      "ran_for": 0, "long": "ended", "signal": 0, "stopped": False}


@posix
def test_it_goes_on_when_the_connection_that_asked_is_gone(here):
    """As a forced command runs it: that process answers and ends, and the job does not."""
    said = subprocess.run([sys.executable, "-m", "netagent.change"], cwd=ROOT, capture_output=True, text=True, timeout=20, env={
        **os.environ, "HOME": str(here), "SSH_ORIGINAL_COMMAND": sent_as(KEY, f"sleep 1; echo done > {here}/f")})
    assert json.loads(said.stdout)["long"] == "running" and not (here / "f").exists()
    assert ended()["exit_code"] == 0 and (here / "f").read_text() == "done\n"


@posix
def test_one_name_is_one_job_for_good(here):
    f = here / "f"
    assert start(f"echo once >> {f}", wait=5)["long"] == "ended"
    assert start(f"echo once >> {f}", wait=5)["allowed"] is False
    assert C.run(f"@done {KEY}")["long"] == "cleared" and (here / C.GUARD_DIR / f"{KEY}.job").stat().st_size == 1, "what it said is gone, its name is not"
    assert C.run(f"@ended {KEY}")["long"] == "cleared" and start(f"echo once >> {f}")["allowed"] is False
    late = "d" * 32
    assert C.run(f"@ended {late}")["long"] == "unknown"
    assert C.run(f"@never {late}")["long"] == "never" and start(f"echo once >> {f}", key=late)["allowed"] is False
    assert C.run(f"@never {KEY}")["long"] == "cleared" and f.read_text() == "once\n"


@posix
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
    assert C.run("@long nonsense!")["allowed"] is False and C.run("@ended ../../x")["allowed"] is False and C.run("@stop")["allowed"] is False
    assert C.run(C.WATCH).get("long") is None, "the watcher is not a thing to be sent"
    assert not list((here / C.GUARD_DIR).glob("*.job")) if (here / C.GUARD_DIR).exists() else True
    (here / "hold").touch()
    assert start("true")["held"] is True


@posix
def test_a_hold_hides_nothing_of_a_job_and_lets_it_be_stopped(here):
    start("echo begun; sleep 30")
    time.sleep(0.5)         # held before it began, it would not have begun
    (here / "hold").touch()
    assert C.run(f"@ended {KEY}", also_held=True)["long"] == "running" and C.run("true")["held"] is True and C.run("@state " + KEY)["held"] is True
    assert C.run(f"@stop {KEY}")["long"] == "running"
    got = ended()
    assert got["stopped"] and got["signal"] == signal.SIGTERM and got["output"] == "begun\n"


@posix
def test_what_it_says_is_there_as_it_says_it(here):
    start("echo one; sleep 1.5; echo two")
    first = C.run(f"@ended {KEY} 5 0")
    assert first["long"] == "running" and first["output"] == "one\n"
    then = C.run(f"@ended {KEY} 5 {first['seq']}")
    assert (then["long"], then["output"]) == ("ended", "one\ntwo\n")


def test_however_much_it_says_the_beginning_and_the_latest_are_kept():
    said = C._Said()
    said.add(b"Reading package lists\n\x1b[1mDone\x1b[0m\n")
    for n in range(40):
        said.add(f"\r{n * 2}% of the image".encode())
    said.add(b"\rpulled\r\n")
    for n in range(200_00):
        said.add(b"line %d\n" % n)
    said.add("half a l\u00edne".encode())
    text = said.text()
    assert text.startswith("Reading package lists\nDone\npulled\nline 0\n") and text.endswith("line 19999\nhalf a l\u00edne")
    assert "characters left out]" in text and len(text) < C.SAID_FIRST + C.SAID_LAST + 200
    endless = C._Said()
    for _ in range(50):
        endless.add(b"x" * 65536)
    assert len(endless.text()) <= C.SAID_LAST


@pytest.mark.parametrize("said,asks", [
    ("Do you want to continue? [Y/n] ", True), ("*** nginx.conf (Y/I/N/O/D/Z) [default=N] ? ", True), ("Are you sure (yes/no)?", True),
    ("Enter the new value: ", True), ("[sudo] password for ada: ", True), ("Press ENTER to go on", True), ("Overwrite?", True), ("Proceed (y/N)\n", True),
    ("Copying the disk: ", False), ("Progress: [ 50%]", False), ("[Connecting to deb.example.org]", False), ("Is it up? Yes.\n", False), ("done\n", False), ("", False)])
def test_a_question_nobody_can_answer_is_known_for_one(said, asks):
    one = C._Said()
    one.add(b"before\n" + said.encode())
    assert bool(one.question()) is asks


@posix
def test_one_that_waits_for_an_answer_is_named_while_it_waits(here, monkeypatch):
    monkeypatch.setattr(C, "ASKS_AFTER_SECONDS", 0.5)
    real, now = time.monotonic, [0.0]
    monkeypatch.setattr(C, "time", SimpleNamespace(monotonic=lambda: real() + now[0], time=time.time, sleep=time.sleep))
    watched("printf 'Restart services now? [Y/n] '; sleep 30")
    time.sleep(0.6)
    for _ in range(3):      # it is looked at every few seconds
        now[0] += 6
        time.sleep(0.8)
    got = C.run(f"@ended {KEY}")
    assert got["long"] == "running" and got["asks"] == "Restart services now? [Y/n]"
    C.run(f"@stop {KEY}")
    assert ended()["stopped"]


@posix
def test_one_that_ended_at_a_question_says_which(here):
    """Its input is empty, so most that ask give up at once."""
    got = start("printf 'Replace the file? [y/N] '; read answer || exit 3", wait=5)
    assert got["exit_code"] == 3 and got["asks"] == "Replace the file? [y/N]"


@posix
def test_stopping_ends_all_it_started_and_waits_until_it_has(here, monkeypatch):
    monkeypatch.setattr(C, "STOP_SECONDS", 1.0)
    watched(f"trap '' TERM; (trap '' TERM; echo $$ > {here}/pid; sleep 41) & sleep 41; sleep 41")
    time.sleep(0.6)
    assert C.run(f"@stop {KEY} 0")["long"] == "running"
    time.sleep(0.4)
    assert C.run(f"@ended {KEY}")["stopping"] is True, "it is asked first, and not said to be over yet"
    got = ended()
    assert got["stopped"] and got["signal"] == signal.SIGKILL
    left = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    assert "sleep 41" not in left


@linux
def test_what_it_let_go_in_the_background_is_ended_with_it(here):
    """Its parent is gone, so it hangs on nothing of the job any more, and works on."""
    log = here / "log"
    start(f"(while :; do echo tick >> {log}; sleep 0.1; done &); sleep 43")
    time.sleep(0.6)
    C.run(f"@stop {KEY}")
    assert ended()["stopped"]
    had = log.read_text()
    time.sleep(0.5)
    assert had and log.read_text() == had


@linux
def test_one_whose_shell_was_killed_is_not_over_while_the_rest_works(here):
    """As a machine short of memory ends one process of many."""
    start(f"sleep 2.5; echo $? > {here}/never &\n(sleep 2; echo late > {here}/f) & kill -9 $$")
    time.sleep(1.2)
    assert C.run(f"@ended {KEY}")["long"] == "running"
    got = ended()
    assert got["signal"] == signal.SIGKILL and (here / "f").read_text() == "late\n"


@posix
def test_a_name_is_there_whole_or_not_at_all(here, monkeypatch):
    """With a slow disk the first look came before the first word, and read as “it never started”."""
    synced, looks = os.fsync, []

    def slow(fd):
        looks.append(C.run(f"@ended {KEY}")["long"])
        synced(fd)
    monkeypatch.setattr(C.os, "fsync", slow)
    start("true", wait=5)
    assert set(looks[:2]) == {"unknown"} and "never" not in looks
    assert not list(C._guard_dir().glob("*.new"))
    monkeypatch.undo()
    monkeypatch.setenv("HOME", str(here))
    monkeypatch.setattr(C, "_job_folders", lambda: [C._guard_dir()])
    sheet = C._Sheet.find(KEY)
    sheet.path.write_bytes(b"\0" * (C._HEAD + 2 * C._COPY))
    got = C.run(f"@ended {KEY}")
    assert got.get("long") is None and got["v"] == 2, "what can't be read is not said to be anything"


@posix
def test_a_stop_that_comes_first_keeps_it_from_starting(here):
    assert C.run(f"@stop {KEY}")["long"] == "never" and start("true")["allowed"] is False
    assert C.run(f"@stop {KEY}")["long"] == "never" and C.run(f"@ended {KEY}")["long"] == "never", "and it stays so"
    start("sleep 3", key="d" * 32)
    began = time.monotonic()
    assert C.run("@ended " + "d" * 32 + " nan")["long"] == "running" and time.monotonic() - began < 1


@linux
def test_what_may_not_be_ended_is_said_and_not_called_over(here, monkeypatch):
    monkeypatch.setattr(C, "STOP_SECONDS", 0.2)
    real, ahead = time.monotonic, [0.0]
    monkeypatch.setattr(C, "time", SimpleNamespace(monotonic=lambda: real() + ahead[0], time=time.time, sleep=time.sleep))
    job = here / "job"

    def kill(pid, sig):         # as another account's process answers
        if sig and pid != int(job.read_text()):
            raise PermissionError()
        os_kill(pid, sig)
    os_kill = os.kill
    sheet = watched(f"echo $$ > {job}; sleep 42; true")
    time.sleep(0.6)
    monkeypatch.setattr(C.os, "kill", kill)
    monkeypatch.setattr(C.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=""))
    sheet.ask_to_stop()
    for _ in range(4):
        time.sleep(0.7)
        ahead[0] += 20
    got = C._stands(sheet.read())
    assert got["long"] == "running" and got["cant_stop"], got
    monkeypatch.undo()
    for pid in C._tree([p for p, *_ in C._processes()]):
        try:
            if b"sleep\x0042" in Path(f"/proc/{pid}/cmdline").read_bytes():
                os_kill(pid, signal.SIGKILL)
        except OSError:
            continue


@linux
def test_one_cut_off_by_a_restart_is_not_called_running(here, monkeypatch):
    start("echo begun; sleep 3")
    time.sleep(1.4)
    monkeypatch.setattr(C, "_boot", lambda: "another start")
    got = C.run(f"@ended {KEY}")
    assert got["long"] == "lost" and got["restarted"] and got["output"] == "begun\n", "as far as it was heard"
    assert C.run("@ended " + "d" * 32)["long"] == "unknown"


@linux
def test_ending_the_watcher_ends_neither_the_job_nor_the_truth(here):
    start("sleep 2; true")
    time.sleep(0.5)
    state = C._Sheet.find(KEY).read()
    os.kill(state["pid"], signal.SIGKILL)
    time.sleep(0.2)
    got = C.run(f"@ended {KEY}")
    assert got["long"] == "running" and got["unwatched"]
    time.sleep(2)
    got = C.run(f"@ended {KEY}")
    assert got["long"] == "lost" and not got["restarted"], "it ended, and nobody saw how"


@linux
def test_a_machine_that_shuts_down_writes_down_how_its_jobs_ended(here):
    """A shutdown asks every process to end: the watcher stays until the job has."""
    start("echo begun; sleep 30")
    time.sleep(0.5)
    state = C._Sheet.find(KEY).read()
    os.kill(state["pid"], signal.SIGTERM)
    os.killpg(state["job_pid"], signal.SIGTERM)
    got = ended()
    assert (got["long"], got["signal"], got["stopped"], got["output"]) == ("ended", signal.SIGTERM, False, "begun\n")


@linux
def test_another_process_with_the_same_number_is_not_the_job(here):
    sheet = C._Sheet.new(KEY, {"state": "running", "at": time.monotonic(), "since": time.time(), "boot": C._boot(), "seq": 1, "output": "", "pid": os.getpid(),
                               "born": C._born(os.getpid())})
    assert C.run(f"@ended {KEY}")["long"] == "running"
    sheet.write({**sheet.read(), "n": 2, "born": "1"})
    assert C.run(f"@ended {KEY}")["long"] == "lost"


@posix
def test_a_full_disk_neither_stops_a_job_nor_loses_its_end(here, monkeypatch):
    """The room its end is written in is taken before it starts. Where even that is not there it
    is kept in memory: clearing a full disk is what a job is for."""
    memory = here / "memory"
    memory.mkdir()
    monkeypatch.setattr(C, "_job_folders", lambda: [here / "full", memory])
    assert start("echo cleared", wait=5)["output"] == "cleared\n" and (memory / f"{KEY}.job").exists()
    assert start("echo cleared")["allowed"] is False
    size = (memory / f"{KEY}.job").stat().st_size
    sheet = C._Sheet.find(KEY)
    assert sheet.write({"n": 9, "state": "ended", "output": "é\"\n" * 5000, "seq": 1}, sure=True) and sheet.path.stat().st_size == size, "never more than it took"
    tries = []

    def note(**end):
        tries.append(end)
        return len(tries) > 2
    monkeypatch.setattr(C.time, "sleep", lambda s: None)
    C._write_end(note, exit_code=0)
    assert len(tries) == 3 and tries[-1] == {"sure": True, "state": "ended", "exit_code": 0}


def test_a_write_cut_off_in_the_middle_leaves_the_one_before(here):
    sheet = C._Sheet.new(KEY, {"state": "running", "seq": 1})
    sheet.write({"n": 2, "state": "running", "seq": 2})
    sheet.write({"n": 3, "state": "running", "seq": 3})
    assert sheet.read()["seq"] == 3
    with open(sheet.path, "r+b") as f:
        f.seek(C._HEAD + C._COPY + 80)
        f.write(b"half")
    assert sheet.read()["seq"] == 2


@posix
def test_a_gate_from_before_jobs_runs_nothing_of_what_it_is_sent(here):
    """Such a gate hands the line to its shell, and a shell runs `$(...)` inside the quotes of JSON."""
    do = f"echo $(touch {here}/ran)"
    subprocess.run(["/bin/sh", "-c", sent_as(KEY, do)], capture_output=True)
    assert not (here / "ran").exists()
    subprocess.run(["/bin/sh", "-c", "@long " + json.dumps({"id": KEY, "do": do})], capture_output=True)
    assert (here / "ran").exists(), "which is why it is not sent that way"


@posix
def test_the_network_agent_starts_it_by_its_own_rules(here):
    from netagent import execute as X
    on = X.ExecPolicy(enabled=True, cwd=str(here))

    def go(policy, do, key):
        return C.guarded(sent_as(key, do, 5), lambda *a: {}, detach=False, prepare=lambda c: X.prepared(c, policy=policy))
    assert go(on, "pwd", KEY)["output"].strip() == os.path.realpath(here)
    assert go(X.ExecPolicy(enabled=False), "pwd", "e" * 32)["refused_by"] == "not-enabled"
    assert C.run("@ended " + "e" * 32)["long"] == "unknown", "a refusal takes no name"


@posix
@pytest.mark.parametrize("kills,kept,wrote", [("b true", 'as 2 "root" "pantheon-change"', "KillExcludeUsers=root pantheon-change pantheon-root"), ("b false", "", None), ("", "", None)])
def test_a_machine_that_ends_what_a_login_started_leaves_its_jobs(tmp_path, kills, kept, wrote):
    """systemd's `KillUserProcesses=yes` would end a job with the connection that asked for it."""
    from src import host_ssh as S
    (tmp_path / "bin").mkdir()
    for name, does in (("busctl", f"case \"$*\" in *KillUserProcesses) echo '{kills}';; *) echo '{kept}';; esac"), ("systemctl", f'echo "$*" >> {tmp_path}/told')):
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    lines = S._jobs_stay(("pantheon-change", "pantheon-root")).replace("/etc/", f"{tmp_path}/etc/")
    subprocess.run(["/bin/sh", "-euc", lines], check=True, env={**os.environ, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}"})
    conf = tmp_path / "etc/systemd/logind.conf.d/60-pantheon.conf"
    assert (conf.read_text().splitlines()[-1] if conf.exists() else None) == wrote
    assert (tmp_path / "told").exists() is bool(wrote)


# ── as root ──────────────────────────────────────────────────────────────────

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
