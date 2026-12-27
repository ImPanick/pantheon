# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2920`, `B2921`. What a plan over many machines, or one with a job that takes an hour,
does when it is stopped, taken back or answered badly. The far ends are the made-up data
center of `scripts/ops_world.py`, and nothing real is reached."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HEAD = r'''
import asyncio, json, os, sys
sys.path[:0] = ["scripts", "."]
folder = sys.argv[1]
os.environ.update(PANTHEON_DATA_DIR=folder, DATABASE_URL=f"sqlite:///{folder}/app.db")
import ops_suite as O
from src import hosts as H, infra as I, infra_plan as P, infra_request as R
from src.agent_tools.infra_tools import card_summary, run_infra
out = {}
real_check = P._Run.check

def newest():
    return P._db(lambda db: P.listing(db, "ada"))[0]

async def go(plan, stop_when=None):
    text = json.dumps({"action": "change", **plan})
    card = card_summary(text, "ada")
    if card.get("problem"):
        return {"problem": card["problem"]}
    task = asyncio.create_task(run_infra(text, owner="ada", session_id=b.chat("Do it", "m"), shown=card))
    while stop_when and not stop_when():
        await asyncio.sleep(0.05)
    if stop_when:
        task.cancel()
    try:
        got = await task
        return {"card": card, "said": got.get("output") or got.get("error"), "plan": newest()}
    except asyncio.CancelledError:
        return {"card": card, "said": "stopped", "plan": newest()}

async def back(plan_id, **kw):
    try:
        return await P.put_back("ada", plan_id, **kw)
    except I.InfraRefused as e:
        return "REFUSED " + e.sentence
'''
TAIL = '''
with O.Bench(folder) as b:
    asyncio.run(main())
print("OUT" + json.dumps(out))
'''


def _walk(body):
    with tempfile.TemporaryDirectory() as folder:
        got = subprocess.run([sys.executable, "-c", HEAD + body + TAIL, folder], cwd=ROOT, capture_output=True, text=True, timeout=240)
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("OUT")), None)
    assert line, got.stderr[-3000:]
    return json.loads(line[3:])


@pytest.mark.parametrize("second_says_no_id", [False, True])
def test_the_number_one_machine_gave_is_never_used_on_the_next(second_says_no_id):
    out = _walk(f"SILENT = {second_says_no_id}\n" + r'''
sent, IDS = [], {"Edge one": "101", "Edge two": "202"}

async def send(place, entry, req, **kw):
    R.signed(req, None, kw.get("saved") or {})      # refuses what nothing is known for, as the real one does
    filled = R._fill(req, kw.get("saved") or {})
    sent.append([entry["name"], filled["method"], filled["path"]])
    body = {} if SILENT and entry["name"] == "Edge two" else {"id": IDS[entry["name"]]}
    return {"ok": True, "status": 200, "body": json.dumps(body), "text": "ok", "heads": {}, "cookies": {}, "hidden": [], "unknown": False, "location": ""}

async def up(self, c):
    return {"ok": True, "said": "up"}

async def main():
    for name, at in (("Edge one", "10.44.0.201"), ("Edge two", "10.44.0.202")):
        P._db(lambda db: I.add(db, "ada", {"name": name, "address": at, "port": 8443, "scheme": "https"}))
    R.send, P._Run.check = send, up
    out["got"] = await go({"title": "Rule", "each": ["Edge one", "Edge two"], "steps": [
        {"request": "POST /api/objects", "body": {"n": "x"}, "save": {"oid": "id"}, "undo": {"request": "DELETE /api/objects/{oid}"}}]})
    out["sent"] = list(sent)
    sent.clear()
    out["back"], out["back sent"] = await back(out["got"]["plan"]["id"]), sent
''')
    gone = [s for s in out["sent"] + out["back sent"] if s[1] == "DELETE"]
    if second_says_no_id:
        assert ["Edge two", "DELETE", "/api/objects/101"] not in gone
        assert "Still changed" in out["got"]["plan"]["said"] and out["got"]["plan"]["state"] == "failed"
    else:
        assert gone == [["Edge two", "DELETE", "/api/objects/202"], ["Edge one", "DELETE", "/api/objects/101"]]


LAB = r'''
LAB = {"title": "Lab", "each": ["Quarry core", "Quarry access"], "steps": [{"type": ["vlan 66", "name lab"], "undo": ["no vlan 66"]}],
       "check": [{"say": "show vlan brief", "expect": "lab"}]}

def there(name):
    return "66" in {str(v) for v in b.world.gear[name]["vlans"]}
'''


def test_switches_are_gone_through_one_by_one_and_what_hangs_on_each_must_answer():
    out = _walk(LAB + r'''
async def main():
    out["got"] = await go(LAB)
    out["there"] = [there(n) for n in LAB["each"]]
''')
    card, plan = out["got"]["card"], out["got"]["plan"]
    assert plan["state"] == "done" and out["there"] == [True, True], out["got"]["said"]
    assert "the ones before it stay as they are" in card["back"] and "no longer answers after" in card["back"] and "Each is saved" in card["back"]
    more = {r["check"] for r in plan["results"] if r.get("check")} - {"Quarry core", "Quarry access"}
    assert more and more <= set(card["console"]["touches"]), "what answered before it is asked again after it"


def test_a_stop_at_the_second_switch_leaves_the_first_as_it_was_proved():
    out = _walk(LAB + r'''
async def check(self, c):
    if c["entry"]["name"] == "Quarry access":
        reached.append(1)
        await asyncio.sleep(60)
    return await real_check(self, c)
