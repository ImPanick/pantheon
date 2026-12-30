# SPDX-License-Identifier: AGPL-3.0-or-later
"""With more than one copy of Pantheon, what one is running is its own.

A background job is a process of the copy that started it, and a step of an
agent's turn runs in the copy that serves the chat. Another copy cannot see
either, so it neither ends them nor speaks for them: it does not call a
running job dead, does not continue a chat a second time when the job ends,
and does not tell a chat that its running step was cut off. What a copy that
has stopped leaves behind is looked after by the copy that leads.
"""
import json
import os
import shlex
import sys
from pathlib import Path
from datetime import timedelta

import pytest

import core.database as cdb
from src import bg_jobs, leader, step_ledger
from tests.test_a_copy_leads_only_while_its_lease_runs import two_copies  # noqa: F401


@pytest.fixture
def copies(two_copies, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bg_jobs, "_JOBS_DIR", tmp_path / "bg_jobs")
    monkeypatch.setattr(bg_jobs, "_STORE", tmp_path / "bg_jobs.json")

    def be(name, *, leads=False):
        """From here on this process is the copy called `name`."""
        monkeypatch.setattr(leader, "REPLICA_ID", name)
        monkeypatch.setattr(leader, "_state", {"leader": leads, "until": None})
        monkeypatch.setattr(step_ledger, "BOOT_ID", f"boot-of-{name}")
        leader._say_here(name)
    be.session = two_copies
    return be


def _stops(session, name):
    leader._give_up(name)
    with session() as db:
        assert db.get(cdb.LeaderLease, leader.COPY + name) is None


def _a_job_of(name, *, pid):
    with open(bg_jobs._STORE, "w", encoding="utf-8") as f:
        json.dump({"j1": {
            "id": "j1", "session_id": "chat", "command": "make", "status": "running", "pid": pid,
            "started_at": __import__("time").time(), "ended_at": None, "exit_code": None,
            "max_runtime_s": 3600, "followed_up": False, "copy": name,
            "log_path": str(bg_jobs._JOBS_DIR / "j1.log"),
            "exit_path": str(bg_jobs._JOBS_DIR / "j1.exit")}}, f)


#: No process of this machine has it, as another copy's pid has none here.
ELSEWHERE = 2 ** 22 + 12345


@pytest.mark.parametrize("finished_before_return", [False, True], ids=["running", "already-reaped"])
def test_a_job_names_the_copy_that_started_it(copies, tmp_path, monkeypatch, finished_before_return):
    copies("copy-a")
    # Keep the real process owner: its destructor/poll may already have reaped
    # a quick child, so a second raw waitpid is not valid cleanup.
    popen = bg_jobs.subprocess.Popen
    processes = []

    def spawn(*args, **kwargs):
        proc = popen(*args, **kwargs)
        processes.append(proc)
        return proc

    monkeypatch.setattr(bg_jobs.subprocess, "Popen", spawn)
    release = tmp_path / "release-child"
    command = "true"
    if finished_before_return:
        save = bg_jobs._save

        def save_after_exit(jobs):
            assert processes[0].wait(timeout=10) == 0
            save(jobs)

        monkeypatch.setattr(bg_jobs, "_save", save_after_exit)
    else:
        # A file gate, not scheduling luck, keeps the child alive until cleanup.
        code = ("import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); "
                "deadline=time.monotonic()+10\n"
                "while not p.exists() and time.monotonic()<deadline: time.sleep(.005)\n"
                "sys.exit(0 if p.exists() else 2)")
        command = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)} {shlex.quote(str(release))}"
    rec = bg_jobs.launch(command, "chat", cwd=str(tmp_path))
    [proc] = processes
    try:
        assert rec["pid"] == proc.pid
        assert proc.poll() == (0 if finished_before_return else None)
        assert bg_jobs._load()[rec["id"]]["copy"] == "copy-a"
    finally:
        release.touch()
        assert proc.wait(timeout=10) == 0
    assert Path(rec["exit_path"]).read_text().strip() == "0"


def test_another_copys_running_job_is_not_called_dead(copies):
    copies("copy-a")
    _a_job_of("copy-a", pid=ELSEWHERE)
    copies("copy-b", leads=True)
    assert bg_jobs.pending_followups() == []
    assert bg_jobs.get("j1")["status"] == "running"
    assert bg_jobs.kill("j1")["not_signalled"] == bg_jobs.UNVERIFIABLE
    assert bg_jobs.get("j1")["status"] == "running", "and not said to be stopped"


def test_a_finished_job_continues_its_chat_on_one_copy(copies):
    copies("copy-a")
    _a_job_of("copy-a", pid=ELSEWHERE)
    bg_jobs._JOBS_DIR.mkdir(exist_ok=True)
    (bg_jobs._JOBS_DIR / "j1.exit").write_text("0\n")
    copies("copy-b", leads=True)
    assert bg_jobs.pending_followups() == []
    copies("copy-a")
    assert [r["id"] for r in bg_jobs.pending_followups()] == ["j1"]


def test_a_stopped_copys_job_is_the_leaders_to_end(copies):
    copies("copy-a")
    _a_job_of("copy-a", pid=os.getpid())        # a number that is another program's here
    _stops(copies.session, "copy-a")
    copies("copy-c")
    assert bg_jobs.pending_followups() == [], "a copy that does not lead leaves it"
    copies("copy-b", leads=True)
    [ended] = bg_jobs.pending_followups()
    assert ended["status"] == "failed" and ended["died"] is True


def test_a_step_another_copy_is_running_is_not_said_to_be_cut_off(copies):
    copies("copy-a")
    intent = step_ledger.begin("send_email", session_id=None, owner="alice")
    assert intent
    copies("copy-b", leads=True)
    assert step_ledger.sweep_interrupted()["closed"] == 0
    _stops(copies.session, "copy-a")
    assert step_ledger.sweep_interrupted()["closed"] == 1


def test_a_step_that_names_no_copy_is_given_an_hour(copies, monkeypatch):
    copies("copy-a")
    monkeypatch.setattr(step_ledger, "_this_copy", dict)       # an older Pantheon wrote it
    assert step_ledger.begin("send_email", session_id=None, owner="alice")
    copies("copy-b", leads=True)
    from src.utc_clock import utcnow_naive
    assert step_ledger.sweep_interrupted()["closed"] == 0
    assert step_ledger.sweep_interrupted(now=utcnow_naive() + timedelta(hours=2))["closed"] == 1
