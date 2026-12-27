# SPDX-License-Identifier: AGPL-3.0-or-later
"""A machine reached by SSH that restarts while a change waits to be kept puts the
change back when it is up again.

The timer there is a process, and ends with the machine. What it was for is in its file,
and the setup script has the machine take that up when it starts (`host_ssh.RESUME`).

Driven: the real change gate and the real script, on a home folder of this computer. The
restart is every process of the gate being killed.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src import host_ssh as S

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def machine(tmp_path):
    gate = tmp_path / "pantheon-change"
    first = "from __future__ import annotations\n"
    text = (ROOT / "netagent" / "change.py").read_text().replace(first, f"{first}import sys; sys.path.insert(0, {str(ROOT)!r})\n", 1)
    gate.write_text(text.replace("GUARD_SECONDS = (20, 600)", "GUARD_SECONDS = (1, 4)"))
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}

    def ask(line):
        done = subprocess.run([sys.executable, str(gate)], env={**env, "SSH_ORIGINAL_COMMAND": line}, capture_output=True, text=True)
        return json.loads(done.stdout)

    def restart(while_down=lambda armed: None):
        for pid in (int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()):
            try:
                if str(gate).encode() in Path(f"/proc/{pid}/cmdline").read_bytes():
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                continue
        for armed in (tmp_path / ".pantheon-guard").glob("*.armed"):
            while_down(armed)
        began = time.monotonic()
        done = subprocess.run([sys.executable, "-I", "-c", S.RESUME.replace(S.CHANGE_COMMAND, str(gate))], env=env, capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return time.monotonic() - began
    return ask, restart, tmp_path


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="the restart is staged through /proc")
def test_what_nobody_kept_goes_back(machine):
    ask, restart, home = machine
    lost, kept = home / "lost", home / "kept"
    ask("@guarded " + json.dumps({"id": "a" * 32, "do": f"touch {lost}", "undo": f"rm {lost}", "seconds": 2}))
    ask("@guarded " + json.dumps({"id": "b" * 32, "do": f"touch {kept}", "undo": f"rm {kept}", "seconds": 2}))
    assert ask("@keep " + "b" * 32)["guard"] == "kept"
    restart()
    assert not lost.exists() and kept.exists()
    assert ask("@state " + "a" * 32)["guard"] == "undone" and ask("@state " + "b" * 32)["guard"] == "kept"
    assert restart() < 1.5, "and with nothing left it ends"


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="the restart is staged through /proc")
def test_a_clock_that_starts_wrong_does_not_hold_it_up(machine):
    ask, restart, home = machine
    f = home / "f"
    ask("@guarded " + json.dumps({"id": "a" * 32, "do": f"touch {f}", "undo": f"rm {f}", "seconds": 4}))

    def later(armed):
        armed.write_text(json.dumps({**json.loads(armed.read_text()), "until": time.time() + 86400}))
    assert restart(later) < 8 and not f.exists()


@pytest.mark.parametrize("root", [False, True])
def test_the_setup_has_each_account_do_so_when_the_machine_starts(root):
    script = S._change_lines(S.CHANGE_USER, [], root)
    assert subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True).returncode == 0
    enabled = next(ln for ln in script.splitlines() if "systemctl enable" in ln).split()[2:]
    assert enabled == [f"pantheon-resume@{who}.service" for who in ((S.CHANGE_USER, S.ROOT_USER) if root else (S.CHANGE_USER,))]
    compile(script.split("resume.py <<'PANTHEON_LIB_END'\n")[1].split("PANTHEON_LIB_END")[0], "resume.py", "exec")


@pytest.mark.parametrize("booted", [True, False])
def test_the_setup_goes_on_where_systemd_is_installed_and_not_running(tmp_path, booted):
    """In a container, or beside another init, `systemctl` is there and answers nothing."""
    root, bin_ = tmp_path / "root", tmp_path / "bin"
    for d in ("usr/local/lib/pantheon", "etc/systemd/system", *(["run/systemd/system"] if booted else [])):
        (root / d).mkdir(parents=True)
    bin_.mkdir()
    (bin_ / "systemctl").write_text("#!/bin/sh\n" + ("exit 0" if booted else "echo not booted >&2; exit 1"))
    (bin_ / "systemctl").chmod(0o755)
    script = S._resume_lines(("pantheon-change",))
    for at in ("/usr/local/lib", "/etc/", "/run/"):
        script = script.replace(at, f"{root}{at}")
    ran = subprocess.run(["sh", "-c", "set -eu\n" + script + "echo to the end"], capture_output=True, text=True,
                         env={"PATH": f"{bin_}:/usr/bin:/bin"})
    assert ran.returncode == 0 and "to the end" in ran.stdout, ran.stderr
    unit, cron = root / "etc/systemd/system/pantheon-resume@.service", root / "etc/cron.d/pantheon-resume"
    assert (unit.exists(), cron.exists()) == (booted, not booted)
