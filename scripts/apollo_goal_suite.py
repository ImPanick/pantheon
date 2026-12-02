#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's goal suite on a real model: real goals, started the way *Start it*
starts them, on a running Pantheon, and what each one actually did.

The owner's brief (2026-11-25): "a goal suite of 3-5 real goals (start with:
update the workstation with apt and install Docker), run against a mocked
model in CI and runnable against LM Studio locally ... Apollo is done when the
suite passes, not when it looks finished." The mocked half is
`tests/test_apollos_goal_suite_*.py`. This is the other half: the same door
(`POST /api/apollo/tasks`), the model Apollo's chat is on, the person's own
workstation.

Run it where Pantheon runs. With Docker (PowerShell, bash or zsh alike):

    docker compose exec pantheon python scripts/apollo_goal_suite.py --user YourUserName

It asks for that account's password (never echoed, never kept), or reads its
first line from `--password-file`. `--list` names the goals; `--goal 1 --goal 3` runs
some of them; `--allow` answers each approval card with *Allow once* instead
of ending the goal there; `--out file.json` keeps the whole record. The two
goals that write files work in a folder of this run's own in your projects
folder (`apollo-suite-<month day>-<hour minute>`; `--folder` names another),
so a second run never has to write over what the first one made.

A goal passes when it reads Done and its checks hold. The checks read what the
scheduler recorded (the plan the lead wrote and ticked, the tokens counted,
each command and file write and its output, every line the run's log keeps of
them), never the lead's own report and never its plan: writing "run apt" in a
plan is not running apt. A goal that comes
back to you (a question, a card, a run that stopped) is reported with the
sentence it asked, and counts as not passed. The exit code is 0 only when
every goal run passed.

Nothing here is installed, sent or changed outside the workstation the goals
themselves work in. The first goal installs Docker's packages there with apt.
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from typing import Any, Callable, Dict, List, Optional, Tuple


#: The tools that act in the workstation. A check counts only their steps. A
#: lead's plan is a step too (`update_plan`, whose arguments hold every word of
#: "Update the workstation with apt"), and so is a hand-off; neither ran anything.
SHELLS = ("bash", "python")
ACTS = SHELLS + ("write_file", "edit_file", "apply_patch")


def _acted(step: Dict[str, Any], tools: Tuple[str, ...]) -> bool:
    return step["tool"] in tools and step["status"] not in ("error", "blocked")


def _ran(*words: str, tools: Tuple[str, ...] = ACTS) -> Callable[[Dict[str, Any]], bool]:
    """A step of one of `tools` whose arguments hold every word ran and did not fail."""
    def check(rec):
        return any(_acted(s, tools) and all(w in s["detail"] for w in words) for s in rec["steps"])
    return check


def _said(word: str, out: str) -> Callable[[Dict[str, Any]], bool]:
    """A command whose arguments hold `word` answered with `out` in its output."""
    def check(rec):
        return any(_acted(s, SHELLS) and word in s["detail"] and out.lower() in s["output"].lower()
                   for s in rec["steps"])
    return check


def _used(*tools: str) -> Callable[[Dict[str, Any]], bool]:
    def check(rec):
        return any(_acted(s, tools) for s in rec["steps"])
    return check


#: The goals, in order. `checks` are (words, test) pairs read from the record.
#: A title is 120 characters at most (`apollo.tasks.TITLE_MAX`: the route
#: refuses a longer one); a goal that takes more words says them in `brief`.
#: `{folder}` is this run's own folder (`folder_for`).
GOALS: List[Dict[str, Any]] = [
    {"title": "Update the workstation with apt and install Docker",
     "checks": [("apt ran in the workstation", _ran("apt", tools=SHELLS)),
                ("docker --version answered", _said("docker", "Docker version"))]},
    {"title": "Check how much disk space is free on the workstation and name the three largest "
              "folders in my projects folder",
     "checks": [("the disk was read with a command", _used(*SHELLS))]},
    {"title": "Make a folder in my projects folder with a README.md that says what it is for",
     "brief": "Name the folder {folder}. Its README.md says in two lines what the folder is for.",
     "checks": [("README.md was written", _ran("README.md"))]},
    {"title": "Write hello.py that prints the workstation's Python version, and run it",
     "brief": "Find which Python version the workstation has, write hello.py in the {folder} "
              "folder of my projects that prints it, and run it.",
     "checks": [("hello.py was written", _ran("hello.py")),
                ("hello.py was run with a command", _ran("hello.py", tools=SHELLS))]},
    {"title": "Find three ways to rotate log files on Ubuntu, pick one for this workstation and "
              "tell me why",
     "checks": []},
]


