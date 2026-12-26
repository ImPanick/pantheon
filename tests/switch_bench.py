# SPDX-License-Identifier: AGPL-3.0-or-later
"""The bench the command line tests stand on: a real `sshd` with one stand-in switch a
port, a map with those switches and what hangs on them, a vault, and an admin."""
import asyncio
import getpass
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src import cli_dialects as D
from src import command_lines as L
from src import infra as I
from src import infra_plan as P
from src import oob
from src import vault as V
from switch_standin import DEFAULTS
from test_a_person_maps_their_infrastructure import _say, world  # noqa: F401

HERE = Path(__file__).resolve().parent
SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)
AT = "127.20.0.10"


def run(coro):
    return asyncio.run(coro)


class Rack:
    """One switch, whose kind a test picks."""

    def __init__(self, tmp, db, world, audit):  # noqa: F811
        self.tmp, self.db, self.world, self.audit, self.settings = tmp, db, world, audit, world.settings
        self.path = tmp / "switch.json"

    def be(self, kind, **state):
        self.path.write_text(json.dumps({"kind": kind, "minute": 5.0, **state}))
        Path(f"{self.path}.log").unlink(missing_ok=True)
        return self

    def set(self, **state):
        self.path.write_text(json.dumps({**json.loads(self.path.read_text()), **state}))

    @property
    def now(self):
        return {**DEFAULTS, **json.loads(self.path.read_text())}

    @property
    def entered(self):
        log = Path(f"{self.path}.log")
        return [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []

    def tried(self, apollo="change", **data):
        L.save("ada", self.id, {"port": self.port, "host_key": self.host_key, "apollo": apollo, **data})
        said = run(L.try_it("ada", self.id))
        Path(f"{self.path}.log").unlink(missing_ok=True)
        return said

    def entry(self, name="Core switch"):
        return next(e for e in I.entries(self.db, "ada", admin=True) if e["name"] == name)

    def card(self, plan):
        self.db.commit()
        return P.shown(P.parse(plan), "ada")

    def go(self, plan):
        card = self.card(plan)
        return run(P.carry_out(P.parse(plan), owner="ada", seen=card["targets"], session_id="s1", paths=P.edges(card)))

    def look(self, say, **more):
        return run(P.read_one("ada", "Core switch", {"say": say, **more}, session_id="s1"))


@pytest.fixture()
def rack(world, monkeypatch, tmp_path):  # noqa: F811
    if not SSHD:
        pytest.skip("sshd is not installed")
    if os.geteuid() == 0:
        os.makedirs("/run/sshd", exist_ok=True)
    monkeypatch.setattr(I, "NEVER_CIDRS", tuple(c for c in I.NEVER_CIDRS if c != "127.0.0.0/8") + ("127.0.0.0/16",))
    monkeypatch.setattr(L, "MINUTE", 5.0)
    import src.tool_security as TS
    monkeypatch.setattr(TS, "blocked_tools_for_owner", lambda owner, **kw: set())
    import src.agent_tools.hosts_tools as HT
    monkeypatch.setattr(HT, "_admin", lambda owner: owner == "ada")
    audit = []
    import src.events as E
    monkeypatch.setattr(E, "record_access_audit", lambda action, **kw: audit.append((action, kw)) or True)
    db = world()
    r = Rack(tmp_path, db, world, audit)
    for key in ("host", "mine"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / key)], check=True)
    r.host_key = " ".join((tmp_path / "host.pub").read_text().split()[:2])
    (tmp_path / "keys").write_text((tmp_path / "mine.pub").read_text())
    with socket.socket() as s:
        s.bind((AT, 0))
        r.port = s.getsockname()[1]
    r.be("eos")
    (tmp_path / "sshd_config").write_text("\n".join([
        f"Port {r.port}", f"ListenAddress {AT}", f"HostKey {tmp_path / 'host'}", f"PidFile {tmp_path / 'pid'}",
        f"AuthorizedKeysFile {tmp_path / 'keys'}", "PasswordAuthentication no", "KbdInteractiveAuthentication no", "UsePAM no", "StrictModes no",
        "PermitRootLogin yes", "PrintMotd no", "PrintLastLog no", f"Include {tmp_path / 'extra'}",
        f"ForceCommand {sys.executable} {HERE / 'switch_standin.py'} {r.path}", ""]))
    (tmp_path / "extra").write_text("")
    r.sshd = None

    def start():
        if r.sshd:
            r.sshd.terminate()
            r.sshd.wait(5)
        r.sshd = subprocess.Popen([SSHD, "-D", "-e", "-f", str(tmp_path / "sshd_config")], stderr=subprocess.DEVNULL)
        for _ in range(50):
            with socket.socket() as s:
                if s.connect_ex((AT, r.port)) == 0:
                    return
            time.sleep(0.1)
        raise AssertionError("sshd did not start")
    r.start = start
    start()
    login = V.create(db, "ada", {"label": "Switch key", "kind": "key", "username": getpass.getuser(), "secret": (tmp_path / "mine").read_text(),
                                 "use": "allowed"})["id"]
    r.id, _ = I.add(db, "ada", {"name": "Core switch", "address": AT, "kind": "switch"})
    I.set_login(db, "ada", r.id, login)
    for name in ("Storage", "Camera"):
        I.add(db, "ada", {"name": name})
        I.connect(db, "ada", "Core switch", name)
    db.commit()
    _say(world, "put the cameras on their own network")
    assert D and oob
    yield r
    r.sshd.terminate()
    r.sshd.wait(5)
    db.close()
