# SPDX-License-Identifier: AGPL-3.0-or-later
"""A question starts no program that would install something to answer it, and as root
it starts only programs from where root's own are."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from netagent import diag as D
from src import host_ssh as S


@pytest.mark.parametrize("there", [False, True])
def test_guests_asks_lxd_only_where_lxd_is(monkeypatch, tmp_path, there):
    """Ubuntu's `lxc` installs LXD when root runs it and LXD is not there."""
    at = tmp_path / "unix.socket"
    if there:
        at.touch()
    monkeypatch.setattr(D, "LXD_AT", (str(at),), raising=False)
    monkeypatch.setattr(D, "SYSTEM", "Linux")
    monkeypatch.setattr(D, "_is_root", lambda: True)
    started = []

    def fake(argv, **kw):
        started.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, stdout="a guest\n", stderr="")
    said = D.run("guests", runner=fake)["output"]
    assert ("lxc" in started) is there and ("LXD:" in said) is there and "Incus:" in said


def test_as_root_a_program_is_found_where_roots_are(tmp_path):
    host = {"id": "abcdef0123456789", "name": "rack-1", "backend": "tailscale", "address": "10.0.0.5",
            "options": {"login": "pantheon-diag", "change_login": "pantheon-change", "root_reads": True}}
    script = S.tailscale_setup_script(host)
    rules = script.split("<<'PANTHEON_SUDO_END'\n", 1)[1].split("PANTHEON_SUDO_END", 1)[0]
    line = next(ln for ln in rules.splitlines() if ln.startswith("Defaults"))
    assert line.startswith(f"Defaults!{S.DIAG_COMMAND} ")
    path = line.split('secure_path="', 1)[1].split('"', 1)[0].split(":")
    assert path and all(p in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin") for p in path)
    if shutil.which("visudo"):
        at = tmp_path / "rules"
        at.write_text(rules)
        at.chmod(0o440)
        r = subprocess.run(["visudo", "-cf", str(at)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
