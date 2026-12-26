# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2915`. Two local models removed a firewall rule on the made-up data center, were told
“every step ran”, and the rule was still live: OPNsense writes a change down, and a second
request makes it live. Another ran a hypervisor's command on the guest. Both are said
before the person is asked, with what to write, and an undo is made live like the change."""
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

GATE = "Quarry gateway"
DEL = {"on": GATE, "request": "POST /api/firewall/filter/toggle_rule/5b1e0c1e-0002/0", "undo": {"request": "POST /api/firewall/filter/toggle_rule/5b1e0c1e-0002/1"}}
LIVE = {"on": GATE, "request": "POST /api/firewall/filter/apply"}
out = {}
with O.Bench(folder) as b:
    async def go():
        sid = b.chat("Look after it all", "m")
        async def call(**kw):
            text = json.dumps(kw)
            card = card_summary(text, "ada")
            if (card or {}).get("problem"):
                return card["problem"]
            got = await run_infra(text, owner="ada", session_id=sid, shown=card)
            return got.get("output") or got.get("error")
        look = {"on": GATE, "request": "GET /api/firewall/filter/search_rule", "expect": "no such rule"}
        out["alone"] = await call(action="change", title="Close it", steps=[DEL])
        out["did"] = list(b.world.did)
        out["failed"] = await call(action="change", title="Close it", steps=[DEL, LIVE], check=[look])
        out["live after the undo"] = b.world.fw["live"]["5b1e0c1e-0002"]["enabled"]
        out["both"] = await call(action="change", title="Close it", steps=[DEL, LIVE])
        out["live after"] = b.world.fw["live"]["5b1e0c1e-0002"]["enabled"]
        out["guest"] = await call(action="change", title="Snapshot", steps=[{"on": "Ledger box", "do": "sudo qm snapshot 101 before"}])
        out["no undo"] = await call(action="change", title="Port 7", steps=[{"on": "Quarry core", "type": ["interface GigabitEthernet1/0/7", "switchport access vlan 20"]}],
                                   check=[{"on": "Quarry core", "say": "show interfaces status", "expect": "20"}])
    asyncio.run(go())
print("OUT" + json.dumps(out))
'''


def test_what_is_only_written_down_is_made_live():
    with tempfile.TemporaryDirectory() as folder:
        got = subprocess.run([sys.executable, "-c", WALK, folder], cwd=ROOT, capture_output=True, text=True, timeout=240)
    assert got.returncode == 0, got.stderr[-3000:]
    out = json.loads(next(ln for ln in got.stdout.splitlines() if ln.startswith("OUT"))[3:])
    assert '{"on": "Quarry gateway", "request": "POST /api/firewall/filter/apply"}' in out["alone"] and out["did"] == []
    assert "What was done was put back" in out["failed"] and "no way back" not in out["failed"], out["failed"]
    assert out["live after the undo"] == "1"
    assert out["live after"] == "0", out["both"]
    assert "“on”: “Slate”" in out["guest"] and "which is the guest" in out["guest"]
    assert '["interface GigabitEthernet1/0/7", "no switchport access vlan 20"]' in out["no undo"]
