# SPDX-License-Identifier: AGPL-3.0-or-later
"""An approved command as a job of the machine it runs on. `B3060` to `B3064`.

The owner, 2026-12-26, asked whether long jobs should run to their end: *"Yes, fix
the cut-off"*. Until then Pantheon ended a command after 330 seconds, the host's own
gate after 300, and an upgrade that takes longer was left half done and called failed.

**The job is the machine's, not the connection's.** Every command a person approved is
started by the host's change gate as a process of its own (`netagent/change.py`,
`@long`), whatever it is: a backup, a disk move or an upgrade is the same thing here,
and none is known by its name. Pantheon only asks how it stands. So a connection that
breaks, or a Pantheon that is restarted, changes nothing for it.

**What is not known is not said.** A machine that does not answer is asked again. A job
is over when its machine says how it ended, or says that it can't know (it was
restarted in the middle). One that was not heard to start is told never to (`@never`),
and only then is it said that nothing was run. A name is given to a job here before it
is sent, and a machine takes a name once, so none runs twice.

**It is found again.** Each job is a row (`core.database.HostLongJob`) before it is
sent. While something waits for it here the row says so every little while; one nobody
waits for any more is taken up by `follow_loop`, which waits for its end, writes it
down, carries on with the plan it was a step of (`infra_plan.take_up`) and tells the
person.

It has no more rights for running longer: the approval, the sealed command, the hold
file, the guard, the zones and the account are those of any change, and all are asked
before it starts. A person who may change the host can stop it, and is told first what
that can leave behind.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import json
import logging
import secrets
import time
from datetime import datetime, timedelta
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional

from src.background_tasks import spawn_tracked
from src.jitter import sleep_jittered

logger = logging.getLogger(__name__)

#: How long a start waits on the host for a short command to end, and how long a
#: question waits there for something new to say. A runner answers one thing at a time.
START_WAIT, ASK_WAIT, RUNNER_WAIT = 5, 15, 2
#: Between two questions: soon at first, then less often.
ASK_SECONDS, ASK_MOST = 1.0, 8.0
SILENT_SECONDS, SILENT_MOST, SILENT_LATER = 2.0, 30.0, 600.0
#: How long whoever waits here (a chat's turn) waits for a machine that never said the
#: job had begun, and for one that did and then fell silent. The job is followed after that too.
UNHEARD_SECONDS, UNANSWERED_SECONDS = 60.0, 1800.0
#: A gate of phase 4 of the toolkit (`B2920`) has no word for "never": how long a start may
#: still be on its way there, and the longest it lets a job run.
OLDER_START_SECONDS, OLDER_MINUTES = 20.0, 240
#: How long a row nobody speaks for is taken to have been left, how often one that is
#: waited for is spoken for, and when a machine that never came back is given up.
LEFT_SECONDS, SAYS_SECONDS = 180, 45.0
GIVEN_UP = timedelta(days=8)
KEPT = timedelta(days=14)
FOLLOW_SECONDS = 20.0
SHOWN_CHARS = 6_000
OPEN = ("sent", "running")
#: How a machine, and its sign-in, say that what a person lent one plan is over (`netagent/change.py`, `src/host_ssh.py`).
LENT_IS_OVER = ("or its time is over", "is over, or was taken back")

#: What hears of a job as it goes: the running tool's card in a chat.
_hears: contextvars.ContextVar = contextvars.ContextVar("host_job_hears", default=None)
#: The jobs something here waits for now, and whether Pantheon itself is ending.
_here: set = set()
_leaves = False


def leave() -> None:
    """Pantheon ends now (`app.py`). What waits for a job is cut off by that and by nobody's
    Stop, so its plan is carried on by whoever comes after."""
    global _leaves
    _leaves = True


def leaving() -> bool:
    return _leaves


class JobRefused(Exception):
    """A sentence for the person, and its status."""

    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence, self.status = sentence, status


@contextlib.contextmanager
def heard_by(tell: Optional[Callable[[Dict[str, Any]], Awaitable[None]]]):
    """What runs inside tells `tell` how its jobs go."""
    began = time.monotonic()

    async def and_since(event: Dict[str, Any]) -> None:     # the clock of the card is the tool's, and a plan has many jobs
        await tell({"elapsed_s": int(time.monotonic() - began), **event})
    token = _hears.set(and_since if tell else None)
    try:
        yield
    finally:
        _hears.reset(token)


# ── the rows ─────────────────────────────────────────────────────────────────

def _now() -> datetime:
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


def _db(work: Callable[[Any], Any]) -> Any:
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        return work(db)
    finally:
        db.close()


def _row(row: Any) -> Dict[str, Any]:
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}


def load(job_id: str) -> Optional[Dict[str, Any]]:
    from core.database import HostLongJob
    return _db(lambda db: (lambda r: _row(r) if r else None)(db.get(HostLongJob, job_id)))


def _write(job_id: str, **fields: Any) -> None:
    from core.database import HostLongJob

    def work(db):
        db.query(HostLongJob).filter(HostLongJob.id == job_id).update(fields, synchronize_session=False)
        db.commit()
    _db(work)


def _begin(host: Dict[str, Any], command: str, root: bool, job: Dict[str, Any]) -> str:
    from core.database import HostLongJob
    from src import infra as I
    key = str(job.get("id") or secrets.token_hex(16))

    def work(db):
        db.add(HostLongJob(id=key, host_id=str(host.get("id") or ""), host_name=str(host.get("name") or ""), command=command,
                           root=root, lent=str(host.get("lent") or "") if root else "", account=I.account(job.get("owner")), session_id=job.get("session"), agent_id=str(job.get("agent") or ""),
                           plan_id=job.get("plan"), step=int(job.get("step") or 0), back=bool(job.get("back")), undo=str(job.get("undo") or ""),
                           state="sent", began_at=_now(), spoken_at=_now()))
        db.commit()
    _db(work)
    return key


def _forget(job_id: str) -> None:
    from core.database import HostLongJob

    def work(db):
        db.query(HostLongJob).filter(HostLongJob.id == job_id).delete(synchronize_session=False)
        db.commit()
    _db(work)


@contextlib.asynccontextmanager
async def _spoken_for(job_id: str) -> AsyncIterator[None]:
    """While something here waits for a job, its row says so, to this process and to every
    other copy of Pantheon on the same database."""
    async def goes_on() -> None:
        while True:
            await sleep_jittered(SAYS_SECONDS)
            with contextlib.suppress(Exception):        # said again in a moment
                await asyncio.to_thread(_write, job_id, spoken_at=_now())
    _here.add(job_id)
    saying = spawn_tracked(goes_on())
    try:
        yield
    finally:
        _here.discard(job_id)
        saying.cancel()
        await asyncio.wait([saying])


# ── what the machine is asked ────────────────────────────────────────────────

def _wait_of(host: Dict[str, Any], most: int) -> int:
    return min(most, RUNNER_WAIT) if host.get("backend") == "runner" else most


def way(host: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """The machine as this job's own account is signed in to: the one a person lent root to
    for one plan runs its jobs, and alone may stop them (`B3040`)."""
    return {**host, "lent": row["lent"]} if row.get("lent") else host


async def _ask(host: Dict[str, Any], line: str, root: bool) -> Dict[str, Any]:
    from src import hosts as H
    got = await H._sent(host, line, root=root)
    if not (root and host.get("lent") and line.startswith(("@ended ", "@never "))) or got.get("long"):
        return got
    # What was lent may be over, with the way in it had. Its jobs are read by the change account
    # from then on, and as nothing can start on it any more, that one's word is the last.
    over = any(said in str(got.get("error") or "") for said in LENT_IS_OVER)
    if not over and not line.startswith("@ended "):
        return got
    known = await H._sent({k: v for k, v in host.items() if k != "lent"}, line, root=False)
    return known if known.get("long") and (over or known["long"] != "unknown") else got


async def _start(host: Dict[str, Any], key: str, command: str, root: bool) -> Optional[Dict[str, Any]]:
    """Send it to its machine: what that said, or None where its gate is from before jobs
    and nothing was started. The payload is base64, since such a gate hands the whole line
    to its shell, and a shell runs what stands in `$(...)` inside the quotes of JSON."""
    ask = {"id": key, "do": command, "wait": _wait_of(host, START_WAIT)}
    got = await _ask(host, "@long " + base64.b64encode(json.dumps(ask).encode()).decode(), root)
    if "not a long job" in str(got.get("error") or ""):         # the gate of `B2920` reads JSON, and only that
        got = await _ask(host, "@long " + json.dumps({"id": key, "do": command, "minutes": OLDER_MINUTES}), root)
    if _no_jobs(got):
        return None
    return got


def _refused(got: Dict[str, Any]) -> bool:
    return bool(got.get("refused") or got.get("held") or got.get("allowed") is False or got.get("refused_by") or got.get("rule"))


async def older(host: Dict[str, Any]) -> bool:
    """Whether this machine was set up before jobs ran to their own end, as it says itself."""
    got = await _ask(host, f"@ended {'0' * 32}", False)
    return got.get("v") is None and (bool(got.get("long")) or _no_jobs(got))


def _no_jobs(got: Dict[str, Any]) -> bool:
    """The answer of a gate from before jobs, which took the question for a command."""
    return not got.get("long") and got.get("exit_code") == 127 or "not a guarded change" in str(got.get("error") or "")


# ── how it went, in words ────────────────────────────────────────────────────

def shown(text: Any) -> str:
    """What a job said, without the secrets that name themselves, and without the rest of
    a key whose first line fell to the cut."""
    from src.device_secrets import HIDDEN, said
    text = str(text or "")
    ends, begins = text.find("-----END "), text.find("-----BEGIN ")
    if ends >= 0 and not 0 <= begins < ends:
        cut = text.rfind("characters left out]", 0, ends)
        text = (text[:text.find("\n", cut) + 1] if cut >= 0 else "") + HIDDEN + text[ends:].partition("\n")[2]
    return said(text)


def took(seconds: Any) -> str:
    s = max(0, int(seconds or 0))
    one = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"      # noqa: E731
    return one(s, "second") if s < 60 else one(s // 60, "minute") if s < 3600 else f"{one(s // 3600, 'hour')} {one(s % 3600 // 60, 'minute')}"


def _ended(got: Dict[str, Any], row: Optional[Dict[str, Any]], host: Dict[str, Any]) -> Dict[str, Any]:
    """A machine's word on how a job ended, in the shape every change answers in."""
    out = {k: got[k] for k in ("allowed", "exit_code", "output", "stderr", "stdout", "ran_for", "timed_out") if k in got}
    name, asks, code = str((row or {}).get("host_name") or host.get("name") or ""), shown(got.get("asks")), got.get("exit_code")
    if got.get("long") == "lost":
        why = ("The machine was restarted while it ran" if got.get("restarted") else
               "What kept watch over it there was ended" if got.get("v") else str(got.get("output") or "It was cut off").rstrip("."))
        return {"output": out.get("output") or "" if got.get("v") else "", "exit_code": 1, "unknown": True,
                "error": f"{why}. How far it got is not known." if "not known" not in why else why}
    if got.get("error"):
        return {**out, "error": got["error"], "exit_code": code if code is not None else 1}
    if got.get("stopped"):
        who = (row or {}).get("stopped_by")
        return {**out, "stopped": True, "ran": True, "error": f"It was stopped{f' by {who}' if who else ''} after {took(got.get('ran_for'))}."}
    if got.get("signal") in (1, 2, 9, 15):
        return {**out, "unknown": True, "error": f"It was ended on “{name}” itself, as a restart does or somebody there. How far it got is not known."}
    if got.get("timed_out"):
        return {**out, "unknown": True, "error": f"“{name}” cut it off after {OLDER_MINUTES // 60} hours. {renew(host)}"}
    if code and asks:
        return {**out, "error": f"exit {code}. It asked “{asks}”, and nobody can answer there."}
    return out


