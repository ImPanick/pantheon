# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2542` and `B2543` — what the owner's agent got wrong about its own
workstation, told to it where it looks.

Panick (2026-12-12), an agent log: `jest-cli` "cut off at line 18", "npm
cache corrupted", jest installed again and again; then nginx in its image
answered 403 because the copied files were `rw-rw----`.

Measured here before this change: `npm install jest@29` in a fresh
workstation project, run to the end, gives 267 packages and a working
`jest-cli` 29.7.0 whose `build/index.js` is 19 lines and 374 bytes, read
whole through the daemon. Nothing was cut; the agent read `node_modules`
while its background install was still unpacking it. And `rw-rw----` is the
workstation's own umask (`B1424`), kept: the agent is told what its
Dockerfile needs instead.
"""
from types import SimpleNamespace

import pytest

from src.agent_tools import workstation_tools as wt


def _jobs(monkeypatch, rows):
    from src import bg_jobs
    monkeypatch.setattr(bg_jobs, "list_for_session", lambda sid: rows if sid == "s1" else [])


def test_a_running_job_is_named_where_the_agent_looks(monkeypatch):
    from src import bg_jobs
    _jobs(monkeypatch, [
        {"id": "j1", "status": "running", "where": bg_jobs.WORKSTATION, "command": "npm install jest@29\n"},
        {"id": "j2", "status": "done", "where": bg_jobs.WORKSTATION, "command": "npm ci"},
        {"id": "j3", "status": "running", "where": "server", "command": "sleep 99"},
    ])
    note = wt._still_running_note("s1")
    assert "`npm install jest@29` (job j1)" in note
    assert "j2" not in note and "j3" not in note
    assert "can look missing or cut short until it ends" in note
    assert "do not judge them, delete them or start the job again yet" in note
    assert "Its full result comes to you when it finishes." in note


def test_no_running_job_no_note_and_a_blank_command_does_not_break_it(monkeypatch):
    from src import bg_jobs
    _jobs(monkeypatch, [])
    assert wt._still_running_note("s1") == ""
    _jobs(monkeypatch, [{"id": "j9", "status": "running", "where": bg_jobs.WORKSTATION, "command": ""}])
    assert "(job j9)" in wt._still_running_note("s1")
    many = [{"id": f"j{i}", "status": "running", "where": bg_jobs.WORKSTATION, "command": f"c{i}"}
            for i in range(5)]
    _jobs(monkeypatch, many)
    assert "and 2 more" in wt._still_running_note("s1")


def test_a_broken_job_list_is_never_the_tools_failure(monkeypatch):
    from src import bg_jobs

    def boom(_sid):
        raise RuntimeError("unreadable")
    monkeypatch.setattr(bg_jobs, "list_for_session", boom)
    assert wt._still_running_note("s1") == ""


def test_the_tools_that_look_at_files_carry_the_note():
    assert wt._LOOKS_AT_FILES == {"bash", "python", "read_file", "ls", "glob", "grep"}


@pytest.mark.parametrize("cmd", [
    "docker build -t site .", "cd app && docker buildx build .", "podman build .",
    "nerdctl build -t x .", "docker compose build", "docker-compose up -d --build",
    "podman-compose build web",
])
def test_an_image_build_is_recognised(cmd):
    assert wt._IMAGE_BUILD.search(cmd)


@pytest.mark.parametrize("cmd", [
    "docker run -p 80:80 site", "docker compose up -d", "npm run build", "make build",
    "echo docker", "docker ps",
])
def test_other_commands_are_not(cmd):
    assert not wt._IMAGE_BUILD.search(cmd)


def test_the_image_note_says_the_mode_and_the_fix():
    note = wt.IMAGE_MODES_NOTE
    assert "rw-rw----" in note and "nginx" in note
    assert "RUN chmod -R a+rX" in note and "--chown" in note


def test_both_notes_are_added_by_the_one_function_every_tool_returns_through():
    import inspect
    src = inspect.getsource(wt.run_in_workstation)
    assert "if session_id and tool in _LOOKS_AT_FILES:" in src
    assert "await asyncio.to_thread(_still_running_note, session_id)" in src
    assert 'if tool == "bash" and _IMAGE_BUILD.search(str(content or "")):' in src
    assert "sp.add_note(result, IMAGE_MODES_NOTE)" in src
    # And the note reaches the model: it is the field it reads.
    from src.agent_tools.subprocess_tools import add_note
    r = add_note({"note": "Ran in the workstation."}, wt.IMAGE_MODES_NOTE)
    assert r["note"].startswith("Ran in the workstation. Files made in this workstation")


def test_the_workstation_umask_is_kept():
    from pathlib import Path
    text = (Path(wt.__file__).resolve().parents[2] / "workstation" / "ubuntu.py").read_text(encoding="utf-8")
    assert "0o007" in text
