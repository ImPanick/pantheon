# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3060` to `B3063`. What Pantheon does while a job runs on a machine: connections that
break, a Pantheon that ends in the middle, a machine that restarts, a person who stops it.
The owner, 2026-12-26: *"Yes, fix the cut-off"*.

The plans, the database and the hosts are the made-up data center of `scripts/ops_world.py`.
What answers for the machine is the real change gate (`netagent/change.py`) in a folder of
the test's own, so every job is a real process: `echo` and `sleep`, and nothing else."""
from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="its machine is a Linux one")

HEAD = r'''
import asyncio, base64, contextlib, json, os, sys, time
from datetime import timedelta
sys.path[:0] = ["scripts", "."]
folder = sys.argv[1]
os.environ.update(PANTHEON_DATA_DIR=folder, DATABASE_URL=f"sqlite:///{folder}/app.db", HOME=f"{folder}/box")
os.makedirs(os.environ["HOME"], exist_ok=True)
import ops_suite as O
from netagent import change as C
from src import host_jobs as J, hosts as H, infra as I, infra_plan as P, infra_resume as U, notifications
from src.agent_tools.infra_tools import card_summary, run_infra
C._job_folders = lambda: [C._guard_dir()]
J.START_WAIT, J.ASK_WAIT, J.ASK_SECONDS, J.FOLLOW_SECONDS, J.SILENT_SECONDS, J.SILENT_MOST = 0.3, 0.3, 0.05, 0.1, 0.1, 0.2
J.UNHEARD_SECONDS, J.UNANSWERED_SECONDS, J.LEFT_SECONDS, J.SAYS_SECONDS = 1.5, 1.5, 1.2, 0.3
out, told, lines = {}, [], []
box = {"net": "up"}
notifications.file = lambda who, **kw: told.append([kw["title"], kw["body"]])
BEFORE_JOBS = {"allowed": True, "exit_code": 127, "output": "", "stderr": "sh: 1: @long: not found"}

async def sent(host, line, *, root):
    """The connection to the machine, as good or bad as `box` says."""
    lines.append(line)
    if box["net"] == "down":
        return {"error": "The connection was lost.", "exit_code": 255}
    got = await asyncio.to_thread(C.run, line, also_held=C.only_asks(line))
    if box["net"] == "answers are lost":
        return {"error": "The connection was lost.", "exit_code": 255}
    return got
H._sent = sent

LOG = f"{folder}/box/log"
def ran():
    return open(LOG).read().split() if os.path.exists(LOG) else []
def step(word, more="", undo=None, on="Front box"):
    return {"on": on, "do": f"echo {word} >> {LOG}{more}", **({"undo": f"echo {undo} >> {LOG}"} if undo else {})}
def newest():
    return P._db(lambda db: P.listing(db, "ada"))[0]
def job(n=0):
    from core.database import HostLongJob
    rows = P._db(lambda db: [J._row(r) for r in db.query(HostLongJob).order_by(HostLongJob.began_at).all()])
    return rows[n] if n < len(rows) else dict.fromkeys(("state", "said", "silent_since", "cleared"))
def front():
    return H.load_by_name("front-box")

async def until(what, most=20):
    ends = time.monotonic() + most
    while not what():
        assert time.monotonic() < ends, f"never came: {newest()} {told} {lines[-3:]} {ran()}"
        await asyncio.sleep(0.03)

def begin(steps, **more):
    text = json.dumps({"action": "change", "title": "Upgrade", "steps": steps, **more})
    card = card_summary(text, "ada")
    assert not card.get("problem"), card
    return asyncio.create_task(run_infra(text, owner="ada", session_id=bench.chat("Do it", "m"), shown=card))

async def pantheon_ends(task):
    """As a restart ends it: what waited is cut off, and what this process knew is gone."""
    J.leave()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    J._leaves, P._BEGAN = False, P._now()
    P._running.clear(), P._let_go.clear(), J._here.clear()

@contextlib.asynccontextmanager
async def pantheon_is_back():
    loop = asyncio.create_task(J.follow_loop())
    try:
        yield
    finally:
        loop.cancel()

async def back(plan_id):
    try:
        return await P.put_back("ada", plan_id)
    except I.InfraRefused as e:
        return "REFUSED " + e.sentence
'''
TAIL = r'''
bench = O.Bench(folder)
with bench:
    asyncio.run(main())
print("OUT" + json.dumps(out, default=str))
'''


