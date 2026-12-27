# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plan goes on after Pantheon was restarted in the middle of one of its jobs. `B3062`.

A step that takes an hour outlives a restart on its own machine (`src/host_jobs.py`), and
its plan must not be lost with the chat that carried it out. `take_up` waits for the true
end of that step and goes on from there, by the very steps the person approved: the
next steps and the checks, or the way back if it failed. A step that was sent once is never
sent again.

**It goes on only as what was approved.** Everything is asked again as before a start: that
the things, the logins and the machines are those of the card, that the person may still
change them, that the zones are drawn as they were. Where one is not, or Pantheon was away
for longer than `AWAY`, nothing more is started and nothing is put back: the end of the step
is written down, the person is told, and *Put it back* is theirs to press.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from src import access_asks as Q
from src import host_jobs as J
from src import infra_plan as P

logger = logging.getLogger(__name__)

#: A yes is for now. After a longer absence what comes next is the person's to start.
AWAY = timedelta(hours=1)


def _read(plan_id: str) -> Optional[Dict[str, Any]]:
    from core.database import InfraPlan

    def work(db):
        row = db.get(InfraPlan, plan_id)
        if row is None:
            return None
        return {"id": row.id, "state": row.state, "live": P._live(row), "updated_at": row.updated_at, "session_id": row.session_id, "owner": P.owner_of(row),
                "title": row.title, "said": row.said or "", **{k: json.loads(getattr(row, k) or d) for k, d in (("plan", "{}"), ("card", "{}"), ("results", "[]"), ("saved", "{}"))}}
    return P._db(work)


def _claim(plan: Dict[str, Any]) -> bool:
    """In one step, and only as it was read, so of two copies of Pantheon one goes on with it."""
    from core.database import InfraPlan

    def work(db):
        took = db.query(InfraPlan).filter(InfraPlan.id == plan["id"], InfraPlan.state == plan["state"], InfraPlan.updated_at == plan["updated_at"]).update(
            {"updated_at": P._now()}, synchronize_session=False)
        db.commit()
        return bool(took)
    return P._db(work)


def _name_of(plan: Dict[str, Any], job_id: str) -> str:
    return next((k for k, v in plan["saved"].items() if v == job_id and k.startswith(("job:", "back:"))), "")


async def take_up(plan_id: str, job_id: str) -> bool:
    """Go on with the plan this job was a step of. False where the plan does not wait for it
    (it is gone, or has its end already), so the job is its own to settle."""
    plan = await asyncio.to_thread(_read, plan_id)
    name = _name_of(plan, job_id) if plan else ""
    if not name:
        return False
    if plan["live"]:
        return True         # carried out by another: looked at again if that one ends too
    job = await asyncio.to_thread(J.load, job_id)
    if job is None:
        return False
    if plan["state"] not in ("running", "undoing") or P.on_consoles(plan["plan"]):
        await J.wait_for(job)
        if P.on_consoles(plan["plan"]) and plan["state"] in ("running", "undoing"):
            return True     # what was typed on a console is taken back by `infra_plan.recover`
        await _came_late(plan_id, job)
        return True
    if not await asyncio.to_thread(_claim, plan):
        return True
    away = P._now() - plan["updated_at"]
    logger.info("a plan is taken up again at %s", name)
    async with P._said_to_run(plan_id):
        result = await J.wait_for(job)
        if name.startswith("job:"):
            run = _run(plan, job)
            run.access = await asyncio.to_thread(Q.kept, plan["saved"].get(P.LENT), plan["owner"])      # `B3040`
            async with P.lending(run):
                title, said = await _go_on(run, plan, job, int(name[4:]), result, away)
    if name.startswith("back:"):
        await asyncio.to_thread(P.let_go, plan_id)          # it is this one's to carry on, and not running
        try:
            said = await P.put_back(plan["owner"], plan_id, cut_off=plan["state"] == "running")
        except P.I.InfraRefused as e:
            said = e.sentence
            await asyncio.to_thread(P._keep, plan_id, state="failed", said=f"Not all of it was put back. {said}")
        title = f"“{plan['title']}” did not go through"
    await asyncio.to_thread(J.settle, job_id)
    await asyncio.to_thread(J.tell, plan["owner"], title, said, plan_id)
    return True


async def _came_late(plan_id: str, job: Dict[str, Any]) -> None:
    """The plan was stopped, and the job it was on has ended since: written on its step."""
    plan = await asyncio.to_thread(_read, plan_id)
    name = _name_of(plan, job["id"]) if plan else ""
    if not name or plan["live"]:
        return              # *Put it back* had it first
    what, _, n = name.partition(":")
    run = _run(plan, job)
    row = next((r for r in plan["results"] if r.get("step") == int(n)), None)
    now = await asyncio.to_thread(J.load, job["id"]) or job
    got = await run.answered({"n": int(n), "root": job["root"]}, _host(job), job["command"], json.loads(now["result"] or "{}"), name)
    if row is not None:
        P._came_to(row, what, got)
    how = "is done" if got["ok"] else "ended, and it is not known how" if got["unknown"] else "failed"
    said = f"{'Putting back step' if what == 'back' else 'Step'} {n} on “{job['host_name']}” {how}, after the plan was stopped. Nothing after it ran."
    back = [r.get("back") for r in plan["results"] if r.get("back")]
    state = "put_back" if what == "back" and all(b == "done" for b in back) else plan["state"]
    await asyncio.to_thread(P._keep, plan_id, results=plan["results"], saved=P._plain(run), said=said, state=state)
    await run.written()
    await asyncio.to_thread(J.tell, plan["owner"], f"“{plan['title']}”", said if got["ok"] else f"{said}\n{got['said'][:400]}", plan_id)