reached = []

async def main():
    P._Run.check = check
    out["got"] = await go(LAB, stop_when=lambda: reached)
    out["there"] = [there(n) for n in LAB["each"]]
    P._Run.check = real_check
    out["back"] = await back(out["got"]["plan"]["id"])
    out["after"], out["plan"] = [there(n) for n in LAB["each"]], newest()
''')
    plan = out["got"]["plan"]
    assert out["there"] == [True, False] and plan["state"] == "stopped" and "left as they are: Quarry core" in plan["said"]
    assert not [r for r in plan["results"] if r["state"] == "running"]
    assert plan["can_put_back"] and out["after"] == [False, False] and out["plan"]["state"] == "put_back", out["back"]


def test_after_a_restart_only_the_switch_it_was_on_is_taken_back():
    out = _walk(LAB + r'''
from datetime import timedelta
async def main():
    from core.database import InfraPlan
    got = await go(LAB)
    def cut(db):        # as it stands in the database when Pantheon ends in the middle of the second
        row = db.query(InfraPlan).filter(InfraPlan.id == got["plan"]["id"]).one()
        results, saved = json.loads(row.results), json.loads(row.saved)
        last = max(n for n, r in enumerate(results) if r.get("step"))
        results = results[:last + 1]
        results[last] = {**results[last], "state": "running", "ok": False}
        saved = {k: v for k, v in saved.items() if k != "lot:1"}
        row.results, row.saved, row.state, row.updated_at = json.dumps(results), json.dumps(saved), "running", P._now() - timedelta(hours=1)
        db.commit()
    P._db(cut)
    out["were"] = await P.recover(lambda row: "ada")
    out["there"], out["plan"] = [there(n) for n in LAB["each"]], newest()
''')
    assert out["were"] == 1 and out["there"] == [True, False], out["plan"]
    assert out["plan"]["state"] == "stopped" and "left as they are: Quarry core" in out["plan"]["said"]


def test_what_goes_through_many_is_named_for_what_it_is():
    out = _walk(r'''
async def main():
    whole = P._db(lambda db: P._map(db, "ada", None))
    flint = next(e["id"] for e in whole if e["name"] == "Flint")
    touch = {"title": "T", "steps": [{"do": "touch /tmp/a", "undo": "rm /tmp/a"}]}
    def card(**kw):
        got = card_summary(json.dumps({"action": "change", **touch, **kw}), "ada")
        return {"each": got.get("each"), "back": got.get("back"), "problem": got.get("problem")}
    out["ids"] = card(each=[flint, "LEDGER  box"])
    out["twice"] = card(each=["Ledger box", "LEDGER BOX", "Flint"])
    out["one machine"] = card(each=["Ledger box", "Ledger"])
    out["no way"] = card(each=["Flint", "Ledger box"], steps=[{"do": "apt-get -y upgrade"}])
''')
    assert out["ids"]["each"] == ["Flint", "Ledger box"], "an id is what the model wrote, and the yes is for the machine"
    assert "in “each” twice" in out["twice"]["problem"]
    assert "“Ledger box” and “Ledger” in “each” are one machine" in out["one machine"]["problem"], "a service and the machine it runs on"
    assert "Step 1 can't be: no way was given." in out["no way"]["back"]


def test_nothing_is_put_back_under_a_job_that_still_runs():
    out = _walk(r'''
import base64
lines, job = [], {"now": "running"}

async def sent(host, line, *, root):
    lines.append(line)
    base = {"allowed": True, "exit_code": 0, "v": 2, "seq": 1}
    if line.startswith("@long"):
        do = json.loads(base64.b64decode(line[6:]))["do"]
        lines.append(do)
        return {**base, "output": "", "long": "running"} if "rsync" in do else {**base, "output": "ok", "long": "ended"}
    if line.startswith("@ended"):
        return ({**base, "output": "copied", "stderr": "", "long": "ended"} if job["now"] == "ended" else
                {"error": "gone", "exit_code": 255} if job["now"] == "silent" else {**base, "output": "copying", "long": "running"})
    return {"allowed": True, "exit_code": 0, "output": "ok"}

async def main():
    H._sent = sent
    out["got"] = await go({"title": "Copy", "steps": [{"on": "Front box", "do": "mkdir /srv/new", "undo": "rm -r /srv/new"},
                                                      {"on": "Front box", "do": "rsync -a /srv/a/ /srv/new/"}]}, stop_when=lambda: any(ln.startswith("@ended") for ln in lines))
    lines.clear()
    out["while"] = await back(out["got"]["plan"]["id"])
    job["now"] = "silent"
    out["silent"] = await back(out["got"]["plan"]["id"])
    out["under it"] = [ln for ln in lines if not ln.startswith("@")]
    job["now"] = "ended"
    out["after"], out["lines"], out["plan"] = await back(out["got"]["plan"]["id"]), [ln for ln in lines if not ln.startswith("@")], newest()
''')
    plan = out["got"]["plan"]
    assert plan["state"] == "stopped" and "Step 2 goes on by itself on “Front box” until it ends" in plan["said"]
    assert [r["state"] for r in plan["results"]] == ["done", "unknown"] and plan["can_put_back"]
    assert "still runs on “Front box” by itself" in out["while"] and "does not answer now" in out["silent"] and out["under it"] == []
    assert out["lines"] == ["rm -r /srv/new"] and "Step 2 ran and has no way back in the plan" in out["after"]
    assert [(r["state"], r.get("back")) for r in out["plan"]["results"]] == [("done", "done"), ("done", None)]