def _walk(tmp_path, body, tail=TAIL, dies=False):
    got = subprocess.run([sys.executable, "-c", HEAD + textwrap.dedent(body) + tail, str(tmp_path)], cwd=ROOT, capture_output=True, text=True, timeout=120)
    if dies:
        assert got.returncode == 9, got.stderr[-3000:]
        return None
    line = next((ln for ln in got.stdout.splitlines() if ln.startswith("OUT")), None)
    assert line, got.stderr[-3000:]
    return json.loads(line[3:])


def test_a_pantheon_that_is_killed_finds_the_job_again_and_finishes_the_plan(tmp_path):
    """Two processes: the first is ended as by a power cut, the second is what starts after it."""
    _walk(tmp_path, r'''
    async def main():
        begin([step("one", "; echo working; sleep 4; echo upgraded"), step("two")], check=[{"on": "Front box", "do": "uptime"}])
        await until(lambda: job()["said"])
        os._exit(9)
    ''', dies=True)
    out = _walk(tmp_path, r'''
    async def main():
        out["found"] = newest()
        async with pantheon_is_back():
            await until(lambda: newest()["state"] != "running" and told)
            await until(lambda: all(job(n)["cleared"] for n in range(3)))
        out.update(plan=newest(), ran=ran(), told=told, sent=[ln[:6] for ln in lines], left=[p.stat().st_size for p in C._guard_dir().glob("*.job")])
    ''', tail=r'''
import core.auth
from core.auth import AuthManager
core.auth.register_shared_auth_manager(AuthManager(auth_path=os.path.join(folder, "auth.json")))
asyncio.run(main())
print("OUT" + json.dumps(out, default=str))
''')
    assert out["found"]["state"] == "running" and out["found"]["results"][0]["live"]["can_stop"], "it is not called stopped or failed meanwhile"
    assert out["ran"] == ["one", "two"], "each once"
    assert out["plan"]["state"] == "done" and [r["state"] for r in out["plan"]["results"]] == ["done"] * 3
    assert "upgraded" in out["plan"]["results"][0]["said"]
    assert out["told"] == [["“Upgrade” is done", out["plan"]["said"]]]
    assert out["left"] == [1, 1, 1], "what it said there is cleared, and the name stays taken"


@pytest.mark.parametrize("when,lost,ran,ok", [
    ("before it was heard", "down", [], False),
    ("after it was heard", "answers are lost", ["one", "two"], True)])
def test_a_connection_that_breaks_at_the_start_neither_repeats_nor_invents(tmp_path, when, lost, ran, ok):
    out = _walk(tmp_path, f'''
    async def main():
        box["net"] = {lost!r}
        task = begin([step("one"), step("two")])
        await until(lambda: lines)
        await asyncio.sleep(0.6)
        box["net"] = "up"
        out["said"] = await task
        late = next(ln for ln in lines if ln.startswith("@long"))       # what was under way all along arrives now
        out["late"] = C.run(late)
        out.update(ran=ran(), plan=newest(), job=job())
    ''')
    assert out["ran"] == ran and out["late"]["allowed"] is False
    assert (out["plan"]["state"] == "done") is ok and out["job"]["state"] == ("ended" if ok else "never")
    if not ok:
        assert "It never started there, so nothing was run." in out["plan"]["results"][0]["said"]


