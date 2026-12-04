# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2340` — a failed command says what its exit code means, why, and what to try.

A failed command ended on a red card and one line, ``Exited 127``. The owner's
ask (2026-12-03): *"When a task fails, can we do more than just give 'exit'
code? An explanation of why the task failed, and what the exit code means."*
His screenshot was the workstation's ``sh: 1: /home/pw-…: not found`` over
``Exited 127``.

Covered here, each against the real code it names (`Law 20`):

  * the explainer itself (`src/failure_explain.py`): POSIX codes, signals,
    Windows crash codes, and the error lines that name a cause;
  * the dispatcher (`execute_tool_block`) attaching it to a real failed `bash`;
  * the text the model reads back (`format_tool_result`), so a retry fixes the
    cause rather than repeating the call;
  * the live `tool_output` event and its persisted twin, which must agree
    (`B686`'s lesson), on the main path and the approval replay;
  * the card (`toolOutputPanesHtml`), drawn by node from the real module;
  * the background job's follow-up text and ``/api/shell/exec``.
"""
from __future__ import annotations

import pytest

import src.tool_execution as te
from src import bg_jobs
from src.failure_explain import (FAILURE_KEY, explain_failure, failure_fields,
                                 failure_for_result, failure_text)
from test_the_agents_hands_are_in_the_workstation import (  # noqa: F401 — fixtures
    _call, people, settings,
)
from test_the_error_stream_survives import _panes, sandbox  # noqa: F401 — fixture
from test_tool_effect_wire import _approved_run, _first, _persisted, _run

SCREENSHOT = "sh: 1: /home/pw-panick-ce7a/build.sh: not found\n"


# ── the explainer ─────────────────────────────────────────────────────────────


def test_the_owners_screenshot_is_explained():
    f = explain_failure(127, stderr=SCREENSHOT, command="/home/pw-panick-ce7a/build.sh")
    assert f["meaning"] == "Command not found"
    assert "/home/pw-panick-ce7a/build.sh" in f["cause"]
    # A path that "is not found" on Linux is as often a script saved on Windows
    # (CRLF) as a missing file, and this owner tests from Windows.
    assert "CRLF" in f["cause"]
    assert f["evidence"] == SCREENSHOT.strip()
    assert "ls -l" in f["next"]


@pytest.mark.parametrize("stderr, name", [
    ("bash: line 1: jq: command not found\n", "jq"),
    ("bash: jq: command not found\n", "jq"),
    ("zsh: command not found: jq\n", "jq"),
    ("'jq' is not recognized as an internal or external command,\n", "jq"),
    ("jq : The term 'jq' is not recognized as the name of a cmdlet, function\n", "jq"),
])
def test_every_shells_not_found_names_the_command(stderr, name):
    f = explain_failure(127, stderr=stderr)
    assert f["meaning"] == "Command not found"
    assert f"`{name}`" in f["cause"]
    assert f"command -v {name}" in f["next"]


def test_a_script_saved_with_windows_line_endings_says_so():
    f = explain_failure(127, stderr="/usr/bin/env: 'python3\r': No such file or directory\n")
    assert "Windows line endings" in f["cause"] and "dos2unix" in f["next"]


def test_a_missing_python_module_names_what_to_install():
    tb = ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
          "    import yaml\nModuleNotFoundError: No module named 'yaml'\n")
    f = explain_failure(1, stderr=tb)
    assert f["meaning"] == "A Python module is missing"
    assert "pip install pyyaml" in f["next"], "the import name is not the package name"


def test_an_uncaught_python_exception_is_named():
    tb = "Traceback (most recent call last):\n  File \"x.py\", line 3\nKeyError: 'name'\n"
    f = explain_failure(1, stderr=tb)
    assert f["meaning"] == "Python raised KeyError" and f["evidence"] == "KeyError: 'name'"


def test_a_line_that_only_says_error_is_not_called_python():
    f = explain_failure(1, stderr="Error: config file is empty\n")
    assert "Python" not in f["meaning"]
    # Nothing recognised, so the program's own last error line is the evidence.
    assert f["evidence"] == "Error: config file is empty"


@pytest.mark.parametrize("code, signal, word", [
    (137, "SIGKILL", "memory"), (-9, "SIGKILL", "memory"),
    (139, "SIGSEGV", "segmentation"), (134, "SIGABRT", "Aborted"),
    (143, "SIGTERM", "Terminated"), (130, "SIGINT", "Interrupted"),
])
def test_a_signal_is_named_from_either_spelling(code, signal, word):
    f = explain_failure(code)
    assert f["signal"] == signal and word.lower() in (f["meaning"] + f["cause"]).lower()


def test_the_out_of_memory_killer_is_named_from_the_shells_last_line():
    f = explain_failure(137, stderr="Killed\n")
    assert f["signal"] == "SIGKILL" and "memory" in f["cause"]


def test_a_timeout_is_a_timeout_whatever_the_output_last_said():
    # The command's last line before it was stopped is not why it ended.
    f = explain_failure(124, stderr="curl: (7) Failed to connect: Connection refused\n")
    assert f["meaning"] == "Timed out" and "time limit" in f["cause"]
    assert "evidence" not in f


@pytest.mark.parametrize("code", [0xC0000135, -1073741515])
def test_a_windows_crash_code_is_read_signed_or_unsigned(code):
    f = explain_failure(code)
    assert f["signal"] == "0xC0000135" and "DLL" in f["meaning"]


@pytest.mark.parametrize("stderr, meaning", [
    ("curl: (6) Could not resolve host: exampel.com\n", "Network: name lookup failed"),
    ("curl: (22) The requested URL returned error: 404\n", "HTTP error 404"),
    ("fatal: not a git repository (or any of the parent directories): .git\n", "Not a git repository"),
    ("E: Unable to locate package foobarx\n", "Package not found"),
    ("cp: cannot stat 'a.txt': No such file or directory\n", "File or folder not found"),
    ("OSError: [Errno 28] No space left on device\n", "Disk full"),
    ("Cannot connect to the Docker daemon at unix:///var/run/docker.sock.\n", "Docker is not running"),
    ("error: externally-managed-environment\n", "pip refused to install system-wide"),
])
def test_a_named_cause_is_read_from_the_error_line(stderr, meaning):
    assert explain_failure(1, stderr=stderr)["meaning"] == meaning


def test_the_last_error_wins_over_an_earlier_one():
    err = "warning: retrying\nbash: line 1: jq: command not found\n"
    assert "`jq`" in explain_failure(127, stderr=err)["cause"]


def test_stderr_is_read_before_stdout():
    f = explain_failure(1, stderr="ModuleNotFoundError: No module named 'requests'",
                        stdout="Connection refused in an earlier log line")
    assert f["meaning"] == "A Python module is missing"


def test_grep_finding_nothing_is_not_called_a_failure():
    f = explain_failure(1, command="grep -r needle src/")
    assert f["not_an_error"] is True and f["meaning"] == "No match"
    # In a pipeline the code is the last command's, so the first word says nothing.
    assert "not_an_error" not in explain_failure(1, command="grep x f | wc -l")
    # And grep that did fail wrote to stderr.
    assert "not_an_error" not in explain_failure(1, stderr="grep: f: No such file or directory",
                                                 command="grep x f")


@pytest.mark.parametrize("code", [0, None, True, "", "boom", 1.5, float("nan")])
def test_nothing_that_is_not_a_failing_code_is_explained(code):
    assert explain_failure(code, stderr="bash: jq: command not found") is None


def test_the_evidence_is_one_line_and_capped():
    f = explain_failure(1, stderr="x" * 5000 + ": No such file or directory\n")
    assert "\n" not in f["evidence"] and len(f["evidence"]) <= 220


def test_a_tool_that_said_why_in_words_is_left_alone():
    # `write_file: not found` is already the explanation; "code 1 is generic"
    # under it would only say less.
    assert failure_for_result({"error": "write_file: x: not found", "exit_code": 1}) is None
    assert failure_for_result({"error": "refused", "exit_code": 1, "blocked": True,
                               "stderr": "x"}) is None
    assert failure_fields({"output": "", "stderr": SCREENSHOT, "exit_code": 127})[FAILURE_KEY]


# ── the dispatcher and the model ──────────────────────────────────────────────


def test_a_real_failed_command_carries_its_explanation(settings, people, tmp_path):
    _desc, r = _call("bash", "definitely_not_a_command_b2340", "boss", workspace=str(tmp_path))
    assert r["exit_code"] == 127, r
    f = r[FAILURE_KEY]
    assert f["meaning"] == "Command not found" and "`definitely_not_a_command_b2340`" in f["cause"]


def test_a_real_command_that_worked_carries_nothing(settings, people, tmp_path):
    _desc, r = _call("bash", "echo fine", "boss", workspace=str(tmp_path))
    assert r["exit_code"] == 0 and FAILURE_KEY not in r


def test_a_grep_that_found_nothing_is_said_to_be_an_answer(settings, people, tmp_path):
    _desc, r = _call("bash", "grep -q zzz_b2340 /dev/null", "boss", workspace=str(tmp_path))
    assert r["exit_code"] == 1 and r[FAILURE_KEY]["not_an_error"] is True


def test_a_tool_that_takes_its_command_as_json_is_read_by_its_command():
    # `host_shell` and `shell_with_login` take `{"command": ...}`; the first word
    # of the JSON text is not the command.
    from src.agent_tools import ToolBlock
    assert te._failure_command(ToolBlock("host_shell", '{"command": "grep x f"}')) == "grep x f"
    assert te._failure_command(ToolBlock("bash", "grep x f")) == "grep x f"
    assert te._failure_command(ToolBlock("python", '{"code": "1/0"}')) is None


def test_the_model_reads_why_and_what_to_try_and_not_a_json_copy():
    result = {"output": SCREENSHOT, "stdout": "", "stderr": SCREENSHOT, "exit_code": 127}
    result.update(failure_fields(result, "/home/pw-panick-ce7a/build.sh"))
    text = te.format_tool_result("bash: /home/pw-panick-ce7a/build.sh", result)
    assert "**why it failed:** Command not found." in text
    assert "**try next:**" in text and "ls -l" in text
    assert '"failure"' not in text, "the explanation is echoed as raw JSON too"


def test_a_success_reads_as_it_always_did():
    text = te.format_tool_result("bash: echo hi", {"output": "hi", "exit_code": 0})
    assert "why it failed" not in text


# ── the live card and the reloaded one agree (`B686`) ─────────────────────────


def _failed(cmd: str = "jq . x") -> dict:
    r = {"output": "bash: line 1: jq: command not found", "stdout": "",
         "stderr": "bash: line 1: jq: command not found", "exit_code": 127}
    r.update(failure_fields(r, cmd))   # what `execute_tool_block` attaches
    return r


def test_the_streamed_card_and_the_reloaded_one_carry_the_same_reason(monkeypatch):
    events = _run(monkeypatch, ["```bash\njq . x\n```"], relevant_tools={"bash"},
                  results={"bash": _failed()})
    live = _first(events, "tool_output")[FAILURE_KEY]
    saved = _persisted(events)[0][FAILURE_KEY]
    assert live == saved and live["meaning"] == "Command not found"


def test_the_approval_replay_carries_it_on_both_events(monkeypatch):
    events = _approved_run(monkeypatch, tool_name="bash", content="jq . x",
                           results={"bash": _failed()})
    live = _first(events, "tool_output")
    saved = _persisted(events)
    assert live[FAILURE_KEY]["meaning"] == "Command not found", live
    assert live[FAILURE_KEY] == saved[0][FAILURE_KEY]


# ── the card ──────────────────────────────────────────────────────────────────


def test_the_card_says_why_under_the_exit_line(sandbox):
    html = _panes(sandbox, _failed())
    assert "Exited 127 · Command not found" in html
    assert 'class="agent-thread-exit-why"' in html
    assert "<code>jq</code>" in html, "the command is not set as code"
    assert ">Try</span>" in html


def test_a_card_from_before_the_explainer_reads_as_it_did(sandbox):
    html = _panes(sandbox, {"output": "x", "exit_code": 127})
    assert "Exited 127</div>" in html and "agent-thread-exit-why" not in html


def test_a_half_filled_reason_is_not_drawn(sandbox):
    html = _panes(sandbox, {"output": "x", "exit_code": 127, "failure": {"meaning": "x"}})
    assert "agent-thread-exit-why" not in html


def test_the_reason_cannot_write_markup(sandbox):
    event = {"output": "x", "exit_code": 1, "failure": {
        "code": 1, "meaning": "<b>m</b>", "cause": "`<img src=x onerror=alert(1)>`",
        "next": "n", "evidence": "<script>x</script>"}}
    html = _panes(sandbox, event)
    assert "<img" not in html and "<script>" not in html and "<b>m" not in html
    assert "<code>&lt;img src=x onerror=alert(1)&gt;</code>" in html


def test_grep_with_no_match_is_drawn_as_a_note_not_an_error(sandbox):
    r = {"output": "", "exit_code": 1}
    r.update(failure_fields(r, "grep zzz f"))
    html = _panes(sandbox, r)
    assert "agent-thread-exit-why-quiet" in html and "No match" in html


# ── the other surfaces ────────────────────────────────────────────────────────


def test_a_background_jobs_follow_up_says_why(tmp_path):
    log = tmp_path / "job.log"
    log.write_text("bash: line 1: jq: command not found\n", encoding="utf-8")
    rec = {"command": "jq . x", "exit_code": 127, "log_path": str(log), "status": "failed"}
    text = bg_jobs.result_text(rec)
    assert "finished with exit code 127." in text
    assert "**why it failed:** Command not found." in text


def test_the_shell_exec_route_answers_with_it(monkeypatch):
    # The route the `/sh` command and a code block's Run button call. Its
    # admin gate is `core.middleware.require_admin`, tested on its own in
    # `test_one_gate_decides_who_administers.py`; here it is stood in for, and
    # the route, the shell and the explainer are real.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes import shell_routes
    monkeypatch.setattr(shell_routes, "require_admin", lambda request: None)
    app = FastAPI()
    app.include_router(shell_routes.setup_shell_routes())
    c = TestClient(app)
    failed = c.post("/api/shell/exec", json={"command": "definitely_not_a_command_b2340"}).json()
    assert failed["exit_code"] == 127 and failed[FAILURE_KEY]["meaning"] == "Command not found"
    worked = c.post("/api/shell/exec", json={"command": "echo fine"}).json()
    assert worked["exit_code"] == 0 and FAILURE_KEY not in worked


def test_the_text_is_the_same_text_everywhere():
    f = explain_failure(127, stderr="bash: jq: command not found")
    assert failure_text(f).splitlines()[0].startswith("**why it failed:** Command not found.")
