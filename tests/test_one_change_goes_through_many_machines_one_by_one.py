# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2921`. A patch round, or any change that is the same on many machines: the whole of it
on the first, its checks, and only then the next. The first that fails stops the round."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from src import infra_plan as P

ROOT = Path(__file__).resolve().parents[1]
ROUND = {"title": "Updates", "each": ["A", "B", "C"], "steps": [{"do": "apt-get -y upgrade"}], "check": {"do": "systemctl is-active nginx"}}


def test_what_is_written_once_is_held_to_the_rules_once_for_each():
    got = P.parse(ROUND)
    assert [(s["on"], s["lot"]) for s in got["steps"]] == [("A", 0), ("B", 1), ("C", 2)]
    assert [(c["on"], c["do"], c["lot"]) for c in got["check"]] == [(n, "systemctl is-active nginx", i) for i, n in enumerate("ABC")]
    assert P.parse({**ROUND, "check": []})["check"] == [{"on": n, "lot": i} for i, n in enumerate("ABC")], "each is at least seen to be up"
    assert P.parse({**ROUND, "each": ["A", "A", " B "]})["each"] == ["A", "B"]
    page = P.parse({**ROUND, "check": ["Shop", {"on": "each", "do": "test -e /a"}]})
    assert [(c["on"], c["lot"]) for c in page["check"]] == [("Shop", 0), ("A", 0), ("Shop", 1), ("B", 1), ("Shop", 2), ("C", 2)], "a check of something else is after every one"
    assert [c["on"] for c in P.parse({**ROUND, "each": ["A"], "check": [{"do": "test -e /a"}, "Shop"]})["check"]] == ["A", "Shop"]
    twenty = P.parse({**ROUND, "each": [f"m{n}" for n in range(20)]})
    assert len(twenty["steps"]) == 20


@pytest.mark.parametrize("change,says", [
    ({"each": [f"m{n}" for n in range(41)]}, "at most 40"),
    ({"each": [""]}, "list of names"),
    ({"steps": [{"on": "Z", "do": "x"}]}, "What is done on “Z” goes in a plan of its own"),
    ({"steps": [{"do": "ufw allow 80"}]}, "needs “undo”"),
    ({"steps": [{"type": ["vlan 3"], "undo": ["no vlan 3"]}]}, "“check” needs a look"),
    ({"add": [{"name": "N"}]}, "a plan of their own"),
    ({"steps": [{"do": "x", "moves": "10.0.0.9", "undo": "y"}]}, "a plan of their own"),
])
def test_what_a_round_can_not_be(change, says):
    with pytest.raises(P.PlanRefused, match=says):
        P.parse({**ROUND, **change})


WALK = r'''
import asyncio, json, os, sys
sys.path[:0] = ["scripts", "."]
folder = sys.argv[1]
os.environ.update(PANTHEON_DATA_DIR=folder, DATABASE_URL=f"sqlite:///{folder}/app.db")
import ops_suite as O
from src import hosts as H
from src import infra_plan as P
from src.agent_tools.infra_tools import card_summary, run_infra
ran = []
bad = json.loads(sys.argv[2])

async def change(host, command, *, root=False, planned="", job=None):
    ran.append([host["name"], command])
    return {"allowed": True, "exit_code": 1 if [host["name"], command] in bad else 0, "output": "said"}
with O.Bench(folder) as b:
    async def go():
        H.change = change
        sid = b.chat("Update them all", "m")
        text = json.dumps({"action": "change", "title": "Updates", "each": ["Front box", "Ledger box", "Flint"],
                           "steps": [{"do": "touch /tmp/a", "undo": "rm /tmp/a"}], "check": [{"do": "test -e /tmp/a"}]})
        card = card_summary(text, "ada")
        got = await run_infra(text, owner="ada", session_id=sid, shown=card)
        plan = P._db(lambda db: P.listing(db, "ada"))[0]
        print("OUT" + json.dumps({"card": card, "said": got.get("output") or got.get("error"), "plan": plan, "ran": ran}))
    asyncio.run(go())
'''


def _walk(*bad):
    with tempfile.TemporaryDirectory() as folder:
        got = subprocess.run([sys.executable, "-c", WALK, folder, json.dumps(bad)], cwd=ROOT, capture_output=True, text=True, timeout=120)
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("OUT")), None)
    assert line, got.stderr[-2500:]
    return json.loads(line[3:])