def test_a_connection_that_breaks_in_the_middle_is_waited_out_and_said(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        J.UNANSWERED_SECONDS = 30
        task = begin([step("one", "; sleep 1.5; echo upgraded"), step("two")])
        await until(lambda: job()["state"] == "running")
        box["net"] = "down"
        await until(lambda: job()["silent_since"])
        from datetime import timedelta
        out["words"] = J.public(job(), J._now() + timedelta(seconds=90))["words"]
        await asyncio.sleep(1.5)
        out["while"] = newest()["state"]
        box["net"] = "up"
        await task
        out.update(ran=ran(), plan=newest())
    ''')
    assert out["words"] == "“front-box” has not answered for 1 minute. The job goes on there by itself, and Pantheon keeps asking."
    assert out["while"] == "running" and out["plan"]["state"] == "done" and out["ran"] == ["one", "two"]


def test_a_machine_that_stays_silent_ends_the_wait_and_not_the_plan(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([step("one", "; sleep 2.5; echo upgraded", undo="undone"), step("two")])
        await until(lambda: job()["state"] == "running")
        box["net"] = "down"
        got = await task
        out["said"] = got.get("output") or got.get("error")
        out["while"], out["back"], out["then"] = newest(), await back(newest()["id"]), ran()
        async with pantheon_is_back():
            await asyncio.sleep(0.5)
            box["net"] = "up"
            await until(lambda: told)
        out.update(ran=ran(), plan=newest(), told=told)
    ''')
    assert "stopped answering. The job goes on there by itself." in out["said"] and "The plan goes on by itself once “Front box” answers" in out["said"]
    assert out["while"]["state"] == "running" and out["back"].startswith("REFUSED It is running now.") and out["then"] == ["one"]
    assert out["plan"]["state"] == "done" and out["ran"] == ["one", "two"] and out["told"][0][0] == "“Upgrade” is done"


def test_one_that_fails_after_the_restart_is_put_back(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([step("zero", undo="back0"), step("one", "; sleep 1.5; echo no room left; exit 3", undo="back1"), step("two")])
        await until(lambda: ran() == ["zero", "one"] and job(1)["state"] == "running")
        await pantheon_ends(task)
        async with pantheon_is_back():
            await until(lambda: told)
        out.update(ran=ran(), plan=newest(), told=told)
    ''')
    assert out["ran"][:2] == ["zero", "one"] and "two" not in out["ran"] and out["ran"].count("back0") == 1
    assert out["plan"]["state"] in ("put_back", "failed") and "no room left" in out["plan"]["results"][1]["said"]
    assert out["told"][0][0] == "“Upgrade” did not go through"


@pytest.mark.parametrize("what,why", [
    ("", None),
    ("P._db(lambda db: (db.execute(__import__('sqlalchemy').text(\"UPDATE infra_plans SET updated_at = strftime('%Y-%m-%d %H:%M:%S.000000', updated_at, '-3 hours')\")), db.commit()))",
     "Pantheon was away for 3 hours 0 minutes, so the rest is yours to start."),
    ("P._db(lambda db: (db.execute(__import__('sqlalchemy').text(\"UPDATE managed_hosts SET address = '203.0.113.9' WHERE name = 'front-box'\")), db.commit()))", "")])
def test_it_goes_on_only_as_it_was_approved(tmp_path, what, why):
    """After a long absence, or where something is not as it was on the card, what comes next is the person's."""
    out = _walk(tmp_path, f'''
    async def main():
        task = begin([step("one", "; sleep 1; echo upgraded", undo="undone"), step("two")])
        await until(lambda: job()["state"] == "running")
        await pantheon_ends(task)
        {what or "pass"}
        async with pantheon_is_back():
            await until(lambda: told)
        out.update(ran=ran(), plan=newest(), told=told)
    ''')
    if why is None:
        assert out["plan"]["state"] == "done" and out["ran"] == ["one", "two"]
        return
    assert out["ran"] == ["one"] and out["plan"]["state"] == "stopped" and out["plan"]["can_put_back"], out
    assert out["plan"]["results"][0]["state"] == "done"
    title, said = out["told"][0]
    assert title == "“Upgrade” stopped partway" and said.startswith("Step 1 on “Front box” is done. ") and why in said
    assert said.endswith("Nothing after it was started, and nothing was put back.")


def test_a_plan_the_person_stopped_stays_stopped_and_says_how_its_job_ended(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([step("one", "; sleep 1.5; echo upgraded", undo="undone"), step("two")])
        await until(lambda: job()["state"] == "running")
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        out["stopped"], out["back"] = newest(), await back(newest()["id"])
        async with pantheon_is_back():
            await until(lambda: told)
        out.update(ran=ran(), plan=newest(), told=told, after=await back(newest()["id"]), then=ran())
    ''')
    assert out["stopped"]["state"] == "stopped" and "goes on by itself" in out["stopped"]["said"] and "still runs on “Front box”" in out["back"]
    assert out["plan"]["state"] == "stopped" and out["plan"]["results"][0]["state"] == "done" and out["ran"] == ["one"]
    assert out["told"] == [["“Upgrade”", "Step 1 on “front-box” is done, after the plan was stopped. Nothing after it ran."]]
    assert out["then"] == ["one", "undone"], "and it can be put back now"