def folder_for(now: Optional[float] = None) -> str:
    """The folder this run's file goals work in: one of its own, named for the
    minute it began. Writing over a file always asks first, so a second run
    told to write the first run's README.md again stopped on a card and read
    NOT PASSED for a reason that was not the model's."""
    return time.strftime("apollo-suite-%m%d-%H%M", time.localtime(now))


def goals_for(folder: str) -> List[Dict[str, Any]]:
    """`GOALS` with this run's folder written into each brief."""
    return [{**g, **({"brief": g["brief"].format(folder=folder)} if g.get("brief") else {})}
            for g in GOALS]


class Pantheon:
    """A signed-in session against a running Pantheon, standard library only."""

    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self._open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def call(self, method: str, path: str, body: Any = None, *, timeout: float = 60) -> Tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with self._open.open(req, timeout=timeout) as res:
                raw, status = res.read(), res.status
        except urllib.error.HTTPError as err:
            raw, status = err.read(), err.code
        try:
            return status, json.loads(raw or b"null")
        except ValueError:
            return status, raw.decode("utf-8", "replace")[:300]

    def get(self, path: str) -> Any:
        status, out = self.call("GET", path)
        return out if status == 200 and isinstance(out, (dict, list)) else {}

    def login(self, user: str, password: str, totp: Optional[str]) -> Optional[str]:
        body = {"username": user, "password": password, "remember": False}
        if totp:
            body["totp_code"] = totp
        status, out = self.call("POST", "/api/auth/login", body)
        if status == 200:
            return None
        why = out.get("detail") if isinstance(out, dict) else out
        return f"Sign-in was refused ({status}): {why}"


def _steps_of(run: Dict[str, Any]) -> List[Dict[str, str]]:
    return [{"tool": str(s.get("tool") or ""), "detail": str(s.get("detail") or ""),
             "status": str(s.get("status") or ""), "output": str(s.get("output") or "")}
            for s in (run.get("steps") or []) if isinstance(s, dict)]