def renew(host: Dict[str, Any]) -> str:
    """What a person does once on a machine set up before this."""
    how = ("Update the network agent there and restart it" if host.get("backend") in ("runner", "netagent") else
           "Set it up again once: press it on the Network page, then Set up again, or run its Setup script from Settings → Host access")
    return f"{how}. From then on its jobs run to their own end."


NEVER = {"error": "It never started there, so nothing was run.", "exit_code": 1}


def public(row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """A job as a page shows it: how it stands, in a sentence, and what stopping it means."""
    now = now or _now()
    ends = row.get("ended_at") or now
    silent = int((now - row["silent_since"]).total_seconds()) if row.get("silent_since") and row["state"] in OPEN else 0
    name, words = row["host_name"], ""
    if row["state"] not in OPEN:
        words = {"never": "It never started.", "lost": "How it ended is not known."}.get(row["state"], "It has ended.")
    elif silent >= 20:
        words = (f"“{name}” has not answered for {took(silent)}. " + ("The job goes on there by itself, and Pantheon keeps asking." if row["state"] == "running" else
                                                                     "Whether it started there is not known yet."))
    elif row.get("cant_stop"):
        words = f"Part of it runs as root, and this account may not end that. End it on “{name}” itself."
    elif row.get("stopping"):
        words = "Stopping. It gets half a minute to end by itself."
    elif row.get("asks"):
        words = f"It looks like it waits for an answer: “{row['asks']}”. Nobody can answer there, so stop it, and ask for it in a way that asks nothing."
    elif row.get("quiet_since") and (now - row["quiet_since"]).total_seconds() >= 60:
        words = f"It has said nothing new for {took((now - row['quiet_since']).total_seconds())}, and still runs."
    undo = row.get("undo") or ""
    after = ("" if row.get("back") else f" Then its way back runs: {undo}" if undo and row.get("plan_id") else
             " There is no way back in this plan." if row.get("plan_id") else "")
    return {"id": row["id"], "host": name, "command": row["command"], "state": row["state"], "plan": row.get("plan_id") or "", "step": row.get("step") or 0,
            "back": bool(row.get("back")), "ran_for": max(0, int((ends - row["began_at"]).total_seconds())), "said": row.get("said") or "", "words": words,
            "asks": row.get("asks") or "", "silent_for": silent, "stopping": bool(row.get("stopping")), "can_stop": row["state"] in OPEN and not row.get("stopping"),
            "stop_says": f"Stop this on “{name}”? {row['command']}\n\nStopped halfway, it can leave “{name}” half changed.{after}"}


# ── waiting for one ──────────────────────────────────────────────────────────

async def _tell(row: Dict[str, Any]) -> None:
    hears = _hears.get()
    if hears is None:
        return
    p = public(row)
    try:
        await hears({"tail": p["said"][-2000:], "job": {k: v for k, v in p.items() if k != "said"}})
    except Exception:  # noqa: BLE001 — a card that is gone stops nobody's work
        logger.debug("a job's progress was not told", exc_info=True)


async def _keep(row: Dict[str, Any], **fields: Any) -> None:
    fields = {k: v for k, v in fields.items() if row.get(k) != v}
    row.update(fields)
    if fields:
        await asyncio.to_thread(_write, row["id"], **fields, spoken_at=_now())


async def _follow(host: Dict[str, Any], row: Dict[str, Any], got: Optional[Dict[str, Any]], *, patient: bool) -> Optional[Dict[str, Any]]:
    """Ask until its machine says how it ended: that, or None where whoever waits here has
    waited long enough for a machine that does not answer. `patient` waits for days."""
    key, root, name = row["id"], bool(row["root"]), row["host_name"]
    began, broke, pause, v, seen = time.monotonic(), 0.0, SILENT_SECONDS, 0, -1
    first_error = ""
    while True:
        if got is None:
            line = f"@ended {key}" + (f" {_wait_of(host, ASK_WAIT)} {seen}" if v >= 2 else "")
            got = await _ask(host, line, root)
        now, stands = time.monotonic(), got.get("long")
        v = int(got.get("v") or v)
        heard = row["state"] == "running"
        if stands == "unknown" and not heard and (v >= 2 or now - began >= OLDER_START_SECONDS):
            got = await _ask(host, f"@never {key}", root) if v >= 2 else {"long": "never"}
            stands = got.get("long")
        if stands == "never":
            return await _over(row, "never", dict(NEVER))
        if stands in ("unknown", "cleared") and heard:
            return await _over(row, "lost", {"exit_code": 1, "unknown": True, "output": row.get("said") or "",
                                             "error": f"“{name}” does not know that job any more, so how it ended is not known."})
        if stands == "ended" or stands == "lost":
            now_row = await asyncio.to_thread(load, key) or row       # who stopped it may have been written by another
            return await _over(row, stands, _ended(got, now_row, host))
        if stands == "running":
            broke, pause = 0.0, SILENT_SECONDS
            quiet = _now() - timedelta(seconds=int(got.get("quiet") or 0))
            if row.get("quiet_since") and abs((quiet - row["quiet_since"]).total_seconds()) < 3:
                quiet = row["quiet_since"]      # the same moment, as two clocks have it
            await _keep(row, state="running", silent_since=None, quiet_since=quiet, asks=shown(got.get("asks")), stopping=bool(got.get("stopping")),
                        cant_stop=bool(got.get("cant_stop")), **({"said": shown(got.get("output"))[-SHOWN_CHARS:]} if v >= 2 else {}))
            seen = int(got.get("seq") or 0)
            await _tell(row)
            age = now - began
            await asyncio.sleep(ASK_SECONDS if age < 60 else min(ASK_MOST, ASK_SECONDS + age / 120))
        else:       # it did not answer, or only that it is held: the job goes on without either
            first_error = first_error or str(got.get("error") or "")
            broke = broke or now
            if not row.get("silent_since"):
                await _keep(row, silent_since=_now())
            await _tell(row)
            if not patient and now - broke >= (UNANSWERED_SECONDS if heard else UNHEARD_SECONDS):
                row["why"] = first_error
                return None
            if patient and _now() - row["began_at"] > GIVEN_UP and now - broke > 3600:
                return await _over(row, "lost", {"exit_code": 1, "unknown": True, "error": f"“{name}” never answered again, so how it ended is not known."})
            await asyncio.sleep(pause)
            pause = min(pause * 1.6, SILENT_LATER if patient and now - broke > 3600 else SILENT_MOST)
        got = None


async def _over(row: Dict[str, Any], state: str, result: Dict[str, Any]) -> Dict[str, Any]:
    kept = {**result, **{k: shown(result[k]) for k in ("output", "stderr", "stdout", "error") if isinstance(result.get(k), str)}}
    said = "\n".join(str(kept[k]).rstrip() for k in ("output", "stdout", "stderr") if kept.get(k))
    await _keep(row, state=state, result=json.dumps(kept), said=said[-SHOWN_CHARS:], ended_at=_now(), silent_since=None, asks="", stopping=False, cant_stop=False)
    return kept


async def run(host: Dict[str, Any], command: str, *, root: bool, job: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Run an approved command to its own end and say how it ended. None where the
    machine's gate is from before jobs: nothing was started. `open` in the answer says it
    may still run there, and is followed from now on by `follow_loop`."""
    key = await asyncio.to_thread(_begin, host, command, root, job or {})
    done = False
    async with _spoken_for(key):
        try:
            row = await asyncio.to_thread(load, key)
            got = await _start(host, key, command, root)
            if got is None or _refused(got) and not got.get("long"):
                done = True
                if got is None and job is not None:
                    job["old_gate"] = True
                await asyncio.to_thread(_forget, key)
                return got
            result = await _follow(host, row, got if got.get("long") else {"error": got.get("error") or "No answer."}, patient=False)
            done = result is not None
            if result is not None:
                if not (job or {}).get("plan"):     # a plan settles it once it has written it down
                    await asyncio.to_thread(settle, key)
                return result
            heard = row["state"] == "running"
            return {"exit_code": 1, "unknown": True, "open": True, "output": row.get("said") or "", "error":
                    f"“{host.get('name')}” stopped answering. The job goes on there by itself. How it ends is not known yet, and is told once it answers." if heard else
                    f"{row.get('why') or 'It did not answer.'} Whether it started there is not known. It is looked at again until “{host.get('name')}” answers."}
        finally:
            if not done:        # whoever waited is gone, so the loop takes it up at its next look
                await asyncio.shield(asyncio.to_thread(_write, key, spoken_at=_now() - timedelta(days=1)))


async def look(host: Dict[str, Any], key: str, *, root: bool) -> Dict[str, Any]:
    """How a job stands, asked once: `state` is `running`, `silent`, `ended`, `never` or
    `lost`; `result` as `run` gives it, once it is over."""
    row = await asyncio.to_thread(load, key)
    if row and row["state"] not in OPEN:
        return {"state": row["state"], "result": json.loads(row["result"] or "{}")}
    got = await _ask(way(host, row or {}), f"@ended {key}", root)
    stands = got.get("long")
    if stands in ("ended", "lost"):
        result = _ended(got, row, host)
        if row:
            await _over(row, stands, result)
        return {"state": stands, "result": result}
    if stands is None and row is None and _no_jobs(got):
        return {"state": "lost", "result": {"exit_code": 1, "unknown": True, "error": f"Pantheon stopped here. {renew(host)}"}}
    if stands in ("running", None):
        return {"state": "running" if stands else "silent", "result": {}}
    return {"state": "silent" if row and row["state"] == "sent" else "lost", "result": {}}       # `follow_loop` settles one that was never heard


async def wait_for(row: Dict[str, Any]) -> Dict[str, Any]:
    """The end of a job that was left, however long that is."""
    from src import hosts as H
    if row["state"] not in OPEN:
        return json.loads(row["result"] or "{}")
    async with _spoken_for(row["id"]):
        await asyncio.to_thread(_write, row["id"], spoken_at=_now())
        host = await asyncio.to_thread(H.load, row["host_id"])
        if host is None:
            return await _over(row, "lost", {"exit_code": 1, "unknown": True, "error": f"“{row['host_name']}” is not set up here any more, so how it ended is not known."})
        return await _follow(way(host, row), row, None, patient=True) or dict(NEVER)


# ── stopping one ─────────────────────────────────────────────────────────────

async def stop(user: Optional[str], admin: bool, job_id: str, *, sure: bool) -> Dict[str, Any]:
    """A person's Stop on a job: they may change its machine, and have been told what it can
    leave behind. How the job stands then."""
    from src import hosts as H
    from src.events import record_access_audit
    row = await asyncio.to_thread(load, job_id)
    host = await asyncio.to_thread(H.load, row["host_id"]) if row else None
    if row is None or host is None or not await asyncio.to_thread(H.may_change, host, user, admin=admin):
        raise JobRefused("That job is not here any more.", 404)
    if row["state"] not in OPEN:
        raise JobRefused("It has ended already.", 409)
    if not sure:
        raise JobRefused(public(row)["stop_says"], 409)
    await asyncio.to_thread(_write, job_id, stopped_by=user or "")
    got = await _ask(way(host, row), f"@stop {job_id}", bool(row["root"]))
    stands = got.get("long")
    await asyncio.to_thread(record_access_audit, "host_job_stopped", actor=user or "", actor_id="", subject="host", subject_id=row["host_id"],
                            detail={"host": row["host_name"], "command": row["command"][:2000], "plan": row["plan_id"] or "", "step": row["step"],
                                    "error": "" if stands else str(got.get("error") or "no answer")[:300]})
    if not stands:
        await asyncio.to_thread(_write, job_id, stopped_by="")
        raise JobRefused(f"“{row['host_name']}” was set up before a job could be stopped from here. {renew(host)}" if _refused(got) or got.get("exit_code") == 127 else
                         f"“{row['host_name']}” does not answer now, so the job was not stopped. Try again when it does.", 409)
    if stands in ("running", "never"):      # `never`: it had not begun, and won't now
        await asyncio.to_thread(_write, job_id, stopping=True)
    return public(await asyncio.to_thread(load, job_id))


def going(user: Optional[str], admin: bool) -> List[Dict[str, Any]]:
    """The jobs that run now on machines this person may change, newest first."""
    from core.database import HostLongJob
    from src import hosts as H
    rows = _db(lambda db: [_row(r) for r in db.query(HostLongJob).filter(HostLongJob.state.in_(OPEN)).order_by(HostLongJob.began_at.desc()).limit(200).all()])
    hosts = {hid: H.load(hid) for hid in {r["host_id"] for r in rows}}
    return [public(r) for r in rows if hosts.get(r["host_id"]) and H.may_change(hosts[r["host_id"]], user, admin=admin)]


def of_plans(db: Any, plan_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """The jobs that still run for these plans."""
    from core.database import HostLongJob
    out: Dict[str, List[Dict[str, Any]]] = {}
    if plan_ids:
        for r in db.query(HostLongJob).filter(HostLongJob.plan_id.in_(plan_ids), HostLongJob.state.in_(OPEN)).all():
            out.setdefault(r.plan_id, []).append(public(_row(r)))
    return out


def waits(db: Any, plan_id: str) -> bool:
    """Whether a job of this plan runs, or has an end that is not on the plan yet."""
    from core.database import HostLongJob
    return db.query(HostLongJob.id).filter(HostLongJob.plan_id == plan_id, HostLongJob.settled.is_(False)).first() is not None


# ── the ones nobody waits for any more ───────────────────────────────────────

def _left(db: Any) -> List[Dict[str, Any]]:
    from core.database import HostLongJob
    rows = db.query(HostLongJob).filter(HostLongJob.settled.is_(False), HostLongJob.spoken_at < _now() - timedelta(seconds=LEFT_SECONDS)).all()
    return [_row(r) for r in rows if r.id not in _here]


def settle(job_id: str) -> None:
    """Its end is written where it belongs, and nobody has to be told of it."""
    _write(job_id, settled=True)


async def _take_up(row: Dict[str, Any]) -> None:
    """A job whose chat was stopped, or whose Pantheon was: wait for its end, and put that
    where it belongs."""
    from src import infra_resume as P
    try:
        if row["plan_id"] and await P.take_up(row["plan_id"], row["id"]):
            return
        was_open = row["state"] in OPEN
        result = await wait_for(row)
        await asyncio.to_thread(settle, row["id"])
        if was_open:
            await _say_alone(row, result)
    except Exception:  # noqa: BLE001 — looked at again at the next round
        logger.warning("a job on a host was not followed", exc_info=True)


async def _say_alone(row: Dict[str, Any], result: Dict[str, Any]) -> None:
    """A fix's step that ended after its chat had: written down, and told."""
    from src import hosts as H
    from src.agent_tools.hosts_tools import _audit
    owner = await asyncio.to_thread(owner_of, row["account"])
    host = await asyncio.to_thread(H.load, row["host_id"]) or {"id": row["host_id"], "name": row["host_name"]}
    await asyncio.to_thread(_audit, host, owner, row["agent_id"] or None, row["step"] or 0, row["command"], result, tier="once" if row["lent"] else "root" if row["root"] else "change")
    if row["lent"]:         # nothing comes after it, so what a person lent it goes back (`B3040`)
        from src.access_asks import over_there
        await over_there(host, row["lent"], owner or "")
    ok = not result.get("error") and result.get("exit_code") == 0
    how = "It is done." if ok else str(result.get("error") or f"It failed (exit {result.get('exit_code')}).")
    await asyncio.to_thread(tell, owner, f"A job on “{row['host_name']}” has ended", f"{row['command'][:200]}\n{how} What was to come after it did not run.", row["id"])


def owner_of(account: str) -> Optional[str]:
    from src import infra as I
    from src.auth_manager_access import shared_auth_manager
    return next((n for n in (shared_auth_manager().users or {}) if I.account(n) == account), None)


def tell(owner: Optional[str], title: str, body: str, subject: str) -> None:
    from src import notifications
    from src.owner_ids import account_id_of
    who = account_id_of(owner)
    if who:
        notifications.file([who], kind="infra", actor_id=None, title=title, body=shown(body), link="#/infrastructure", subject=subject)


#: When a machine that did not answer is asked again to clear what it kept.
_clear_later: Dict[str, float] = {}


async def _clear_up() -> None:
    """What the machines kept of jobs that are written down here is cleared there, many at
    once, and old rows go."""
    from core.database import HostLongJob
    from src import hosts as H

    def work(db):
        db.query(HostLongJob).filter(HostLongJob.settled.is_(True), HostLongJob.began_at < _now() - KEPT).delete(synchronize_session=False)
        db.commit()
        out: Dict[Any, List[str]] = {}
        for r in db.query(HostLongJob).filter(HostLongJob.settled.is_(True), HostLongJob.cleared.is_(False), HostLongJob.state == "ended").limit(500):
            out.setdefault((r.host_id, bool(r.root) and not r.lent), []).append(r.id)      # what was lent is over by now
        return out
    for (host_id, root), ids in (await asyncio.to_thread(_db, work)).items():
        if time.monotonic() < _clear_later.get(host_id, 0.0):
            continue
        host = await asyncio.to_thread(H.load, host_id)
        ids = ids[:40]
        got = await _ask(host, "@done " + " ".join(ids), root) if host else {"long": "cleared"}
        if got.get("long") == "cleared" or _refused(got):       # an older gate clears its own after a week
            for key in ids:
                await asyncio.to_thread(_write, key, cleared=True)
        else:       # it does not answer, and there is no hurry
            _clear_later[host_id] = time.monotonic() + SILENT_LATER * 6


async def follow_loop() -> None:
    """For as long as Pantheon runs, on the one copy that leads (`app.py`)."""
    clearing: Optional[asyncio.Task] = None     # beside it, since a machine that is off is waited for
    while True:
        try:
            for row in await asyncio.to_thread(_db, _left):
                await asyncio.to_thread(_write, row["id"], spoken_at=_now())
                spawn_tracked(_take_up(row))
            if clearing is None or clearing.done():
                clearing = spawn_tracked(_clear_up())
        except Exception:  # noqa: BLE001 — looked at again in a moment
            logger.warning("jobs on hosts were not looked at", exc_info=True)
        await sleep_jittered(FOLLOW_SECONDS)


__all__ = ["JobRefused", "follow_loop", "going", "heard_by", "leave", "leaving", "load", "look", "of_plans", "older", "owner_of", "public", "renew", "run", "settle", "shown", "stop",
           "tell", "took", "wait_for", "way"]
