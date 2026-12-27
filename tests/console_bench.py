# SPDX-License-Identifier: AGPL-3.0-or-later
"""The bench the console tests stand on: a real `sshd` as the console server, two
stand-in switches on two of its ports (the one in use and a spare), an
out-of-band network, a map, a vault, and an admin whose words are in the chat."""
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

from src import consoles as C
from src import infra as I
from src import oob
from src import vault as V
from test_a_person_maps_their_infrastructure import _say, world  # noqa: F401

HERE = Path(__file__).resolve().parent
SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)
SERVER = "127.10.0.40"
OOB = {"name": "consoles", "cidrs": ["127.10.0.32/27"], "trust": "out-of-band"}


def run(coro):
    return asyncio.run(coro)


class Bench:
    def __init__(self, tmp, db, factory, audit):
        self.tmp, self.db, self.factory, self.audit = tmp, db, factory, audit
        self.settings = factory.settings
        self.ids, self.ports = {}, {}

    def device(self, name):
        return self.tmp / f"{name}.json"

    def set(self, which, **state):
        path = self.device(which)
        path.write_text(json.dumps({**json.loads(path.read_text()), **state}))

    def state(self, name):
        from console_standin import DEFAULTS
        return {**DEFAULTS, **json.loads(self.device(name).read_text())}

    def entered(self, name):
        """Every line entered on a device, sign-in aside."""
        log = Path(f"{self.device(name)}.log")
        return [json.loads(ln)["line"] for ln in log.read_text().splitlines()] if log.exists() else []

    def set_up(self, name, **over):
        data = {"way": "ssh", "via": self.ids["Console server"], "port": self.ports[name], "host_key": self.host_key,
                "family": "show", "apollo": "change", "from": self.ids["Pantheon box"], "twin": name == "Spare", **over}
        return C.save("ada", self.ids[name], data)

    def entry(self, name):
        whole = I.entries(self.db, "ada", admin=True)
        return next(e for e in whole if e["name"] == name)


def _free():
    with socket.socket() as s:
        s.bind((SERVER, 0))
        return s.getsockname()[1]


@pytest.fixture()
def bench(world, monkeypatch, tmp_path):  # noqa: F811
    if not SSHD:
        pytest.skip("sshd is not installed")
    if os.geteuid() == 0:
        os.makedirs("/run/sshd", exist_ok=True)
    monkeypatch.setattr(I, "NEVER_CIDRS", tuple(c for c in I.NEVER_CIDRS if c != "127.0.0.0/8") + ("127.0.0.0/16",))
    import src.tool_security as TS
    monkeypatch.setattr(TS, "blocked_tools_for_owner", lambda owner, **kw: set())
    import src.agent_tools.hosts_tools as HT
    monkeypatch.setattr(HT, "_admin", lambda owner: owner == "ada")
    audit = []
    import src.events as E
    monkeypatch.setattr(E, "record_access_audit", lambda action, **kw: audit.append((action, kw)) or True)
    world.settings.update(networks=[OOB], **{oob.ENABLED_SETTING: True, oob.HOLD_SETTING: False})
    db = world()
    b = Bench(tmp_path, db, world, audit)
    for key in ("host", "mine"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / key)], check=True)
    b.host_key = " ".join((tmp_path / "host.pub").read_text().split()[:2])
    (tmp_path / "keys").write_text((tmp_path / "mine.pub").read_text())
    b.ports = {"Switch": _free(), "Spare": _free()}
    b.device("Switch").write_text("{}")
    b.device("Spare").write_text(json.dumps({"serial": "SPARE999", "name": "sw-spare"}))
    match = "\n".join(f"Match LocalPort {b.ports[n]}\n  ForceCommand {sys.executable} {HERE / 'console_standin.py'} {b.device(n)}"
                      for n in b.ports)
    b.extra = tmp_path / "extra.conf"
    b.extra.write_text("")
    (tmp_path / "sshd_config").write_text("\n".join([
        *(f"Port {p}" for p in b.ports.values()), f"ListenAddress {SERVER}", f"HostKey {tmp_path / 'host'}",
        f"PidFile {tmp_path / 'pid'}", f"AuthorizedKeysFile {tmp_path / 'keys'}", "PasswordAuthentication no",
        "KbdInteractiveAuthentication no", "UsePAM no", "StrictModes no", "PermitRootLogin yes", "PrintMotd no",
        "PrintLastLog no", f"Include {b.extra}", match, ""]))
    b.sshd = None

    def start():
        if b.sshd:
            b.sshd.terminate()
            b.sshd.wait(5)
        b.sshd = subprocess.Popen([SSHD, "-D", "-e", "-f", str(tmp_path / "sshd_config")], stderr=subprocess.DEVNULL)
        for _ in range(50):
            with socket.socket() as s:
                if s.connect_ex((SERVER, b.ports["Spare"])) == 0:
                    return
            time.sleep(0.1)
        raise AssertionError("sshd did not start")
    b.start = start
    start()
    way_in = V.create(db, "ada", {"label": "Console server key", "kind": "key", "username": getpass.getuser(),
                                  "secret": (tmp_path / "mine").read_text(), "use": "allowed"})["id"]
    on_it = V.create(db, "ada", {"label": "Switch login", "kind": "key", "username": "ops", "secret": "Pw-console-1",
                                 "use": "allowed"})["id"]
    for name, data, login in (("Console server", {"address": SERVER, "port": 22}, way_in), ("Switch", {}, on_it),
                              ("Spare", {}, on_it)):
        b.ids[name], _ = I.add(db, "ada", {"name": name, **data})
        I.set_login(db, "ada", b.ids[name], login)
    # Pantheon's machine gets to the console server by a switch of its own, and
    # to the storage only through the switch that is changed.
    for name in ("Pantheon box", "Management switch", "Storage"):
        b.ids[name], _ = I.add(db, "ada", {"name": name})
    for a, z in (("Pantheon box", "Management switch"), ("Management switch", "Console server"), ("Console server", "Switch"),
                 ("Console server", "Spare"), ("Pantheon box", "Switch"), ("Switch", "Storage")):
        I.connect(db, "ada", a, z)
    db.commit()
    _say(world, "have a look at the switch")
    yield b
    b.sshd.terminate()
    b.sshd.wait(5)
    db.close()