def test_a_way_back_cut_off_by_a_restart_goes_on_and_runs_once(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        slow = {"on": "Front box", "do": f"echo one >> {LOG}", "undo": f"echo back1 >> {LOG}; sleep 1.5"}
        await begin([step("zero", undo="back0"), slow])
        task = asyncio.create_task(back(newest()["id"]))
        await until(lambda: "back1" in ran())
        await until(lambda: job(2)["state"] == "running")
        await pantheon_ends(task)
        out["while"] = newest()["state"]
        async with pantheon_is_back():
            await until(lambda: told)
        out.update(ran=ran(), plan=newest(), told=told)
    ''')
    assert out["while"] == "running" and out["ran"] == ["zero", "one", "back1", "back0"]
    assert out["plan"]["state"] == "put_back"


def test_a_change_of_many_machines_goes_on_with_the_one_it_was_at(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([{"do": f"echo one >> {LOG}; sleep 1"}], each=EACH, check=[{"do": f"echo ok >> {LOG}"}])
        await until(lambda: ran().count("one") == 2)
        await until(lambda: job(2)["state"] == "running")
        await pantheon_ends(task)
        async with pantheon_is_back():
            await until(lambda: told)
        out.update(ran=ran(), plan=newest(), told=told)
    '''.replace("EACH", '["Front box", "Ledger box", "Deep store"]'))
    assert out["ran"] == ["one", "ok"] * 3 and out["plan"]["state"] == "done"


def test_a_machine_restarted_in_the_middle_is_said_to_be(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([step("one", "; sleep 2", undo="undone"), step("two")])
        await until(lambda: job()["state"] == "running")
        C._boot = lambda: "another start"
        got = await task
        out.update(ran=ran(), plan=newest(), job=job())
    ''')
    assert out["job"]["state"] == "lost" and "The machine was restarted while it ran. How far it got is not known." in out["plan"]["results"][0]["said"]
    assert out["plan"]["results"][0]["state"] in ("unknown", "failed") and "two" not in out["ran"] and out["plan"]["state"] != "done"


def test_a_person_stops_it_after_hearing_what_that_can_leave(tmp_path):
    out = _walk(tmp_path, r'''
    async def stop(who, sure, admin=False):
        try:
            return await J.stop(who, admin, job()["id"], sure=sure)
        except J.JobRefused as no:
            return [no.status, no.sentence]

    async def main():
        task = begin([step("one", "; echo working; sleep 30", undo="undone"), step("two")])
        await until(lambda: job()["said"])
        out["asked"], out["other"], out["still"] = await stop("ada", False), await stop("bob", True), job()["state"]
        out["going"], out["others"] = J.going("ada", False), J.going("bob", False)
        box["net"] = "down"
        out["silent"] = await stop("ada", True)
        box["net"] = "up"
        out["stopped"] = await stop("ada", True)
        await task
        out.update(ran=ran(), plan=newest(), again=await stop("ada", True), history=[[h["words"], h["command"]] for h in H.history(front())])
    ''')
    assert out["asked"][0] == 409 and "Stopped halfway, it can leave “front-box” half changed. Then its way back runs: echo undone" in out["asked"][1]
    assert out["other"][0] == 404 and out["others"] == [] and out["still"] == "running" and out["going"][0]["said"] == "working\n"
    assert out["silent"] == [409, "“front-box” does not answer now, so the job was not stopped. Try again when it does."]
    assert out["stopped"]["stopping"] or out["stopped"]["state"] == "ended"
    assert out["ran"] == ["one", "undone"] and out["plan"]["state"] == "put_back", "the way back waits for its true end"
    assert "It was stopped by ada after " in out["plan"]["results"][0]["said"] and out["again"] == [409, "It has ended already."]


def test_the_running_card_hears_what_it_says_and_no_secret(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        heard = []
        async def hears(p): heard.append(p)
        with J.heard_by(hears):
            await H.change(front(), "echo working; echo pass''word=tall-wet-fern; sleep 2.5; echo done", job={"owner": "ada"})
        out.update(heard=heard, kept=job()["said"])
    ''')
    tail = out["heard"][-1]["tail"]
    assert "working" in tail and "tall-wet-fern" not in "".join(h["tail"] for h in out["heard"]) + out["kept"]
    assert out["heard"][-1]["job"]["command"].startswith("echo working") and out["heard"][-1]["job"]["can_stop"]


