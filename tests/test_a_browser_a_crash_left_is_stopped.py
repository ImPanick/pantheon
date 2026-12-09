# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2503`. A browser a crash left running is stopped at the next start, and
Pantheon's browsers stop with it.

A clean stop stopped Pantheon's own Firefox processes only from `atexit`, and a
crash did not stop them at all: they ran on with nobody driving them, holding
memory and the profile's lock. Now the app's shutdown hook stops them, and the
next start stops any a previous process left, found by the `lock` Firefox
leaves in its profile and only when that process's command line names the
profile and no live Pantheon holds it.

Driven (`Law 20`): real processes stand in for Firefox (a shell whose command
line names the profile, as Firefox's `--profile` does), with a real `lock`
pointing at them, and the real sweep stops them or leaves them.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src import browser_leftovers as bl
from workstation.browser import PROFILE_DIR

ROOT = Path(__file__).resolve().parents[1]
posix_only = pytest.mark.skipif(os.name == "nt", reason="Firefox's lock names no process on Windows")


def _profile(root: Path, account: str) -> Path:
    p = root / account / PROFILE_DIR
    p.mkdir(parents=True)
    return p


def _lock(profile: Path, pid: int) -> None:
    os.symlink(f"127.0.0.1:+{pid}", profile / "lock")


def _orphan(profile: Path) -> int:
    """A process whose parent has gone, whose command line names `profile`, as
    a Firefox whose Pantheon crashed."""
    out = subprocess.run(
        ["sh", "-c", "sh -c 'while :; do sleep 1; done' \"$0\" >/dev/null 2>&1 & echo $!",
         str(profile)], capture_output=True, text=True, timeout=10, start_new_session=True)
    pid = int(out.stdout.strip())
    end = time.monotonic() + 5
    while time.monotonic() < end and bl.parent_of(pid) not in (None, 1) \
            and bl._alive(bl.parent_of(pid) or 0) and "sh" in (bl.command_line(bl.parent_of(pid)) or ""):
        time.sleep(0.05)
    return pid


def _gone(pid: int, within: float = 8.0) -> bool:
    end = time.monotonic() + within
    while time.monotonic() < end:
        if not bl._alive(pid):
            return True
        time.sleep(0.1)
    return False


@posix_only
def test_a_browser_left_by_a_crash_is_stopped(tmp_path):
    root = tmp_path / "browser"
    profile = _profile(root, "ann")
    pid = _orphan(profile)
    try:
        _lock(profile, pid)
        assert bl.lock_pid(profile) == pid
        assert bl._alive(pid)
        assert bl.stop_left_behind(root, wait_s=2) == ["ann"]
        assert _gone(pid)
    finally:
        bl._signal(pid, 9)


@posix_only
def test_a_number_now_given_to_another_program_is_left_alone(tmp_path):
    root = tmp_path / "browser"
    profile = _profile(root, "bob")
    other = subprocess.Popen(["sh", "-c", "while :; do sleep 1; done"], start_new_session=True)
    try:
        _lock(profile, other.pid)
        assert bl.stop_left_behind(root, wait_s=1) == []
        assert other.poll() is None, "its command line does not name the profile"
    finally:
        other.kill()
        other.wait()


@posix_only
def test_a_browser_a_live_pantheon_holds_is_left_alone(tmp_path):
    root = tmp_path / "browser"
    profile = _profile(root, "cat")
    # Its parent is this live Python process, as a running Pantheon's would be.
    held = subprocess.Popen(["sh", "-c", "while :; do sleep 1; done", str(profile)],
                            start_new_session=True)
    try:
        _lock(profile, held.pid)
        assert "python" in (bl.command_line(os.getpid()) or sys.executable).lower()
        assert bl.stop_left_behind(root, wait_s=1) == []
        assert held.poll() is None
    finally:
        held.kill()
        held.wait()


@posix_only
def test_a_lock_naming_no_live_process_is_firefoxs_own(tmp_path):
    root = tmp_path / "browser"
    profile = _profile(root, "dan")
    gone = subprocess.Popen(["true"])
    gone.wait()
    _lock(profile, gone.pid)
    assert bl.stop_left_behind(root, wait_s=1) == []
    assert os.path.islink(profile / "lock"), "left for Firefox to clear"


def test_no_profiles_is_nothing(tmp_path):
    assert bl.stop_left_behind(tmp_path / "none") == []


# ── where it runs ────────────────────────────────────────────────────────────


def test_the_shutdown_hook_stops_the_browsers_this_process_started(monkeypatch):
    import src.local_browser as lb
    monkeypatch.setattr(lb, "_host", None)
    assert lb.stop_started() is False, "no host is made to find there is none"
    assert lb._host is None

    stopped = []

    class _Host:
        def stop_all(self):
            stopped.append(True)

    monkeypatch.setattr(lb, "_host", _Host())
    assert lb.stop_started() is True and stopped == [True]


def test_start_up_and_shutdown_are_wired():
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    start = app[app.index("async def _startup_event"):app.index("async def _shutdown_event")]
    stop = app[app.index("async def _shutdown_event"):]
    assert "await asyncio.to_thread(_stop_left_behind)" in start
    assert start.index("_stop_left_behind") < start.index("# Strong refs to fire-and-forget")
    assert "await asyncio.to_thread(_stop_browsers)" in stop
    assert stop.index("_stop_browsers") < stop.index('"Application shutdown complete"')
