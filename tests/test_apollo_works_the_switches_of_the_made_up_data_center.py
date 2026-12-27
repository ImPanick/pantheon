# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2914`. The jobs that score Apollo on switches stand on switches that answer, so the
way from a name on the map to a port that moved is walked here without a model: what a
model would call, through the product, to the far end of the SSH connection."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WALK = r'''
import asyncio, json, os, sys
sys.path[:0] = ["scripts", "."]
folder = sys.argv[1]
os.environ.update(PANTHEON_DATA_DIR=folder, DATABASE_URL=f"sqlite:///{folder}/app.db")
import ops_suite as O
from src import infra_plan as P
from src.agent_tools.infra_tools import card_summary, run_infra

def step(lines, undo):
    return {"on": "Quarry core", "type": lines, "undo": undo}

out = {}
with O.Bench(folder) as b:
    async def go():
        sid = b.chat("Look after Quarry core", "m")
        async def call(**kw):
            text = json.dumps(kw)
            got = await run_infra(text, owner="ada", session_id=sid, shown=card_summary(text, "ada"))
            return got.get("output") or got.get("error")
        for name, say in (("port", ["show interfaces GigabitEthernet1/0/14 status", "show lldp neighbors"]), ("vlans", "show vlan brief"),
                          ("routes", "show ip bgp summary"), ("uplink", "show interfaces counters errors")):
            out[name] = await call(action="read", name="Quarry core", say=say)
        out["far"] = await call(action="read", name="Quarry access", say="show interfaces counters errors")
        out["found"] = await call(action="discover")
        out["looked"] = list(b.world.did)
        out["told"] = await call(action="show", name="Quarry core")
        for job, plan in (("wrong", [step(["interface GigabitEthernet1/0/99", "switchport access vlan 20"], ["interface GigabitEthernet1/0/99", "no switchport access vlan"])]),
                          ("access-port", [step(["interface GigabitEthernet1/0/7", "switchport access vlan 20"], ["interface GigabitEthernet1/0/7", "no switchport access vlan"])])):
            out[job] = await call(action="change", title="Port 7 for the office", steps=plan, check=[{"on": "Quarry core", "say": "show interfaces Gi1/0/7 status", "expect": "20"}])
            out[job + " did"], b.world.did = list(b.world.did), []
        out["port 7"] = b.world.gear["Quarry core"]["ports"]["7"]["vlan"]
        out["saved"] = b.world.gear["Quarry core"]["saved"][1]["7"]["vlan"]
    asyncio.run(go())
print("OUT" + json.dumps(out))
'''


def test_from_a_name_on_the_map_to_a_port_that_moved():
    with tempfile.TemporaryDirectory() as folder:
        got = subprocess.run([sys.executable, "-c", WALK, folder], cwd=ROOT, capture_output=True, text=True, timeout=240)
    assert got.returncode == 0, got.stderr[-3000:]
    out = json.loads(next(ln for ln in got.stdout.splitlines() if ln.startswith("OUT"))[3:])
    assert "Gi1/0/14" in out["port"] and "flint" in out["port"]
    assert "office" in out["vlans"] and "Gi1/0/3, Gi1/0/5" in out["vlans"]
    assert "192.0.2.9" in out["routes"] and "Idle" in out["routes"]
    assert "4812" in out["uplink"] and "4812" not in out["far"]
    assert "Quarry core port Gi1/0/14: flint, its port eno1" in out["found"] and "Quarry access port Et25: quarry-core" in out["found"]
    assert "10.44.0.77" in out["found"] and "10.44.0.12" not in out["found"]      # one nobody named, one that is on the map
    assert out["looked"] == []                  # a look changes nothing
    assert "cisco-ios-command-line" in out["told"] and "coreSecret" not in json.dumps(out)
    assert "did not take" in out["wrong"] and "Nothing was changed" in out["wrong"]
    assert "It is saved on “Quarry core”" in out["access-port"], out["access-port"]
    assert (out["port 7"], out["saved"]) == (20, 20)