def run_goal(p: Pantheon, goal: Dict[str, Any], *, minutes: float, allow: bool,
             say: Callable[[str], None]) -> Dict[str, Any]:
    """Start one goal and follow it until it is Done, comes back, or runs out
    of time (then it is stopped). Answers the record the checks read."""
    started = time.time()
    asked = {"title": goal["title"], "start": True}
    if goal.get("brief"):
        asked["brief"] = goal["brief"]
    status, made = p.call("POST", "/api/apollo/tasks", asked)
    rec: Dict[str, Any] = {"title": goal["title"], "state": "not started", "seconds": 0.0,
                           "first_token_s": None, "plan": [], "plan_done": 0, "tokens": 0,
                           "team": [], "handoffs": [], "cards": [], "steps": [], "model": None,
                           "outcome": "", "question": "", "lead": "", "checks": []}
    if status != 200 or not isinstance(made, dict) or not made.get("id"):
        rec["question"] = f"The goal could not be made ({status}): {made}"
        return rec
    tid, rec["lead"] = made["id"], made.get("lead_name") or ""
    say(f"  started; {rec['lead'] or 'a lead'} is leading")
    seen: set = set()
    last = ""
    while True:
        time.sleep(2.0)
        task = p.get(f"/api/apollo/tasks/{tid}")
        team = p.get(f"/api/apollo/tasks/{tid}/team")
        members = team.get("members") or [{"id": tid}]
        ids = {m.get("id") for m in members}
        for m in members:
            run = p.get(f"/api/apollo/tasks/{m.get('id')}/run?whole=1")
            rec["model"] = rec["model"] or run.get("model")
            if rec["first_token_s"] is None and (run.get("streamed_tokens") or run.get("saying")
                                                 or run.get("steps")
                                                 or (run.get("progress") or {}).get("tokens")):
                rec["first_token_s"] = round(time.time() - started, 1)
                say(f"  first tokens after {rec['first_token_s']}s")
            for n, s in enumerate(_steps_of(run)):
                key = (m.get("id"), run.get("run_id"), n, s["tool"], s["detail"])
                if s["status"] in ("", "running") or key in seen:
                    continue
                seen.add(key)
                rec["steps"].append(s)
                say(f"    {s['tool']}: {' '.join(s['detail'].split())[:90]}"
                    + (f"  [{s['status']}]" if s["status"] != "ok" else ""))
        for card in (p.get("/api/apollo/approvals").get("approvals") or []):
            if card.get("task_id") not in ids or card.get("approval_id") in {c["id"] for c in rec["cards"]}:
                continue
            rec["cards"].append({"id": card.get("approval_id"), "tool": card.get("tool"),
                                 "why": card.get("why") or card.get("question") or "", "allowed": allow})
            say(f"  approval card: {card.get('tool')}: {(card.get('why') or '')[:100]}")
            if allow:
                p.call("POST", f"/api/tasks/{card['run_task_id']}/runs/{card['run_id']}/answer",
                       {"approval_id": card["approval_id"], "decision": "approve_task"})
        prog = task.get("progress") or {}
        rec.update(state=task.get("state") or rec["state"], plan=prog.get("plan") or [],
                   plan_done=int(prog.get("plan_done") or 0), tokens=int(team.get("tokens") or prog.get("tokens") or 0),
                   outcome=task.get("outcome") or "", question=task.get("question") or "",
                   team=[{"lead": m.get("lead_name"), "via": m.get("via"), "state": m.get("state")}
                         for m in members[1:]],
                   handoffs=[m.get("kind") for m in (team.get("messages") or [])])
        now = f"{rec['state']} plan {rec['plan_done']}/{len(rec['plan'])} tokens {rec['tokens']}"
        if now != last:
            last = now
            say(f"  {round(time.time() - started):>4}s  {now}")
        waiting = (task.get("run") or {}).get("status") == "asking"
        if rec["state"] in ("done", "needs_you") or (waiting and not allow):
            if waiting and not allow:
                rec["state"] = "waiting for your OK"
                rec["question"] = "An approval card is waiting. Answer it in Pantheon, or run with --allow."
            break
        if time.time() - started > minutes * 60:
            p.call("POST", f"/api/apollo/tasks/{tid}/stop")
            rec["state"], rec["question"] = "timed out", f"Not finished after {minutes:g} minutes; stopped."
            break
    rec["seconds"] = round(time.time() - started, 1)
    rec["checks"] = _judge(goal, rec)
    return rec