def test_a_machine_set_up_before_this_works_as_it_did(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        from core.database import HostLongJob
        host = front()
        seen = []
        async def old(host, line, *, root):
            seen.append(line)
            return BEFORE_JOBS if line.startswith("@") else {"allowed": True, "exit_code": 0, "output": "ok"} if line == "true" else {
                "allowed": True, "exit_code": 124, "timed_out": True, "output": "half", "error": "Stopped after 300 seconds."}
        H._sent = old
        out["quick"], out["slow"], out["older"] = await H.change(host, "true"), await H.change(host, "slow"), await J.older(host)
        out["seen"], out["rows"] = seen, P._db(lambda db: db.query(HostLongJob).count())
        async def between(host, line, *, root):         # the gate of `B2920`: JSON only, and no word for how far it is
            seen.append(line)
            if line.startswith("@long "):
                try:
                    json.loads(line[6:])
                except ValueError:
                    return {"allowed": False, "error": "That is not a long job.", "exit_code": 1}
                return {"allowed": True, "exit_code": 0, "output": "Started.", "long": "running"}
            return {"allowed": True, "exit_code": 0, "output": "all of it", "stderr": "", "long": "ended"} if line.startswith("@ended") else BEFORE_JOBS
        H._sent, seen[:] = between, []
        out["between"], out["asked"] = await H.change(host, "slow"), [ln[:7] for ln in seen]
        H._sent = sent
        out["now"] = await J.older(host)
    ''')
    assert out["quick"]["output"] == "ok" and out["older"] is True and out["now"] is False and out["rows"] == 0
    assert "cut this one off after a few minutes, and how far it got is not known. Set it up again once: press it on the Network page, then Set up again," in out["slow"]["error"] and out["slow"]["unknown"]
    assert out["between"]["output"] == "all of it" and out["asked"] == ["@long e", "@long {", "@ended "]


def test_a_fix_whose_chat_is_gone_is_told_when_it_ends(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = asyncio.create_task(H.change(front(), f"echo one >> {LOG}; sleep 1", job={"owner": "ada", "step": 2}))
        await until(lambda: job()["state"] == "running")
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        async with pantheon_is_back():
            await until(lambda: told)
            await until(lambda: job()["cleared"])
        out.update(told=told, ran=ran())
    ''')
    assert out["ran"] == ["one"] and out["told"][0][0] == "A job on “front-box” has ended"
    assert out["told"][0][1].endswith("\nIt is done. What was to come after it did not run.") and len(out["told"]) == 1


def test_a_stop_before_its_machine_had_it_keeps_it_from_starting(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        box["net"] = "down"
        task = begin([step("one"), step("two")])
        await until(lambda: job()["silent_since"])
        box["net"] = "up"
        J_ask, held = J._ask, asyncio.Event()
        async def slow(host, line, root):
            if line.startswith("@ended"):
                await held.wait()
            return await J_ask(host, line, root)
        J._ask = slow
        await asyncio.sleep(0.4)
        out["stopped"] = await J.stop("ada", False, job()["id"], sure=True)
        held.set()
        await task
        out["late"] = C.run(lines[0])
        out.update(ran=ran(), plan=newest(), job=job())
    ''')
    assert out["stopped"]["stopping"] and out["ran"] == [] and out["late"]["allowed"] is False
    assert out["job"]["state"] == "never" and out["plan"]["state"] != "done" and "nothing was run" in out["plan"]["results"][0]["said"]


def test_a_plan_another_copy_of_pantheon_carries_on_is_not_put_back_under_it(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([step("one", "; sleep 1", undo="undone")])
        await until(lambda: job()["state"] == "running")
        box["net"] = "down"
        await task
        box["net"] = "up"
        out["let go"] = newest()["state"]
        plan = U._read(newest()["id"])
        took = U._claim(plan)           # by the other copy, which is in its checks now
        await J.wait_for(job())
        out["took"], out["then"], out["back"] = took, newest()["state"], await back(plan["id"])
        out["ran"] = ran()
    ''')
    assert out["let go"] == "running" and out["took"] and out["then"] == "running"
    assert out["back"].startswith("REFUSED It is running now.") and out["ran"] == ["one"]