def _host(job: Dict[str, Any]) -> Dict[str, Any]:
    return J.way({"id": job["host_id"], "name": job["host_name"]}, job)


def _run(plan: Dict[str, Any], job: Dict[str, Any]) -> P._Run:
    run = P._Run(plan["owner"], plan["session_id"], job["agent_id"] or None, None)
    run.plan_id, run.saved, run.names = plan["id"], dict(plan["saved"]), P._saves(plan["plan"])
    return run


async def _go_on(run: P._Run, plan: Dict[str, Any], job: Dict[str, Any], n: int, result: Dict[str, Any], away: timedelta) -> Tuple[str, str]:
    """From the end of step `n`: the rest of the plan, or its way back. A title and a sentence
    for the person."""
    results = plan["results"]
    got = await run.answered({"n": n, "root": job["root"]}, _host(job), job["command"], result, f"job:{n}")
    row = next((r for r in results if r.get("step") == n), None)
    if row is None:
        row = {"step": n, "on": job["host_name"], "what": job["command"], "ok": False}
        results.append(row)
    P._came_to(row, "job", got)
    if P._to_undo(row) and job["undo"]:
        row["undo"] = job["undo"]
    await asyncio.to_thread(P._keep, plan["id"], results=results, saved=P._plain(run))
    await run.written()
    title = plan["title"]
    how = "is done" if got["ok"] else "ended, and it is not known how far it got" if got["unknown"] else "failed"

    async def hold(why: str) -> Tuple[str, str]:
        said = f"Step {n} on “{row['on']}” {how}. {why} Nothing after it was started, and nothing was put back."
        await asyncio.to_thread(P._keep, plan["id"], state="stopped", results=results, saved=P._plain(run), said=said)
        return f"“{title}” stopped partway", said
    try:
        steps, checks, zones, problem = await _as_approved(plan, run, n, got["ok"])
        only_looks = got["ok"] and n == len(steps)
        if away > AWAY and not only_looks:
            problem = f"Pantheon was away for {J.took(away.total_seconds())}, so the rest is yours to start."
        if problem:
            return await hold(problem)
        for r in results:
            if r.get("step") and r["step"] != n and r["state"] == "done":
                run.past[r["step"]] = r
        run.past[n] = got
        with P._alone(steps, title) as busy:
            if busy:
                return await hold(busy)
            done = await P._carried(run, plan["plan"], steps, checks, plan["id"], zones, results)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — said on the plan, whatever this was
        if not isinstance(e, P.PlanRefused):
            logger.warning("a plan was not carried on", exc_info=True)
        return await hold(str(e) if isinstance(e, P.PlanRefused) else "Pantheon could not go on with it.")
    now = await asyncio.to_thread(_read, plan["id"])
    said = (now or {}).get("said") or _said(done["text"])
    return f"“{title}” is done" if done["ok"] else f"“{title}” did not go through", said


def _said(text: str) -> str:
    return text.splitlines()[0]


async def _as_approved(plan: Dict[str, Any], run: P._Run, n: int, went_well: bool) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[List[str]], str]:
    """The plan's steps and checks on the map as it is now, and why it can't go on as it was
    approved, or ""."""
    card, what = plan["card"], plan["plan"]
    whole = await asyncio.to_thread(P._db, lambda db: P._map(db, run.owner, run.agent))
    _, steps, checks = P.fit(what, whole)
    P.as_lent(steps, checks, run.access)
    for s in steps[:n]:
        if s.get("moves"):
            run.moved(s["moves"], s["moves"]["to"])
    problem, zones = await P.still_as_seen(what, steps, checks, whole, run.owner, card.get("targets"), P.edges(card),
                                           ((card.get("drawing") or {}).get("digest") or ""), run.access)
    rest = steps[n:] if went_well else []
    if not problem:
        for act in [a for s in rest for a in (s, s.get("undo")) if a]:
            known = P.known_to(act.get("lot"), run.saved, run.names)
            used = P.R.slots(act["request"]) if act.get("request") else [k for k in run.names if f"{{{k}}}" in act.get("do", "")]
            later = {k for s in rest for k in ((s.get("request") or {}).get("save") or {})}
            gone = [k for k in used if k in run.names and k not in known and k not in later]
            if gone:
                problem = f"The rest of it needs {{{gone[0]}}}, a one-time value that was not kept."
                break
    return steps, checks, zones, problem or await run.ready(rest, checks) or ""


__all__ = ["AWAY", "take_up"]
