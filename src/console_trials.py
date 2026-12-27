# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a change on a console stands on before Apollo types it: a rehearsal on a
spare, what it can take down, and a way back that does not run through it.
`B2796`, `D-2026-12-25-21`.

The owner, 2026-12-25: *"MUST be safeguarded and protected with zero destructive
commands unless backed up by tested blast radius, and other failsafes..."*

**Tested** means Pantheon saw it happen. A model saying it is safe is not a test,
and neither is a note, a person's "that worked last time" or a page in a manual.
`rehearse` types the very lines on a spare the person marked: a device of the
same model on the same version, with another serial number. It looks whether the
checks say what the plan expects, undoes it, and compares the whole configuration
with how it was, line by line. Only when all of that holds is it kept, tied to:

  * the exact lines, their undo and the checks;
  * the serial number, model and version of the device they are for;
  * what the map says depends on that device.

Change any of them and it counts for nothing. So it does after `FRESH`. A device
with no spare is changed by a person on its console, with the lines written out.

**The blast radius** is read off the map (`touches`): what runs in the thing, what
is connected to it, and what the machine Pantheon runs on can no longer get to
without it. All of it is named on the card, and what answered before must answer
after. Where the map shows nothing, the answer is "not known", and nothing runs.

**The way back** is typed on the same console, so that console must be reachable
with the thing gone (`path_problem`): from the machine Pantheon runs on to the
console server, by lines on the map that do not pass through it. What the
out-of-band network itself stands on is never changed by Apollo at all.

What a spare does not show: anything that depends on what is plugged into the
real one, or on configuration the two do not share. How many lines differ is on
the card. In the lines the change itself brings or takes away they may not differ
(`_not_the_same_there`), when it is rehearsed and again before it is typed: there
the undo would take away what was there, or put back what never was.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from src import console_words as CW
from src import consoles as C
from src import infra as I
from src.infra_request import holds

logger = logging.getLogger(__name__)

FRESH = timedelta(days=7)
LINES_MAX = 40


# ── the lines of a plan ──────────────────────────────────────────────────────

def clean_lines(raw: Any, what: str) -> List[str]:
    """The lines one step types, each one Apollo may type, or `LineRefused`."""
    lines = [raw] if isinstance(raw, str) else raw
    if not isinstance(lines, list) or not lines or len(lines) > LINES_MAX:
        raise CW.LineRefused(f"{what} types a list of lines, at most {LINES_MAX}.")
    out = []
    for line in lines:
        text = CW.plain(str(line).strip())
        why = CW.never(text)
        if why:
            raise CW.LineRefused(f"{what}: {why}")
        out.append(text)
    if not any(not CW.look("show", ln) for ln in out):
        raise CW.LineRefused(f"{what} only looks. Use `infra read` with “say” for that.")
    return out


def device(entry: Dict[str, Any], what: str) -> Dict[str, Any]:
    """The console a step may type on, from the map, or `ConsoleRefused`."""
    c = entry.get("console")
    if not c:
        raise C.ConsoleRefused(f"{what} types on the console of “{entry['name']}”, and none is set up. A person sets one up on "
                               "the Network page.")
    if c["family"] not in CW.CHANGES or c["apollo"] != "change":
        raise C.ConsoleRefused(f"{what}: Apollo may look on the console of “{entry['name']}” and not change anything there. "
                               "Write the lines out for the person instead.")
    if not all(c["facts"].get(k) for k in ("serial", "model", "version")):
        raise C.ConsoleRefused(f"{what}: “{entry['name']}” did not say its serial number, model and version when its console was "
                               "tried, so a rehearsal can't be tied to it. The person types this one.")
    return c