def test_a_plan_stopped_on_a_machine_with_an_older_gate_can_be_put_back(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        async def old(host, line, *, root):
            if line.startswith("@"):
                return BEFORE_JOBS
            return await asyncio.to_thread(C.run, line)
        H._sent = old
        task = begin([step("one", undo="undone"), step("two", "; sleep 2")])
        await until(lambda: "two" in ran())
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        out["stopped"], out["back"], out["ran"] = newest(), await back(newest()["id"]), ran()
    ''')
    assert "goes on by itself" not in out["stopped"]["said"] and out["stopped"]["results"][1]["said"] == "It was stopped here, so what it did is not known."
    assert not out["back"].startswith("REFUSED") and out["ran"] == ["one", "two", "undone"]


def test_a_key_whose_first_line_fell_to_the_cut_is_hidden_from_whoever_asked(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        body = "\\n".join(["Zm9v" * 17] * 200)
        name = "OPENSSH PRIVATE" + " KEY-----"      # in two, since a scanner looks for whole ones here
        out["got"] = await H.change(front(), f"seq 1 700; printf -- '-----BEGIN {name}\\n{body}\\n-----END {name}\\nafter\\n'")
    ''')
    assert "Zm9vZm9v" not in out["got"]["output"] and "after" in out["got"]["output"]


def test_a_machine_that_is_off_is_not_asked_to_clear_up_at_every_look(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        await H.change(front(), "true")
        box["net"] = "down"
        async with pantheon_is_back():
            await asyncio.sleep(1.5)
        out["asked"] = sum(ln.startswith("@done") for ln in lines)
    ''')
    assert out["asked"] == 1


def test_a_plan_whose_job_goes_on_is_not_called_cut_off(tmp_path):
    """Plans cut off by a crash are told and closed (`B3102`), and this one is not over: not
    while its job runs, and not in the moment between its end and who takes the plan up."""
    out = _walk(tmp_path, r'''
    async def main():
        P._QUIET = timedelta(seconds=-1)
        task = begin([step("one", "; sleep 1.5; echo upgraded"), step("two")])
        await until(lambda: job()["state"] == "running")
        await pantheon_ends(task)
        out["cut"] = [await P.say_cut(lambda row: "ada")]
        await asyncio.sleep(2)
        out["cut"].append(await P.say_cut(lambda row: "ada"))
        out["told"] = list(told)
        P._QUIET = timedelta(minutes=3)
        async with pantheon_is_back():
            await until(lambda: newest()["state"] == "done")
        out["ran"] = ran()
    ''')
    assert out == {"cut": [0, 0], "told": [], "ran": ["one", "two"]}


def test_a_plan_taken_up_again_does_not_go_on_beside_another_on_its_machine(tmp_path):
    out = _walk(tmp_path, r'''
    async def main():
        task = begin([step("one", "; sleep 1"), step("two")])
        await until(lambda: job()["state"] == "running")
        plan_id = newest()["id"]
        await pantheon_ends(task)
        other = begin([step("other", "; sleep 5")])
        await until(lambda: "other" in ran())
        async with pantheon_is_back():
            await until(lambda: told)
        out.update(told=told, ran=ran())
        await other
    ''')
    assert out["ran"] == ["one", "other"]
    assert "stopped partway" in out["told"][0][0] and "Another plan is changing “Front box” now" in out["told"][0][1]