def _judge(goal: Dict[str, Any], rec: Dict[str, Any]) -> List[Dict[str, Any]]:
    plan = rec["plan"]
    checks = [("it reads Done", rec["state"] == "done"),
              ("tokens went through the model", rec["tokens"] > 0),
              ("the lead wrote a plan", len(plan) > 0),
              ("every plan step is ticked", bool(plan) and rec["plan_done"] == len(plan))]
    checks += [(words, bool(test(rec))) for words, test in goal["checks"]]
    return [{"check": words, "ok": ok} for words, ok in checks]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Run Apollo's goal suite on a running Pantheon.")
    ap.add_argument("--url", default="http://127.0.0.1:7000", help="where Pantheon answers")
    ap.add_argument("--user", default=None, help="the Pantheon account whose goals these are")
    ap.add_argument("--password-file", default=None, help="read the password from this file's first line")
    ap.add_argument("--totp", default=None, help="a one-time code, for an account that asks for one")
    ap.add_argument("--goal", type=int, action="append", help="run only this goal (repeatable)")
    ap.add_argument("--minutes", type=float, default=15.0, help="how long one goal may take")
    ap.add_argument("--allow", action="store_true", help="answer approval cards with Allow once")
    ap.add_argument("--out", default=None, help="write the whole record here as JSON")
    ap.add_argument("--folder", default=None,
                    help="the folder in your projects the file goals work in (default: a new one per run)")
    ap.add_argument("--list", action="store_true", help="name the goals and stop")
    args = ap.parse_args(argv)

    folder = args.folder or folder_for()
    goals = goals_for(folder)
    if args.list:
        for n, g in enumerate(goals, 1):
            print(f"{n}. {g['title']}" + (f"\n   {g['brief']}" if g.get("brief") else ""))
        return 0
    wanted = [n for n in (args.goal or range(1, len(GOALS) + 1)) if 1 <= n <= len(GOALS)]
    if not args.user:
        print("Say whose goals these are: --user YourUserName, with your Pantheon user name.")
        return 2
    if args.password_file:
        try:
            with open(args.password_file, encoding="utf-8") as fh:
                password = fh.readline().rstrip("\r\n")
        except OSError as err:
            print(f"The password file could not be read: {err}")
            return 2
    else:
        password = getpass.getpass(f"Password for {args.user}: ")
    p = Pantheon(args.url)
    try:
        refused = p.login(args.user, password, args.totp)
    except OSError as err:
        print(f"Pantheon did not answer at {args.url}: {err}")
        return 2
    if refused:
        print(refused)
        return 2

    ws = p.get("/api/workstation/status")
    cu = p.get("/api/workstation/computer-use")
    print(f"Pantheon at {args.url}, as {args.user}.")
    print(f"Workstation: {ws.get('state') or 'unknown'}. {ws.get('sentence') or ''}".rstrip())
    on = cu.get("on") if "on" in cu else cu.get("enabled")
    print("Computer Use: " + ("on, so work inside the workstation runs without asking." if on else
                               "off, so commands ask once anything from outside has been read"
                               + (" (--allow answers each card)." if args.allow else
                                  "; a card ends that goal here unless you pass --allow.")))
    if any(goals[n - 1].get("brief") for n in wanted):
        print(f"The goals that write files work in {folder}, in your projects folder.")
    print()

    records = []
    for n in wanted:
        goal = goals[n - 1]
        print(f"Goal {n}: {goal['title']}")
        rec = run_goal(p, goal, minutes=args.minutes, allow=args.allow, say=print)
        records.append(rec)
        ok = all(c["ok"] for c in rec["checks"]) and bool(rec["checks"])
        rec["passed"] = ok
        print(f"  {'PASSED' if ok else 'NOT PASSED'} in {rec['seconds']}s on {rec['model'] or 'an unnamed model'}: "
              f"{rec['state']}; plan {rec['plan_done']}/{len(rec['plan'])}; {rec['tokens']} tokens; "
              f"{len(rec['team'])} teammate(s); {len(rec['cards'])} card(s); {len(rec['steps'])} tool step(s)")
        for c in rec["checks"]:
            print(f"    [{'x' if c['ok'] else ' '}] {c['check']}")
        if rec["outcome"]:
            print(f"    outcome: {rec['outcome'][:300]}")
        if rec["question"]:
            print(f"    it asked: {rec['question'][:300]}")
        print()

    passed = sum(1 for r in records if r.get("passed"))
    print(f"{passed} of {len(records)} goals passed.")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump({"url": args.url, "user": args.user, "goals": records}, fh, indent=2)
        print(f"The whole record is in {args.out}.")
    return 0 if records and passed == len(records) else 1


if __name__ == "__main__":
    sys.exit(main())
