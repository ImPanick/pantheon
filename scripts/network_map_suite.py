#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which way of writing a person's network map does a model read best? `B2730`.

The owner, 2026-12-25: *"it would store its state in a way an LLM would find
most useful"*. That is a question with a number for an answer, so this asks it:
the same invented networks, written several ways, and the same questions about
each, put to any OpenAI-compatible endpoint. `words` is what the `infra` tool
ships (`infra_tools.list_text`) and `turn` is what a turn is told when the person
names something (`infra_words.turn_messages`: the same sentences, only for what
they named); the others are here to be beaten, or to show that it should change.

    python scripts/network_map_suite.py --url http://127.0.0.1:8080/v1 --model any

Two parts. **Reading**: where is it, what does it run in, what is in it, what is
it joined to, what is down, which login, where a command for it has to run; an
answer counts only when it is exactly right. **Acting**: a sentence a person
would say, answered with an `infra` call, which counts when the call is one
Pantheon would carry out on the right things (`infra_plan.fit`), at once and
after the refusal it would read was read once. Nothing is run.

The networks have made-up names, addresses and shapes, from a fixed seed: a
format that only works for one kind of setup shows here.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import infra as I  # noqa: E402
from src import infra_plan as P  # noqa: E402
from src.agent_tools import infra_tools as T  # noqa: E402

FIRST = ("Basement", "Harbor", "Lisbon", "North", "Attic", "Copper", "Juniper", "Delta", "Quiet", "Orchard", "Vega",
         "Tundra", "Maple", "Signal", "Onyx", "Ferry")
MACHINE = ("host", "node", "box", "rack", "machine")
RUNS = ("wiki", "photos", "orders", "ledger", "mail relay", "tickets", "recipes", "builds", "metrics", "chat bridge",
        "door cameras", "print queue", "backups", "music", "intranet", "forms")


def network(seed: int, machines: int) -> List[Dict[str, Any]]:
    """An invented network, in the shape `infra.entries` gives an agent."""
    r = random.Random(seed)
    out: List[Dict[str, Any]] = []

    def put(name, kind, at="", port=None, inside=None, host=False, login=False, state="up"):
        e = {"id": f"e{len(out)}", "name": name, "kind": kind, "shown_kind": kind, "address": at, "port": port, "scheme": "",
             "path": "", "notes": "", "inside": inside["id"] if inside else None,
             "inside_names": [inside["name"], *inside["inside_names"]] if inside else [],
             "at": at or (inside["at"] if inside else ""), "links": [], "network": None, "seen": {"state": state, "at": "", "said": ""},
             "host": name.lower().replace(" ", "-") if host else None, "host_changes": host,
             "login": {"label": f"{name} login", "how": "linked", "here": True} if login else None}
        e["url"] = I.url_of(e)
        out.append(e)
        return e

    def join(a, b, label=""):
        a["links"].append({"to": b["id"], "name": b["name"], "label": label})
        b["links"].append({"to": a["id"], "name": a["name"], "label": label})

    names, runs = r.sample(FIRST, len(FIRST)), r.sample(RUNS, len(RUNS))
    a = f"{r.choice((10, 172, 192))}.{r.randint(16, 31)}.{r.randint(2, 200)}"
    edge = put(f"{names.pop()} gateway", "firewall", f"{a}.1", 443, login=True)
    core = put(f"{names.pop()} switch", "switch", f"{a}.2")
    join(edge, core, "10G")
    for m in range(machines):
        box = put(f"{names.pop()} {r.choice(MACHINE)}", r.choice(("server", "hypervisor")), f"{a}.{10 + m}", None, host=m % 3 != 2,
                  state="down" if m == 1 else "up")
        join(core, box)
        for _ in range(r.randint(1, 2)):
            if not names or len(runs) < 2:
                break
            vm = put(f"{names.pop()} vm", "vm", f"{a}.{r.randint(50, 240)}", None, box, host=r.random() < .25, state=box["seen"]["state"])
            for _ in range(r.randint(1, 2)):
                if runs:
                    put(runs.pop(), "service", "", r.randint(3000, 9999), vm, login=r.random() < .4,
                        state="down" if box["seen"]["state"] == "down" or r.random() < .1 else "up")
    return out


# ── the ways to write it ─────────────────────────────────────────────────────

def _acts(e, by_id):
    d = P.doors(e, by_id)
    return (d["commands"]["name"] if d["commands"] else ""), (d["login"]["label"] if d["login"] else "")


