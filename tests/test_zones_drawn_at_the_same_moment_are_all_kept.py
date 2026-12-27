# SPDX-License-Identifier: AGPL-3.0-or-later
"""A zone is drawn onto the list as it is then (`src/zones.py`): by two copies of
Pantheon on one data directory for the install's, and by two tabs for a person's
own, none takes off what another put on."""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from src import person_networks as PN
from src import zones as Z
from test_a_person_maps_their_infrastructure import world  # noqa: F401

DRAWS = """
import sys
from src import zones as Z
n = sys.argv[1]
import core.database
print("ready", flush=True); sys.stdin.readline()
for i in range(12):
    Z._change("ada", admin=True, work=lambda nets: nets.append({"name": f"{n}-{i}", "cidrs": [f"10.{n}.{i}.0/24"], "hosts": []}))
"""


def test_two_copies_draw_on_the_installs_list(tmp_path):
    env = {**os.environ, "PANTHEON_DATA_DIR": str(tmp_path)}
    copies = [subprocess.Popen([sys.executable, "-c", DRAWS, n], env={**env, "DATABASE_URL": f"sqlite:///{tmp_path / n}.db"}, cwd=Path(__file__).resolve().parents[1], text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for n in ("1", "2")]
    for c in copies:
        assert c.stdout.readline() == "ready\n", c.stderr.read()
    for c in copies:
        c.stdin.write("\n")
        c.stdin.flush()
    for c in copies:
        _, said = c.communicate(timeout=60)
        assert c.returncode == 0, said
    nets = json.loads((tmp_path / "settings.json").read_text())["networks"]
    assert len({n["name"] for n in nets}) == 24


def test_two_tabs_draw_on_a_persons_own(world):  # noqa: F811
    Z.add("bob", {"name": "First", "range": "10.4.0.0/24"}, admin=False)
    go, wrong = threading.Barrier(6), []

    def draw(n):
        go.wait()
        try:
            for i in range(4):
                Z.add("bob", {"name": f"{n}-{i}", "range": f"10.{n + 10}.{i}.0/24"}, admin=False)
        except Exception as e:  # noqa: BLE001 — said below
            wrong.append(e)
    tabs = [threading.Thread(target=draw, args=(n,)) for n in range(6)]
    [t.start() for t in tabs]
    [t.join() for t in tabs]
    assert not wrong, wrong
    db = world()
    assert len(PN._stored(db, PN.account("bob"))) == 25
    db.close()