def spare_for(entry: Dict[str, Any], whole: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The spare like `entry`: marked by a person, same model, same version,
    another serial number."""
    mine = entry["console"]
    marked = [e for e in whole if (e.get("console") or {}).get("twin") and e["id"] != entry["id"]]
    for e in marked:
        c = e["console"]
        if c["family"] == mine["family"] and c["apollo"] == "change" and c["facts"].get("serial") not in (None, "", mine["facts"]["serial"]) \
                and all(c["facts"].get(k) == mine["facts"][k] for k in ("model", "version")):
            return e
    said = f"“{entry['name']}” is a {mine['facts']['model']} on {mine['facts']['version']}"
    near = [f"“{e['name']}” ({e['console']['facts'].get('model') or 'not tried'} on {e['console']['facts'].get('version') or '?'})"
            for e in marked]
    raise C.ConsoleRefused(f"{said}, and there is no spare like it to rehearse on" + (f": only {', '.join(near)}" if near else "")
                           + ". So Apollo does not change it. Write out the lines, what to check and the undo, and the person "
                             "types them on its console.")


# ── the map: what it can take down, and the way back ─────────────────────────

def _inside(whole: List[Dict[str, Any]], top: str) -> set:
    out, more = {top}, True
    while more:
        add = {e["id"] for e in whole if e.get("inside") in out} - out
        out, more = out | add, bool(add)
    return out


def _reached(whole: List[Dict[str, Any]], start: str, without: set) -> set:
    """Everything the map has a way to from `start` that does not pass through
    `without`. A line and *runs inside* are both a way."""
    if start in without:
        return set()
    ways: Dict[str, set] = {}
    for e in whole:
        for to in [k["to"] for k in e.get("links") or []] + ([e["inside"]] if e.get("inside") else []):
            ways.setdefault(e["id"], set()).add(to)
            ways.setdefault(to, set()).add(e["id"])
    seen, todo = {start}, [start]
    while todo:
        for to in ways.get(todo.pop(), set()) - seen - without:
            seen.add(to)
            todo.append(to)
    return seen


def touches(entry: Dict[str, Any], whole: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What a mistake on `entry` can take down, by the map."""
    gone = _inside(whole, entry["id"])
    near = {k["to"] for e in whole if e["id"] in gone for k in e.get("links") or []}
    start = entry["console"].get("from") or ""
    behind = _reached(whole, start, set()) - _reached(whole, start, gone) if start else set()
    return [e for e in whole if e["id"] in (gone | near | behind) - {entry["id"]}]


def path_problem(entry: Dict[str, Any], whole: List[Dict[str, Any]]) -> Optional[str]:
    """Why the way back is not known to hold without `entry`, or None."""
    c, by_id = entry["console"], {e["id"]: e for e in whole}
    gone, start = _inside(whole, entry["id"]), by_id.get(c.get("from") or "")
    if start is None:
        return ("The map does not say which machine Pantheon runs on, so whether it can still get to this console with "
                f"“{entry['name']}” gone is not known. The person picks it in the console's settings on the Network page.")
    if start["id"] in gone:
        return f"Pantheon runs on “{start['name']}”, which is inside “{entry['name']}”. Changing that could stop Pantheon itself."
    if c["way"] == "serial":
        return None
    via = by_id.get(c.get("via") or "")
    if via is None:
        return "What the console goes through is not on the map any more."
    if via["id"] in gone:
        return f"The console goes through “{via['name']}”, which is part of “{entry['name']}”. The way back would go with it."
    if via["id"] not in _reached(whole, start["id"], set()):
        return (f"The map does not show how “{start['name']}”, which Pantheon runs on, gets to “{via['name']}”. The person draws "
                "those lines on the Network page, so it is known that they don't pass through what is changed.")
    if via["id"] not in _reached(whole, start["id"], gone):
        return (f"The only way the map shows from “{start['name']}” to “{via['name']}” passes through “{entry['name']}”. If the "
                "change goes wrong, the way back goes with it, so a person makes this one, beside the device.")
    return None


def base_problem(entry: Dict[str, Any], whole: List[Dict[str, Any]]) -> Optional[str]:
    """Why `entry` is part of what every way back stands on, or None."""
    gone = _inside(whole, entry["id"])
    on = sorted({e["name"] for e in whole if e.get("console") and e["id"] not in gone
                 and e["console"].get("via") in gone})
    if on:
        return (f"“{entry['name']}” is the way to the console of {', '.join(f'“{n}”' for n in on[:6])}. Only a person changes "
                "what the way back stands on.")
    return None


def judge(entry: Dict[str, Any], whole: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What a change on `entry` can take down, or `ConsoleRefused` with why
    nothing is changed there."""
    problem = base_problem(entry, whole) or path_problem(entry, whole)
    if problem:
        raise C.ConsoleRefused(problem)
    down = touches(entry, whole)
    if not down:
        raise C.ConsoleRefused(f"The map shows nothing inside or connected to “{entry['name']}”, so what depends on it is not "
                               "known. The person draws its lines on the Network page first.")
    return down


# ── the evidence ─────────────────────────────────────────────────────────────

def digest(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]], whole: List[Dict[str, Any]]) -> str:
    """What a rehearsal is of. Any difference is another one."""
    parts = [[s["entry"]["id"], {k: s["entry"]["console"]["facts"][k] for k in ("serial", "model", "version")},
              s["type"], s["undo"]["type"], sorted(e["id"] for e in touches(s["entry"], whole))] for s in steps]
    looks = [[c["entry"]["id"], c.get("say", ""), c.get("expect", "")] for c in checks]
    return hashlib.sha256(json.dumps([parts, looks], sort_keys=True).encode()).hexdigest()


def _keep(owner: str, key: str, title: str, passed: bool, said: List[str], did: List[Dict[str, List[str]]]) -> None:
    from core.database import InfraRehearsal
    with C._db() as db:
        db.add(InfraRehearsal(id=uuid.uuid4().hex, account=I.account(owner), digest=key, title=title[:160], passed=passed,
                              said=json.dumps({"said": said, "did": did})))
        db.commit()


def evidence(owner: Optional[str], key: str) -> Dict[str, Any]:
    """The newest rehearsal of exactly this, or `ConsoleRefused`. Blocking."""
    from core.database import InfraRehearsal
    from src.utc_clock import utcnow_naive
    with C._db() as db:
        row = (db.query(InfraRehearsal).filter(InfraRehearsal.account == I.account(owner), InfraRehearsal.digest == key)
               .order_by(InfraRehearsal.created_at.desc()).first())
        if row is None:
            raise C.ConsoleRefused("Exactly this was not rehearsed yet. Call `infra` with action “rehearse” and the same title, "
                                   "steps and check first; it runs on the spare and proves the undo.")
        kept = json.loads(row.said)
        said = kept["said"] if isinstance(kept, dict) else kept
        if not row.passed:
            raise C.ConsoleRefused(f"The last rehearsal of this did not go well: {said[-1] if said else ''} Change the plan and "
                                   "rehearse it again.")
        if row.created_at < utcnow_naive() - FRESH:
            raise C.ConsoleRefused(f"It was rehearsed more than {FRESH.days} days ago. Rehearse it again.")
        if not isinstance(kept, dict):
            raise C.ConsoleRefused("What it changed on the spare was not kept with that rehearsal. Rehearse it again.")
        return {"at": row.created_at.isoformat() + "Z", "said": said, "did": kept["did"]}


# ── typing it, and taking it back ────────────────────────────────────────────

def _of(state: List[str]) -> str:
    return hashlib.sha256("\n".join(state).encode()).hexdigest()


def _placed(state: List[str]) -> Dict[str, str]:
    """`{digest: line}` of a configuration, each line known with the ones it stands
    under: `shutdown` of one port is not that of another."""
    out: Dict[str, str] = {}
    above: List[Tuple[int, str]] = []
    for ln in state:
        depth, text = len(ln) - len(ln.lstrip()), " ".join(ln.split())
        while above and above[-1][0] >= depth:
            above.pop()
        above.append((depth, text))
        out[_of([t for _, t in above])[:24]] = text
    return out


def _did(before: List[str], after: List[str]) -> Dict[str, List[str]]:
    """What a step changed on the spare: the lines that came and the ones that went."""
    was, now = _placed(before), _placed(after)
    return {"new": sorted(now.keys() - was.keys()), "gone": sorted(was.keys() - now.keys())}


def _not_the_same_there(did: Dict[str, List[str]], there: Dict[str, str], name: str) -> Optional[str]:
    """Why the undo a rehearsal proved does not hold on another device: it takes
    away what came on the spare, and puts back what went, so the one must not be
    there yet and the other must."""
    have = next((there[d] for d in did["new"] if d in there), None)
    if have is not None:
        return (f"“{CW.hide_secrets(have)}” is on “{name}” already and was not on the spare, so the undo would take away what "
                "was there before. Plan it from what that device has.")
    if any(d not in there for d in did["gone"]):
        return (f"The change replaces lines the spare had and “{name}” does not have, so the undo that was rehearsed does not hold "
                "there: it would put back what never was. Plan it from what that device has, on a spare set the same there.")
    return None


def differs(before: List[str], after: List[str]) -> str:
    """Two states in words: a few of the lines, secrets taken out."""
    was, now = set(before), set(after)
    more = [f"+ {ln.strip()}" for ln in after if ln not in was] + [f"- {ln.strip()}" for ln in before if ln not in now]
    if not more:
        return "the same lines in another order"
    return CW.hide_secrets("; ".join(more[:6]))[:400] + (f"; and {len(more) - 6} more" if len(more) > 6 else "")


async def _in(c: C.Console, owner: str, who: str, agent: Optional[str], session_id: Optional[str], work: Any) -> Any:
    """`work(session)` on the device this console was set up with, with the
    right to change it."""
    async with C.session(c, owner, who=who, agent=agent, session_id=session_id) as s:
        found = await s.who_is_it()
        new = C.another(c.facts, found) or (f"its version is “{found.get('version')}”, and was “{c.facts.get('version')}”"
                                            if found.get("version") != c.facts.get("version") else None)
        if new:
            raise C.ConsoleRefused(f"What answers on the console of “{c.name}” is not what was there when it was set up: {new}. "
                                   "Nothing was typed. A person tries the console again.")
        await s.raise_rights()
        return await work(s)


async def _type(s: C.Session, lines: List[str], *, going_back: bool = False) -> None:
    """The lines, one by one, stopping at the first the device does not take.
    An undo goes on: half a change is taken back by what of it applies."""
    for line in lines:
        said = CW.complaint(await s.line(line))
        if said and not going_back:
            raise C.ConsoleRefused(f"“{s.c.name}” did not take “{line}”: {s.scrubbed(said)}", typed=True)
    if s.at.get("mode"):
        await s.line("end")


async def apply(c: C.Console, lines: List[str], *, owner: str, who: str, agent: Optional[str] = None,
                session_id: Optional[str] = None, first: Callable[[str], Awaitable[None]],
                did: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    """Type a step: `{ok, said, ran, did}`. Never raises for what a console does;
    `ran` is whether anything may have changed. `did` is what the step did on the
    spare, and nothing is typed where the undo of that would not hold; without it
    this is the spare, and the answer's `did` says. `first` is given a digest of how
    the device was, to keep, before anything is typed: whatever breaks off after
    that can still be held against it."""
    kept: Dict[str, Any] = {}

    async def work(s: C.Session) -> List[str]:
        before = await s.state()
        no = _not_the_same_there(did, _placed(before), c.name) if did else None
        if no:
            raise C.ConsoleRefused(f"{no} Nothing was typed.")
        await first(_of(before))
        kept["session"] = s
        s.typed = False
        await _type(s, lines)
        return [before, await s.state()]
    try:
        before, after = await _in(c, owner, who, agent, session_id, work)
    except C.ConsoleRefused as e:
        s = kept.get("session")
        return {"ok": False, "said": e.sentence, "ran": bool(s is not None and s.typed)}
    if before == after:
        return {"ok": False, "said": f"“{c.name}” was already so, so nothing changed there and there is nothing to take back.",
                "ran": False}
    return {"ok": True, "said": f"{len(lines)} line{'s' if len(lines) != 1 else ''} entered. Now different: {differs(before, after)}.",
            "ran": True, "did": _did(before, after)}


async def take_back(c: C.Console, lines: List[str], before: str, *, owner: str, who: str, agent: Optional[str] = None,
                    session_id: Optional[str] = None) -> Dict[str, Any]:
    """Type the undo, and see whether the device is as it was."""
    async def work(s: C.Session) -> List[str]:
        await _type(s, lines, going_back=True)
        return await s.state()
    try:
        now = await _in(c, owner, who, agent, session_id, work)
    except C.ConsoleRefused as e:
        return {"ok": False, "said": e.sentence}
    if _of(now) == before:
        return {"ok": True, "said": "It is as it was, line by line."}
    return {"ok": False, "said": f"The undo was entered, and the configuration of “{c.name}” is not what it was before. Look at it "
                                 "there. Its saved configuration was never touched, so a restart brings that back."}


async def saw(c: C.Console, line: str, expect: str, *, owner: str, who: str, agent: Optional[str] = None,
              session_id: Optional[str] = None) -> Dict[str, Any]:
    """A check on a console: a look that says what the plan expects."""
    try:
        async with C.session(c, owner, who=who, agent=agent, session_id=session_id) as s:
            said = await s.look(line)
    except C.ConsoleRefused as e:
        return {"ok": False, "said": e.sentence}
    if not holds(said, expect):
        return {"ok": False, "said": f"It does not say “{expect}”: {said[:600]}"}
    return {"ok": True, "said": said[:600]}


# ── a rehearsal ──────────────────────────────────────────────────────────────

async def rehearse(title: str, steps: List[Dict[str, Any]], checks: List[Dict[str, Any]], whole: List[Dict[str, Any]], *,
                   owner: str, agent: Optional[str], session_id: Optional[str]) -> Dict[str, Any]:
    """The plan's lines on the spares, the checks, the undo, and the comparison;
    kept, passed or not. `{ok, text}`."""
    import asyncio
    pairs = [(s, spare_for(s["entry"], whole)) for s in steps]
    loaded = {e["id"]: await asyncio.to_thread(C.load, owner, e["id"], agent=agent, for_agent=True)
              for e in [*(sp for _, sp in pairs), *(s["entry"] for s in steps)]}
    with C.kept_for(loaded.values(), "A rehearsal") as taken:
        if taken:
            raise C.ConsoleRefused(f"Nothing was typed. {taken}", 409)
        return await _rehearse(title, steps, checks, whole, pairs, loaded, owner=owner, agent=agent, session_id=session_id)


async def _rehearse(title: str, steps: List[Dict[str, Any]], checks: List[Dict[str, Any]], whole: List[Dict[str, Any]],
                    pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]], loaded: Dict[str, C.Console], *,
                    owner: str, agent: Optional[str], session_id: Optional[str]) -> Dict[str, Any]:
    import asyncio
    key = digest(steps, checks, whole)
    spares = {s["entry"]["id"]: spare for s, spare in pairs}
    who = {"owner": owner, "who": "A rehearsal", "agent": agent, "session_id": session_id}
    said: List[str] = []
    done: List[Tuple[Dict[str, Any], Dict[str, Any], str]] = []
    failed = ""
    apart = []
    did: List[Dict[str, List[str]]] = []
    there: Dict[str, Dict[str, str]] = {}       # each real one, as the steps so far would leave it
    for s, spare in pairs:
        # How far the spare is from the real one, before anything is typed.
        try:
            real, stand_in = [await _in(loaded[e["id"]], owner, "A rehearsal", agent, session_id, lambda x: x.state())
                              for e in (s["entry"], spare)]
        except C.ConsoleRefused as e:
            failed = e.sentence
            break
        there[s["entry"]["id"]] = _placed(real)
        n = len(set(real) ^ set(stand_in))
        apart.append(f"The configuration of “{spare['name']}” differs from “{s['entry']['name']}” in {n} line{'s' if n != 1 else ''}, "
                     "so what depends on those was not tested.")

    async def undo() -> str:
        wrong = ""
        for s, spare, before in reversed(done):
            got = await take_back(loaded[spare["id"]], s["undo"]["type"], before, **who)
            said.append(f"The undo on “{spare['name']}”: {got['said']}")
            if not got["ok"]:
                wrong += f" The undo did not put the spare back. {got['said']}"
        return wrong
    try:
        for s, spare in pairs if not failed else ():
            async def first(before: str, s=s, spare=spare) -> None:
                done.append((s, spare, before))
            got = await apply(loaded[spare["id"]], s["type"], first=first, **who)
            said.append(f"On “{spare['name']}”, for “{s['entry']['name']}”: {got['said']}")
            if not got["ran"] and done and done[-1][0] is s:
                done.pop()
            if not got["ok"]:
                failed = got["said"]
                break
            real, now = there[s["entry"]["id"]], got["did"]
            failed = _not_the_same_there(now, real, s["entry"]["name"]) or ""
            if failed:
                break
            did.append(now)
            there[s["entry"]["id"]] = {**{k: v for k, v in real.items() if k not in now["gone"]}, **dict.fromkeys(now["new"], "")}
        for c in checks if not failed else ():
            if c.get("say"):
                got = await saw(loaded[spares[c["entry"]["id"]]["id"]], c["say"], c["expect"], **who)
                said.append(f"Check “{c['say']}”: " + ("it says so." if got["ok"] else got["said"]))
                if not got["ok"]:
                    failed = f"The check “{c['say']}” failed. {got['said']}"
                    break
    except BaseException:       # a Stop, or a fault here: the spare is put back all the same
        await asyncio.shield(asyncio.create_task(undo()))
        raise
    failed = f"{failed}{await undo()}".strip()
    said += apart
    said.append(f"It did not pass: {failed}" if failed else "It passed: every line was taken, the checks said what the plan expects, "
                                                           "and the undo put the spare back line by line.")
    await asyncio.to_thread(_keep, owner, key, title, not failed, said, did)
    for s, spare in pairs:
        await asyncio.to_thread(C._audit, "console_rehearse", owner, spare, {"for": s["entry"]["name"], "lines": s["type"],
                                                                              "passed": not failed}, agent)
    return {"ok": not failed, "text": f"Rehearsal of {title}. " + "\n".join(said)}


__all__ = ["FRESH", "LINES_MAX", "apply", "base_problem", "clean_lines", "device", "differs", "digest", "evidence", "judge",
           "path_problem", "rehearse", "saw", "spare_for", "take_back", "touches"]