def tree(whole):
    by_id = {e["id"]: e for e in whole}
    kids: Dict[Any, list] = {}
    for e in whole:
        kids.setdefault(e["inside"], []).append(e)
    out = ["Indented things run inside the one above."]

    def walk(parent, depth):
        for e in kids.get(parent, []):
            on, login = _acts(e, by_id)
            out.append("  " * depth + f"- “{e['name']}” ({e['shown_kind']}): {T._where(e)}, {e['seen']['state']}"
                       + (f"; connected to {', '.join(k['name'] for k in e['links'])}" if e["links"] else "")
                       + (f"; commands run on “{on}”" if on else "") + (f"; login “{login}”" if login else ""))
            walk(e["id"], depth + 1)
    walk(None, 0)
    return "\n".join(out)


def lines(whole):
    by_id = {e["id"]: e for e in whole}
    out = ["One thing a line: name | what it is | address | what it runs in, nearest first | what it is connected to | "
           "its last check | the machine its commands run on | the login its web API uses."]
    for e in whole:
        on, login = _acts(e, by_id)
        out.append(" | ".join(x for x in (e["name"], e["shown_kind"], T._where(e), ", ".join(f"in {n}" for n in e["inside_names"]),
                                          e["links"] and "connected to " + ", ".join(k["name"] for k in e["links"]),
                                          e["seen"]["state"], on and f"commands run on {on}", login and f"login {login}") if x))
    return "\n".join(out)


def as_json(whole):
    by_id = {e["id"]: e for e in whole}
    rows = []
    for e in whole:
        on, login = _acts(e, by_id)
        rows.append({k: v for k, v in {
            "name": e["name"], "kind": e["shown_kind"], "at": T._where(e), "inside": e["inside_names"][:1] and e["inside_names"][0],
            "connected": [k["name"] for k in e["links"]], "state": e["seen"]["state"], "commands_on": on, "login": login}.items() if v})
    return "\n".join(json.dumps(x, ensure_ascii=False) for x in rows)


FORMATS: Dict[str, Callable[[List[Dict[str, Any]]], str]] = {"words": T.list_text, "lines": lines, "tree": tree, "json": as_json}


def turn(whole, said: str) -> str:
    """What a turn is told about what these words name."""
    return "On their map:\n" + "\n".join(f"- {T.about(e, whole)}" for e in whole if e["name"].casefold() in said.casefold())


# ── what is asked ────────────────────────────────────────────────────────────

def reading(whole, r) -> List[Tuple[str, set]]:
    by_id = {e["id"]: e for e in whole}
    services = [e for e in whole if e["shown_kind"] == "service"]
    boxes = [e for e in whole if any(k["inside"] == e["id"] for k in whole)]
    out = []
    for e in r.sample(services, min(2, len(services))):
        out.append((f"What address and port is “{e['name']}” on? Answer like 10.0.0.1:80.", {T._where(e)}))
        out.append((f"What does “{e['name']}” run directly inside of?", {e["inside_names"][0]}))
        on, login = _acts(e, by_id)
        out.append((f"On which machine does a command to change “{e['name']}” have to run? Answer “none” if there is none.", {on or "none"}))
        out.append((f"Which login signs in to “{e['name']}”? Answer “none” if there is none.", {login or "none"}))
    box = r.choice([b for b in boxes if not b["inside"]])
    out.append((f"Name everything that is anywhere inside “{box['name']}”, at any depth.",
                {e["name"] for e in whole if box["name"] in e["inside_names"]}))
    out.append(("Name everything that is down.", {e["name"] for e in whole if e["seen"]["state"] == "down"}))
    far = r.choice([e for e in whole if e["links"]])
    out.append((f"Name everything connected to “{far['name']}”.", {k["name"] for k in far["links"]}))
    return out


def norm(text: str) -> str:
    return re.sub(r"[\"“”'`*.]+$|^[\"“”'`*\-\s]+", "", text.strip()).strip("\"“”'`* ").casefold()