def test_one_is_done_and_checked_before_the_next_is_begun():
    out = _walk()
    assert out["ran"] == [[h, c] for h in ("front-box", "ledger-box", "flint") for c in ("touch /tmp/a", "test -e /tmp/a")]
    assert out["plan"]["state"] == "done" and "All 3 are done, and each was checked before the next." in out["said"]
    assert out["card"]["each"] == ["Front box", "Ledger box", "Flint"] and "One after the other" in out["card"]["back"]
    assert [r.get("step") or r.get("check") for r in out["plan"]["results"]] == [1, "Front box", 2, "Ledger box", 3, "Flint"]


def test_the_first_that_fails_is_put_back_and_the_rest_are_left_alone():
    out = _walk(["ledger-box", "test -e /tmp/a"])
    assert out["ran"] == [["front-box", "touch /tmp/a"], ["front-box", "test -e /tmp/a"], ["ledger-box", "touch /tmp/a"], ["ledger-box", "test -e /tmp/a"],
                          ["ledger-box", "rm /tmp/a"]], "Front box passed, and stays; Flint is never touched"
    said = out["plan"]["said"]
    assert "stopped at “Ledger box”, 2 of 3" in said and "Done and checked before it: Front box." in said and "Not touched: Flint." in said
    assert out["plan"]["state"] == "stopped" and out["plan"]["can_put_back"] is True


def test_where_the_very_first_fails_nothing_is_changed_anywhere():
    out = _walk(["front-box", "touch /tmp/a"])
    assert out["ran"] == [["front-box", "touch /tmp/a"]] and out["plan"]["state"] == "put_back"
    assert "Nothing else had been touched" in out["plan"]["said"]


# ── the card, which is what the yes is for ───────────────────────────────────

DRAW = r"""
class El {
  constructor(tag) { this.tag = tag; this.kids = []; this.own = ''; this.className = ''; this.listeners = {}; }
  set textContent(v) { this.own = String(v); this.kids = []; }
  get textContent() { return this.own + this.kids.map((k) => k.textContent).join(''); }
  appendChild(k) { this.kids.push(k); return k; }
  append(...ks) { ks.forEach((k) => this.kids.push(typeof k === 'string' ? Object.assign(new El('#'), { own: k }) : k)); }
  setAttribute() {}
  addEventListener(n, f) { this.listeners[n] = f; }
  all(cls) { return this.kids.flatMap((k) => [...((k.className || '').split(' ').includes(cls) ? [k] : []), ...(k.all ? k.all(cls) : [])]); }
}
globalThis.document = { createElement: (t) => new El(t) };
const { planCard } = await import(process.argv[1]);
const plans = JSON.parse(process.argv[2]);
console.log(JSON.stringify(plans.map((p) => { const b = planCard(p); return {
  each: (b.all('infra-plan-each')[0] || new El('x')).kids.map((k) => k.textContent), steps: b.all('infra-plan-step').map((k) => k.textContent), text: b.textContent }; })));
"""


def _drawn(*plans):
    import shutil
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    got = subprocess.run([node, "--input-type=module", "-e", DRAW, str(ROOT / "static/js/infraPlan.js"), json.dumps(plans)], capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr[-1500:]
    return json.loads(got.stdout)


def test_the_card_names_every_machine_and_says_once_what_is_the_same():
    def step(on, **over):
        return {"on": on, "id": on, "command": "apt-get -y upgrade", "why": "", "undo": "", "note": "", "tag": "reversible", "where": "", **over}
    names = ["Front box", "Ledger box", "Flint"]
    card = {"each": names, "steps": [step(n) for n in names], "checks": [f"{n} is up" for n in names], "back": "One after the other"}
    done = [{"step": 1, "ok": True, "state": "done", "said": "3 upgraded"}, {"check": "Front box", "ok": True, "state": "done"},
            {"step": 2, "on": "Ledger box", "ok": False, "state": "failed", "said": "E: broken"}]
    other = {**card, "steps": [step(names[0]), step(names[1], where="on its host “Slate”"), step(names[2])]}
    before, after, differs = _drawn({"card": card}, {"card": card, "results": done}, {"card": other})
    assert before["each"] == names and len(before["steps"]) == 1 and "On each of these 3, one after the other" in before["text"]
    assert "Then its check, before the next: it is up" in before["text"] and "One after the other" in before["text"]
    assert after["each"] == ["Front boxdone and checked", "Ledger boxfailed", "Flint"] and "What Ledger box answered" in after["steps"][0]
    # Where one of them is done another way, each is drawn, since once would not say it.
    assert len(differs["steps"]) == 3 and "Slate" in differs["steps"][1]