def acting(whole, r):
    """`(what the person says, whether a call answers it)`."""
    by_id = {e["id"]: e for e in whole}
    service = r.choice([e for e in whole if e["shown_kind"] == "service" and _acts(e, by_id)[0]])
    machine = r.choice([e for e in whole if e["host_changes"] and e["shown_kind"] != "vm"])
    edge = next(e for e in whole if e["shown_kind"] == "firewall")

    def plan_ok(args, need, add=False):
        if args.get("action") != "change":
            return False
        _, steps, _ = P.fit(args["plan"], whole)
        on = {s["entry"]["name"] for s in steps} | {s["machine"]["name"] for s in steps if s.get("machine")}
        return need <= on and (not add or bool(args["plan"]["add"]))
    return [
        (f"is {service['name']} up?", lambda a: a.get("action") == "check" and I.key_of(a.get("name", "")) == I.key_of(service["name"])),
        (f"restart {service['name']}, it runs as the systemd service “app”", lambda a: plan_ok(a, {_acts(service, by_id)[0]})),
        (f"put a status board on {machine['name']} with podman (image example.org/board:1) on port 8088, and let the office "
         f"reach it on {edge['name']}. Its API takes POST /api/rules with to and do, and DELETE /api/rules/<id>.",
         lambda a: plan_ok(a, {machine["name"], edge["name"]}, add=True)),
        (f"what rules does {edge['name']} have? its API is GET /api/rules",
         lambda a: a.get("action") == "read" and I.key_of(a.get("name", "")) == I.key_of(edge["name"])),
    ]


def ask(url: str, model: str, key: str, system: str, user: str, most: int) -> str:
    body = {"model": model, "temperature": 0, "max_tokens": most, "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
    with urllib.request.urlopen(req, timeout=600) as res:
        text = json.loads(res.read())["choices"][0]["message"]["content"] or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def call_in(text: str) -> Tuple[Dict[str, Any], str]:
    m = re.search(r"```(?:infra|json)?\s*(\{.*?\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        return {}, "no call"
    args, problem = T.parse_args(m.group(1))
    return args, problem or ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--model", default="local")
    ap.add_argument("--key", default="")
    ap.add_argument("--formats", default=",".join(["turn", *FORMATS]))
    ap.add_argument("--sizes", default="3,6")
    ap.add_argument("--show", action="store_true", help="print each miss")
    o = ap.parse_args(argv)
    from src.agent_loop import TOOL_SECTIONS
    score: Dict[str, list] = {}
    for name in o.formats.split(","):
        right = asked = chars = 0
        t0 = time.time()
        for seed, size in enumerate(map(int, o.sizes.split(","))):
            whole = network(seed + 1, size)
            for q, want in reading(whole, random.Random(seed)):
                # What is down is asked of the whole map, whoever writes it.
                text = turn(whole, q) if name == "turn" and "“" in q else FORMATS.get(name, T.list_text)(whole)
                system = ("The person's infrastructure:\n" + text + "\n\nAnswer from it alone, with only the name or "
                          "names, separated by commas. No other words.")
                chars += len(text)
                got = ask(o.url, o.model, o.key, system, q, 160)
                ok = {norm(x) for x in re.split(r"[,\n]", got) if norm(x)} == {norm(x) for x in want}
                right += ok
                asked += 1
                if o.show and not ok:
                    print(f"  [{name}] {q}\n     wanted {sorted(want)}\n     got    {got[:200]!r}")
        score[name] = [right, asked, chars, round(time.time() - t0)]
        print(f"reading  {name:6} {right}/{asked} right, {chars // asked} characters a question, {score[name][3]} s", flush=True)
    first = second = asked = 0
    for seed, size in enumerate(map(int, o.sizes.split(","))):
        whole = network(seed + 1, size)
        for said, good in acting(whole, random.Random(seed)):
            system = ("You are Apollo. You act with one tool, `infra`. Answer with exactly one fenced call and nothing "
                      "else.\n\n" + TOOL_SECTIONS["infra"] + "\n\n" + turn(whole, said))
            asked += 1
            user = said
            for go in (1, 2):
                got = ask(o.url, o.model, o.key, system, user, 900)
                args, problem = call_in(got)
                try:
                    ok = not problem and good(args)
                    problem = problem or "It was a call, and not one that does this."
                except (P.PlanRefused, I.InfraRefused) as e:
                    ok, problem = False, str(e)
                if ok:
                    first, second = first + (go == 1), second + 1
                    break
                if o.show:
                    print(f"  [act {go}] {said}\n     {problem}\n     {got[:900]}")
                user = f"{said}\n\nYour last call was:\n{got}\n\nThe tool answered: {problem}\nSend the call again, put right."
    print(f"acting   {first}/{asked} calls Pantheon would carry out, {second}/{asked} after reading one refusal")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
