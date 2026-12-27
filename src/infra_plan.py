# SPDX-License-Identifier: AGPL-3.0-or-later
"""A change to a person's infrastructure, whole: what for, what will be new, the
steps, the way back, and what proves it worked. `B2727`, `B2728`.

The owner, 2026-12-25: *"Then tell Apollo "Hey, check on this server.. I need
{some kind of LXC service build, and deployed} and then the firewall rule set on
proxmox." -- then apollo can access everything it needs because that would store
its state in a way an LLM would find most useful.. and the vault is where the
credentials get injected in for Apollo to fully (and I mean fully) automate
NetOps."* His products are examples; nothing here knows one.

ONE PLAN, ONE CARD. A `host` fix is commands on one machine. Setting something up
crosses several: made on one, reached through another, seen from a third. So a
plan names things on the map, in order, and each step is either

  * a **command**, on the machine the thing is or runs in, through that host's
    own change gate (`src/hosts.py:change`): its hold file, its guard, its
    change account, who may fix it; or
  * a **web request** to the thing's own address, signed in with the login the
    person linked to it (`src/infra_request.py`).

The card shows all of it with the way back beside each step, and the yes is for
exactly that: the call is sealed, and an edited step is a new card. So is what
its names stood for: the thing, its address, the machine a command runs on and
the login are kept with the card (`targets`), and when one of them is another by
the time the plan runs, or is put back, nothing runs. It asks in every mode, Auto
included (`tool_capabilities.asks_every_time`), and without a card it is refused.

THE WAY BACK. Each step may say how to undo it. When a step or a check fails, what
was done is undone, last first; the step that failed is not, because its undo
could take away what was there before. A step that touches a firewall, a route,
an interface or SSH must say how (`touches_network`), and as a command it runs
with a timer on the host (`hosts.change_guarded`): if Pantheon can't get back in,
the host undoes it alone. A web API has no such timer, and the card says so.

WHAT IS KEPT (`infra_plans`): the plan as approved and what each step answered,
scrubbed. Never a login's value: a plan holds `{secret}`, not the secret. What
the plan made goes on the map when it worked, and *Put it back* is one press.

NOTHING IS WIDENED. An untrusted network is never connected to, a run's network
scope holds, a host is changed only by whom its owner lets, a login is used only
by the agents it is granted to and only at an address it names, and a locked
vault is locked. Everything is asked for before the first step runs, so a plan
that can't finish for one of those reasons changes nothing.

ON A CONSOLE (`B2796`) a step holds `type`, lines for a device's own command line.
Such a plan holds nothing else, always says how to undo it and what must be seen
after, and runs only once Pantheon rehearsed exactly it on a spare
(`src/console_trials.py`). What was typed is taken back when anything fails, the
step that failed included, and also after Pantheon itself stopped partway
(`recover`).

ON A COMMAND LINE (`B2911`), the SSH of a switch or router on an ordinary network,
`type` holds only the lines of the change: going in, the device's own timer,
signing in again as proof, and saving at the very end are `src/command_lines.py`'s.
Such a step stands beside any other in a plan, so one plan can cross a switch, a
hypervisor and a firewall.

ONE THING A PERSON CAN WIDEN (`B2731`): on a machine they pick, a plan they
approve may run any command as root, not only the lines listed for it. The step
says so on the card, runs from an account only such a step signs in to, and a
card from before they turned that on does not count for it. A fix, a playbook
and Autopilot keep the list everywhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta
from typing import Any, AsyncIterator, Callable, Dict, Iterator, List, Optional, Tuple

from netagent import guard
from src import device_secrets as D
from src import infra as I
from src import infra_request as R
from src.background_tasks import spawn_tracked
from src.jitter import sleep_jittered

logger = logging.getLogger(__name__)

STEPS_MAX = 12
#: `B2921`. How many machines one plan may go through, one after the other.
EACH_MAX = 40
ADDS_MAX = 12
CHECKS_MAX = 8
LINES_MAX = 60
TOUCHES_MAX = 40
COMMAND_MAX = 2000
TITLE_MAX = 160
SAID_MAX = 1500
PLANS_KEPT = 50
STATES = ("running", "done", "put_back", "failed", "stopped")
_ADD = ("name", "inside", "address", "port", "kind", "scheme", "path", "notes", "connects")

#: What says a change can cut the way in. Roles and the names every system has
#: for them, never one product's.
NETWORK_WORDS = re.compile(
    r"firewall|\b(ip6?tables|nft(ables)?|ufw|ipset|ebtables|netplan|nmcli|nmstatectl|ifup|ifdown|ifconfig|ifreload|"
    r"brctl|ovs-vsctl|wg(-quick)?|wireguard|tailscale|zerotier-cli|networkmanager|networkd|networking|routes?|routing|"
    r"interfaces?|vlans?|acls?|nat|gateway|bridge|dhcp|sshd?(\.service|\.socket|_config)?)\b"
    r"|\bip\s+(-[\w:/.]+\s+){0,6}(a|addr|address|l|link|r|ro|route|rule|netns|tunnel)\s+(a|add|d|del|delete|change|replace|flush|set)\b"
    r"|/etc/(network|netplan|ssh|sysconfig/network|wireguard|systemd/network|iproute2|resolv\.conf)", re.I)
#: The same words in a command that only looks.
_ONLY_LOOKS = re.compile(r"^\s*(sudo\s+(-n\s+)?)?(cat|ls|grep|head|tail|ss|ping|stat|test|dig|host|"
                         r"systemctl\s+(status|is-active|is-enabled|show|cat))\b[^;&|`$<>]*$", re.I)


#: What else a command does that to, by its program or by what it writes. Only for a
#: command: in what a web request sends, such a word says less.
_COMMAND_WORDS = re.compile(
    r"\b(networkctl|tailscaled|zerotier-one|pfctl|ipfw|ethtool|dhclient|dhcpcd|wpa_(supplicant|cli)|iwctl|hostapd|openvpn|ipsec|swanctl|"
    r"strongswan|cloudflared|vtysh|conntrack|shorewall|resolvectl|systemd-resolved|rmmod|modprobe\s+-r|isolate\s|"
    r"pantheon-(change|root|diag|runner|krl)|authorized_keys)(\b|(?<=\s))"
    r"|(^|[;&|]\s*|\bsudo\s+(-n\s+)?|/s?bin/)(tc|csf|birdc)\s|\bservice\s+network\b|\brestart\s+(network|frr|bird)\b"
    r"|\bnet\.(ipv[46]|core|bridge|netfilter)\b|\snet\.\w+\s|\s--?net\d*\s|/\.ssh/"
    r"|/etc/(hosts\.(allow|deny)|pf\.conf|sudoers|pantheon|default/ufw|init\.d/net)", re.I)


#: Those of them that only ask, as a check after such a step does.
_ASKS = re.compile(
    r"^(sudo\s+(-n\s+)?)?(/(usr/)?s?bin/)?("
    r"resolvectl(\s+(query|status|statistics)\b.*)?|networkctl(\s+(status|list|lldp)\b.*)?"
    r"|ethtool(\s+(-[aceghiklmnSux]|--show-[\w-]+|--driver|--statistics))?\s+[\w.@:-]+"
    r"|tc(\s+-\w+)*\s+(qdisc|class|filter|action)(\s+(show|list|ls)\b.*)?|conntrack\s+-[LSCG]\b.*|pfctl(\s+-v+)*\s+-s\s*\w+|ipfw\s+(list|show)\b.*"
    r"|sysctl(\s+-[Nabenq]+)*(\s+[\w*][\w.*/-]*)+|vtysh(\s+-c\s+show\b(?:(?!\s-c\s).)*)+|birdc\s+show\b.*"
    r"|swanctl\s+(-[lLS]|--list-[\w-]+|--stats)|ipsec\s+(status|statusall|version)|wpa_cli(\s+-i\s*\S+)?\s+status"
    r"|service\s+\S+\s+status|journalctl\b(?!.*--(vacuum|rotate|flush|sync|relinquish)).*"
    r"|(pgrep|pidof|which|wc|lsmod|ps|command\s+-v)\b.*)$", re.I | re.S)
#: A request that isn't a DELETE and removes all the same (`POST …/destroy`).
_REMOVES = re.compile(r"(?:^|[/_.-])(?:delete|del|destroy|remove|purge|wipe|erase|truncate|rollback|format|factory-?reset)(?=$|[/_.-])", re.I)


class PlanRefused(ValueError):
    """A sentence: what is wrong with the plan, for the model or the person."""
    who_can = False     # `B3045`: whether it says who can lift it, and is for the person as it stands


def touches_network(command: str) -> bool:
    if _ONLY_LOOKS.match(command):
        return False
    return bool(NETWORK_WORDS.search(command) or _COMMAND_WORDS.search(command) and not _only_asks(command))


def _only_asks(command: str) -> bool:
    """Whether every part of a command that names such a program only asks it something."""
    parts = _parts(command)
    lines = [" ".join(said) for _, said in parts or ()]
    return parts is not None and all(_ASKS.match(line) or _ONLY_LOOKS.match(line) or not _COMMAND_WORDS.search(line) for line in lines)


#: Programs that change nothing, whatever they are given, and those of them that also
#: always end well.
_IDLE = frozenset(("true", ":", "echo", "printf", "sleep", "date", "exit", "test", "[", "cd", "pwd", "set", "export", "unset", "umask"))
_ENDS_WELL = frozenset(("true", ":", "echo", "printf", "sleep", "date"))


def _parts(command: str) -> Optional[List[Tuple[str, List[str]]]]:
    """A command's parts, each with the operator before it; None where it writes a file or
    is more than a plain list of commands, so what it does is not said here."""
    import shlex
    if re.search(r"[`(){}]|\$\(", command):
        return None
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
    lex.whitespace_split, lex.commenters = True, ""
    try:
        words = list(lex)
    except ValueError:
        return None
    out: List[Tuple[str, List[str]]] = [("", [])]
    at = iter(words)
    for w in at:
        if w.startswith("#"):
            break
        if set(w) <= set("<>&") and set(w) & set("<>"):
            to = next(at, "")
            if ">" in w and to != "/dev/null" and not (w.endswith("&") and to.isdigit()):
                return None
            if out[-1][1] and out[-1][1][-1].isdigit():
                out[-1][1].pop()        # the 2 of `2>&1`
        elif set(w) <= set(";&|"):
            out.append((w, []))
        else:
            out[-1][1].append(w)
    return [(how, said) for how, said in out if said]


def changes_nothing(command: str) -> bool:
    """Whether every part of a command only looks or does nothing at all, as `true` and
    `cat x` do."""
    parts = _parts(command)
    return parts is not None and all(
        said[0] in _IDLE and not (said[0] == "date" and any(w.startswith(("-s", "--set")) for w in said))
        or _ONLY_LOOKS.match(" ".join(said)) for _, said in parts)


def never_fails(command: str) -> bool:
    """Whether a command ends well whatever is so there, as `is-up || true` does."""
    well = False
    for how, said in _parts(command) or [("", ["?"])]:
        this = said[0] in _ENDS_WELL or said == ["exit", "0"]
        well = this and well if how == "&&" else this or well if how == "||" else this
    return well


def _proves_nothing(command: str, expect: str) -> bool:
    """Whether a check would pass whatever the steps did: it can't end badly, and what it
    must say is not asked for, or is what it says by itself."""
    if not never_fails(command):
        return False
    well, anyway = False, []
    for how, said in _parts(command) or ():
        if said[0] in ("echo", "printf") and (how in ("", ";") or how == "&&" and well):
            anyway += said[1:]
        this = said[0] in _ENDS_WELL
        well = this and well if how == "&&" else this or well if how == "||" else this
    return not expect or R.holds(" ".join(anyway), expect)


def _several(command: str) -> bool:
    """Whether a command is more than one, so it can end badly with some of it done."""
    parts = _parts(command)
    return bool(re.search(r"[;&|]", re.sub(r"'[^']*'|\"[^\"]*\"", "", command))) if parts is None else sum(not changes_nothing(" ".join(said)) for _, said in parts) > 1


def _puts_nothing_back(undo: Dict[str, Any]) -> bool:
    return changes_nothing(undo["do"]) if undo.get("do") else (undo.get("request") or {}).get("method") in R.READS


# ── what a model writes ──────────────────────────────────────────────────────

def _line(raw: Any, what: str, most: int = COMMAND_MAX) -> str:
    text = str(raw or "").strip()
    if not text or re.search(r"[\r\n\x00]", text) or len(text) > most:
        raise PlanRefused(f"{what} is one line, at most {most} characters. Split a script into steps.")
    if R.unseen(text):
        raise PlanRefused(f"{what} holds letters that can't be seen on a card. Write it without them.")
    if any(c != " " and unicodedata.category(c) == "Zs" for c in text):
        # It looks like a space and is a letter to a shell: one word where two are read.
        raise PlanRefused(f"{what} holds a space that is not a plain one. Write it with plain spaces.")
    if text.startswith("@"):
        raise PlanRefused(f"{what} is a command, and none starts with “@”.")
    return text


def _said(raw: Any) -> str:
    """A model's words on a card: one line, and nothing in them that isn't seen."""
    return "".join(ch for ch in " ".join(str(raw or "").split()) if not R.unseen(ch))


_METHOD = re.compile(rf"^({'|'.join(R.METHODS)})\s+/", re.I)


def _act(raw: Any, what: str, known: Any = ()) -> Dict[str, Any]:
    """`{"do": command}` or `{"request": {...}}` from either way of writing it."""
    if isinstance(raw, str):
        raw = {"request": raw} if _METHOD.match(raw.strip()) else {"do": raw}
    if not isinstance(raw, dict):
        raise PlanRefused(f"{what} is a command, or a request like “POST /api/rules”.")
    if raw.get("type"):
        if any(raw.get(k) for k in ("do", "command", "run", "request", "path")):
            raise PlanRefused(f"{what} types on a console, runs a command or sends a request: one of them.")
        lines = raw["type"].splitlines() if isinstance(raw["type"], str) else raw["type"]
        if not isinstance(lines, list) or len(lines) > LINES_MAX or not all(isinstance(ln, str) for ln in lines):
            raise PlanRefused(f"{what} types a list of lines, at most {LINES_MAX}.")
        # What they may say is a matter of which command line it is: `_lines`, with the map.
        return {"type": [ln.strip() for ln in lines if ln.strip()], **({"over": "console"} if raw.get("over") == "console" else {})}
    command = raw.get("do") or raw.get("command") or raw.get("run")
    if isinstance(command, str) and _METHOD.match(command.strip()) and not raw.get("request"):
        raw, command = {**raw, "request": command}, None
    if isinstance(command, str) and command.strip().startswith("curl ") and raw.get("request"):
        command = None      # the same thing said twice, and the request is the one that signs in
    if command and (raw.get("request") or raw.get("path")):
        raise PlanRefused(f"{what} is a command or a request, not both. Make it two steps.")
    if command:
        text = _line(command, what)
        if any(f"{{{slot}}}" in text for slot in ("user", "secret", "otp")):
            raise PlanRefused(f"{what} puts a login in a command, where it would be seen on that machine. A login "
                              "goes only in a request to the thing it is linked to.")
        # What every host's own gate refuses, whoever asks: said now, not halfway.
        verdict = guard.check(text)
        if not verdict.allowed:
            raise PlanRefused(f"{what} would be refused on any machine. {verdict.reason}")
        return {"do": text}
    if not raw.get("request") and not raw.get("path"):
        raise PlanRefused(f"{what} does nothing: it needs “do” with a command, or “request” like “POST /api/rules”. What "
                          "to look at after it goes in “check”.")
    raw, by_login = R.meant(raw, known)
    try:
        return {"request": R.parse(raw), **({"by_login": True} if by_login else {})}
    except R.RequestRefused as e:
        raise PlanRefused(f"{what}: {e}") from None


#: What only makes live what other steps wrote down (`infra_gear.live_by`): with them
#: undone, it is asked again.
LIVE_PATHS = re.compile(r"/api/firewall/(?:filter/apply|alias/reconfigure)|/api/unbound/service/reconfigure")


def parse(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The plan in one shape, or `PlanRefused` with the sentence that fixes it."""
    title = _said(raw.get("title") or raw.get("goal") or raw.get("what"))
    steps = raw.get("steps")
    if isinstance(steps, dict):
        steps = [steps]
    if raw.get("each") and isinstance(steps, list) and steps:
        return _each(raw, steps, title)
    if not isinstance(steps, list) or not steps:
        raise PlanRefused("`change` needs “steps”: a list, each with “on” (a name on the map) and “do” (a command) or "
                          "“request” (like “POST /api/rules”).")
    # A small model often writes “then look whether it is up” as one more step.
    looks = [s for s in steps if isinstance(s, dict) and s.get("check") and not any(
        s.get(k) for k in ("do", "command", "run", "request", "path"))]
    if looks and len(looks) < len(steps):
        steps = [s for s in steps if s not in looks]
        after = raw.get("check") or raw.get("checks") or []
        raw = {**raw, "check": [*(after if isinstance(after, list) else [after]),
                                *(_said(s.get("on") or s.get("name")) for s in looks)]}
    if len(steps) > STEPS_MAX:
        raise PlanRefused(f"A plan has at most {STEPS_MAX} steps. Plan the first part, and the rest after it worked.")
    if not title:       # small models leave it out, and the steps say what it is
        title = next((_said(s.get("why") or s.get("says")) for s in steps if isinstance(s, dict) and (s.get("why") or s.get("says"))), "") or "Change " + (
            ", ".join(dict.fromkeys(_said(s.get("on") or s.get("name")) for s in steps if isinstance(s, dict))) or "something")
    out: Dict[str, Any] = {"title": title[:TITLE_MAX], "steps": [], "add": [], "check": []}
    known: set = set()
    for n, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise PlanRefused(f"Step {n} is an object with “on” and “do” or “request”.")
        on = _said(step.get("on") or step.get("name"))
        if not on:
            raise PlanRefused(f"Step {n} needs “on”: the name of the thing on the map it changes.")
        act = {"on": on, **_act(step, f"Step {n}", known)}
        why = _said(step.get("why") or step.get("says"))
        if why:
            act["why"] = why[:TITLE_MAX]
        for req in (act.get("request"),):
            if req:
                _known(req, known, f"Step {n}")
                known |= set(req.get("save") or {})
        if act.get("type") and not isinstance(step.get("undo"), dict):
            # The way back on a console is lines too, however they are written.
            step = {**step, "undo": {"type": step["undo"], "over": step.get("over")} if step.get("undo") else None}
        if step.get("undo"):
            act["undo"] = _act(step["undo"], f"The undo of step {n}", known)
            if act["undo"].get("request"):
                act["undo"]["request"].pop("save", None)
                _known(act["undo"]["request"], known, f"The undo of step {n}")
            if _puts_nothing_back(act["undo"]):
                if step.get("moves") or _risky(act):
                    raise PlanRefused(f"The undo of step {n} changes nothing, so it would put nothing back. Write what takes the step away "
                                      "again.")
                act.pop("undo")     # and the card says that this step has no way back
        if step.get("moves"):
            act["moves"] = _move(step["moves"], on, n)
            if not act.get("undo"):
                raise PlanRefused(f"Step {n} gives “{act['moves']['on']}” another address, so it needs “undo”: exactly how it gets "
                                  "the old one back.")
        if not act.get("undo") and _risky(act) and not LIVE_PATHS.fullmatch((act.get("request") or {}).get("path", "").split("?")[0].rstrip("/")):
            raise PlanRefused(f"Step {n} touches the network or the way in, so it needs “undo”: exactly how to put it "
                              "back if Pantheon can't get in after it.")
        out["steps"].append(act)
    typed = [s for s in out["steps"] if s.get("type") or (s.get("undo") or {}).get("type")]
    for n, s in enumerate(out["steps"], 1):
        if s in typed and (s.get("undo") or not s.get("type")) and not (s.get("type") and (s.get("undo") or {}).get("type")):
            raise PlanRefused(f"Step {n} types on “{s['on']}”, so it needs “undo”: the lines that put it back, such as `no vlan 30`.")
    adds = raw.get("add") or raw.get("adds") or []
    if isinstance(adds, dict):
        adds = [adds]
    if not isinstance(adds, list) or len(adds) > ADDS_MAX or not all(isinstance(a, dict) and a.get("name") for a in adds):
        raise PlanRefused(f"“add” is a list of at most {ADDS_MAX} new things, each with a “name”, and “inside”, "
                          "“address” and “port” where it has them.")
    if R.unseen(json.dumps(adds, ensure_ascii=False)):
        raise PlanRefused("“add” holds letters that can't be seen on a card. Write it without them.")
    for a in adds:
        try:
            I.clean({k: a[k] for k in _ADD if a.get(k) not in (None, "", []) and k not in ("inside", "connects")})
        except I.InfraRefused as e:
            raise PlanRefused(f"“{str(a['name'])[:60]}”: {e.sentence}") from None
        out["add"].append({k: a[k] for k in _ADD if a.get(k) not in (None, "", [])})
    if raw.get("drawing"):
        # `B2788`. It brings the network to what the person drew.
        said = raw["drawing"]
        out["drawing"] = [_said(z) for z in said][:STEPS_MAX] if isinstance(said, list) else [_said(said)] if isinstance(said, str) else []
        by_hand = raw.get("by_hand") or []
        out["by_hand"] = [_said(b)[:300] for b in (by_hand if isinstance(by_hand, list) else [by_hand])][:CHECKS_MAX]
    checks = raw.get("check") or raw.get("checks") or []
    if isinstance(checks, (str, dict)):
        checks = [checks]
    if isinstance(checks, list):
        checks = [c for n, c in enumerate(checks) if c not in checks[:n]]
    if not isinstance(checks, list) or len(checks) > CHECKS_MAX:
        raise PlanRefused(f"“check” is a list of at most {CHECKS_MAX}: names on the map to see are up, or commands.")
    for n, c in enumerate(checks, 1):
        if isinstance(c, str):
            out["check"].append({"on": _said(c)})
            continue
        on = _said(c.get("on") or c.get("name")) if isinstance(c, dict) else ""
        if not on:
            raise PlanRefused(f"Check {n} is a name on the map, or an object with “on” and a command that ends well "
                              "only when it worked.")
        if c.get("say"):
            line, expect = _line(c["say"], f"Check {n}"), " ".join(str(c.get("expect") or "").split())[:200]
            if not expect:
                raise PlanRefused(f"Check {n} looks with “say”, so “expect” holds the words that must be in the answer.")
            out["check"].append({"on": on, "say": line, "expect": expect})
            continue
        if not any(c.get(k) for k in ("do", "command", "run", "request", "path")):
            out["check"].append({"on": on})
            continue
        act = {"on": on, **_act(c, f"Check {n}", known)}
        req = act.get("request")
        if req:
            if req["method"] not in (*R.READS, "POST"):     # a POST some makers look with: `fit` knows whose it is
                raise PlanRefused(f"Check {n} only looks, so its request is a GET.")
            req.pop("save", None)
            _known(req, known, f"Check {n}")
        elif _risky(act) or _destroys(act):
            raise PlanRefused(f"Check {n} would change something, and a check only looks. Make it a step, with its "
                              "“undo”.")
        if c.get("expect"):
            act["expect"] = " ".join(str(c["expect"]).split())[:200]
            if R.unseen(act["expect"]):
                raise PlanRefused(f"Check {n} expects letters that can't be seen on a card. Write it without them.")
        if act.get("do") and _proves_nothing(act["do"], act.get("expect", "")):
            raise PlanRefused(f"Check {n} ends well whatever the steps did, so it proves nothing. Write a command that ends badly when it "
                              "did not work, or “expect” with words that are in its answer only when it did.")
        out["check"].append(act)
    for n, s in enumerate(out["steps"], 1):
        if s in typed and not any(c.get("say") and I.key_of(c["on"]) == I.key_of(s["on"]) for c in out["check"]):
            raise PlanRefused(f"Step {n} types on “{s['on']}”, so “check” needs a look there: {{\"on\": \"{s['on']}\", \"say\": "
                              "\"show …\", \"expect\": \"what it must say\"}.")
    return out


def _each(raw: Dict[str, Any], steps: List[Any], title: str) -> Dict[str, Any]:
    """`B2921`. The same steps on many machines, one machine after the other: the whole
    of it on the first, its checks, and only then the next. What is written once is held
    to the same rules as any plan, once for each machine."""
    names = raw["each"] if isinstance(raw["each"], list) else [raw["each"]]
    names = list(dict.fromkeys(_said(n) for n in names if _said(n)))
    if not names or len(names) > EACH_MAX or not all(isinstance(n, str) for n in names):
        raise PlanRefused(f"“each” is a list of names on the map, at most {EACH_MAX}: the machines it goes through, one after the other.")
    if any(raw.get(k) for k in ("add", "adds", "drawing")) or any(isinstance(s, dict) and s.get("moves") for s in steps):
        raise PlanRefused("A plan with “each” does the same on every one of them. New things, new addresses and the drawing go in a plan of their own.")

    def elsewhere(act: Any) -> bool:
        on = _said(act.get("on") or act.get("name") or "")
        return bool(on) and on not in names and on.lower() not in ("each", "all", "each of them")
    named = [s for s in steps if isinstance(s, dict) and elsewhere(s)]
    if named:
        raise PlanRefused(f"With “each”, the steps have no “on”: they run on each of those. What is done on “{_said(named[0].get('on') or named[0].get('name'))}” "
                          "goes in a plan of its own.")
    checks = raw.get("check") or raw.get("checks") or []
    checks = [{"on": c} if isinstance(c, str) else c for c in (checks if isinstance(checks, list) else [checks])]

    def its_own(name: str) -> List[Any]:
        """The checks of one of them: on itself, but for one that names something else, such as the page they all serve."""
        return [c if not isinstance(c, dict) or elsewhere(c) else {k: v for k, v in c.items() if k not in ("on", "name")} | {"on": name} for c in checks]
    if len(names) == 1:         # the same on one is a plain plan
        return parse({**{k: v for k, v in raw.items() if k not in ("each", "checks")}, "check": its_own(names[0]),
                      "steps": [{**s, "on": names[0]} if isinstance(s, dict) else s for s in steps]})
    out: Dict[str, Any] = {"title": title or "The same on each", "steps": [], "add": [], "check": [], "each": names}
    for lot, name in enumerate(names):
        got = parse({"title": out["title"], "steps": [{**s, "on": name} if isinstance(s, dict) else s for s in steps], "check": its_own(name) or [{"on": name}]})
        out["title"] = got["title"] if not title and not lot else out["title"]
        out["steps"] += [{**s, "lot": lot} for s in got["steps"]]
        out["check"] += [{**c, "lot": lot} for c in got["check"]]
    return out


def _move(raw: Any, on: str, n: int) -> Dict[str, str]:
    """`moves`: what answers at another address once the step has run."""
    raw = {"on": on, "address": raw} if isinstance(raw, str) else raw if isinstance(raw, dict) else {}
    try:
        got = I.clean({"name": _said(raw.get("on") or raw.get("name") or on), "address": raw.get("address") or ""})
        if not got.get("address") or got.get("port"):
            raise I.InfraRefused("it needs the new address alone")
    except I.InfraRefused as e:
        raise PlanRefused(f"Step {n}: “moves” is {{\"on\": \"a name on the map\", \"address\": \"the address it has after this step\"}} "
                          f"({e.sentence}).") from None
    return {"on": got["name"], "address": got["address"]}


def on_consoles(plan: Dict[str, Any]) -> bool:
    """Whether it types anywhere: half of that is taken back whatever stopped it."""
    return any(s.get("type") for s in plan["steps"])


def _over_console(steps: List[Dict[str, Any]]) -> bool:
    """Whether steps held against the map are typed on a console, and not on a
    command line of an ordinary network."""
    return any(s.get("over") == "console" for s in steps)


def _known(req: Dict[str, Any], known: set, what: str) -> None:
    for name in R.slots(req):
        if name not in known and name not in R.LOGIN_SLOTS:
            raise PlanRefused(f"{what} uses {{{name}}}, which no step before it saves. A step saves a value from its "
                              "answer with “save”.")


def _risky(act: Dict[str, Any]) -> bool:
    if act.get("type"):
        return False        # its undo is asked of every one, and its way back is another way
    return touches_network(act["do"]) if act.get("do") else R.touches_network(act["request"])


def _destroys(act: Dict[str, Any]) -> bool:
    """Whether what it does is known to remove something."""
    if act.get("do"):
        from src.agent_tools.hosts_tools import destroys
        return destroys(act["do"])
    req = act.get("request") or {}
    return req.get("method") == "DELETE" or req.get("method") not in R.READS and bool(_REMOVES.search(req.get("path", "").split("?")[0]))


def tag(act: Dict[str, Any]) -> str:
    """`destructive` for what removes or overwrites, as a host fix's step is read,
    and for what isn't known to be otherwise and has no way back in the plan."""
    if act.get("type"):
        return "destructive" if any(re.match(r"(no|clear|default|shutdown)\b", ln, re.I) for ln in act["type"]) else "reversible"
    if act.get("do"):
        from src.agent_tools.hosts_tools import step_tag
        return step_tag(act["do"], bool(act.get("undo")))
    if _destroys(act):
        return "destructive"
    return "reversible" if act.get("undo") or act["request"]["method"] in R.READS else "destructive"


def say(act: Dict[str, Any]) -> str:
    if act.get("type"):
        return "\n".join(act["type"])
    return act.get("say") or act.get("do") or R.words(act["request"])


# ── against the map ──────────────────────────────────────────────────────────

def doors(entry: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """How a thing can be acted on: `commands`, the thing whose machine runs
    them (itself, or the nearest it runs inside), and `login`, the one its web
    address is signed in to with. Either may be None."""
    at, seen = entry, set()
    runs = None
    while at is not None and at["id"] not in seen:
        seen.add(at["id"])
        if at.get("host") and at.get("host_changes"):
            runs = at
            break
        at = by_id.get(at.get("inside") or "")
    login = entry.get("login") if entry.get("url") else None
    return {"commands": runs, "login": login if login and login.get("here") else None}


def new_entries(plan: Dict[str, Any], whole: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What the plan will put on the map, in the shape of an entry."""
    out: List[Dict[str, Any]] = []
    for n, a in enumerate(plan["add"]):
        if any(I.key_of(e["name"]) == I.key_of(a["name"]) for e in whole + out):
            continue        # it is there already, so there is nothing to add
        inside = I.pick(whole + out, a["inside"]) if a.get("inside") else None
        if a.get("inside") and inside is None:
            raise PlanRefused(f"“{a['name']}” goes inside “{a['inside']}”, which is not on the map.")
        want = I.clean({k: v for k, v in a.items() if k not in ("inside", "connects")})
        e = {"id": f"new:{n}", "name": want["name"], "address": want.get("address", ""), "port": want.get("port"),
             "scheme": want.get("scheme", ""), "path": want.get("path", ""), "notes": want.get("notes", ""),
             "inside": inside["id"] if inside else None,
             "inside_names": [inside["name"], *inside["inside_names"]] if inside else [],
             "at": want.get("address") or (inside["at"] if inside else ""), "kind": want.get("kind", ""), "links": [],
             "seen": None, "network": None, "host": None, "host_changes": False, "login": None, "ghost": True}
        e["shown_kind"] = I.shown_kind(e, False)
        e["url"] = I.url_of(e)
        out.append(e)
    return out


Fit = Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]


#: A command that asks to be root. On a machine whose owner lets plans do that,
#: only a command with this word in it, as the card shows it, runs from the
#: account that may (`host_ssh.ROOT_USER`): one that hid it would find no rights.
_ROOT = re.compile(r"\bsudo\b")


#: What only the machine around a guest has.
_GUEST = re.compile(r"\s*(?:sudo\s+(?:-n\s+)?)?(?:/usr/s?bin/)?(?:qm|pct|virsh|vzdump|qmrestore|pvesh|pvesm|pveum|xe|lxc|incus)\s")


def fit(plan: Dict[str, Any], whole: List[Dict[str, Any]], *, going_back: bool = False, opening: Optional[str] = None) -> Fit:
    """`(new things, each step with what it runs on, each check)` or
    `PlanRefused`, saying what is there instead. Reads only the map: the card and
    the run both ask it. `opening` (`B3042`) is the person a card is for: a command on a
    machine Apollo has no way into fits when they may give one, and the card asks for it."""
    new = new_entries(plan, whole)
    everything = whole + new
    by_id = {e["id"]: e for e in everything}
    moved: Dict[str, str] = {}      # what has another address by this step, `{old: new}`

    def _now(e: Dict[str, Any]) -> Dict[str, Any]:
        if not e or e["at"] not in moved:
            return e
        e = {**e, "at": moved[e["at"]], "address": moved.get(e["address"], e["address"])}
        return {**e, "url": I.url_of(e)}

    def _on(act: Dict[str, Any], what: str) -> Dict[str, Any]:
        entry = I.pick(everything, act["on"])
        if entry is None:
            # What it could mean comes first: a request goes to something signed
            # in to, a check to something the steps change.
            likely = [e["name"] for e in whole if act.get("request") and e.get("url") and doors(e, by_id)["login"]]
            likely += [s["on"] for s in plan["steps"] if what.startswith("Check") and I.pick(everything, s["on"])]
            names = ", ".join(f"“{n}”" for n in dict.fromkeys(likely + [e["name"] for e in whole])) or "nothing yet"
            raise PlanRefused(f"{what} is on “{act['on'][:60]}”, which is not the name of a thing on the map. Write one of "
                              f"these there instead: {names[:900]}.")
        ways = doors(entry, by_id)
        entry = _now(entry)
        ways["commands"] = _now(ways["commands"])
        out = {**act, "entry": entry}
        if act.get("do"):
            around = by_id.get(entry.get("inside")) if (entry.get("shown_kind") or entry["kind"]) in ("vm", "container") else None
            if around and _GUEST.match(act["do"]) and around["name"] != entry["name"]:
                raise PlanRefused(f"{what} runs `{act['do'][:60]}` on “{entry['name']}”, which is the guest. That is a command of the machine it "
                                  f"runs in: write “on”: “{around['name']}” there.")
            if ways["commands"] is None and opening and not ways["login"]:
                from src.access_asks import openable
                ways["commands"] = openable(entry, by_id, opening)
            if ways["commands"] is None:
                raise PlanRefused(_no_commands(entry, what, act["do"] if ways["login"] else ""))
            out["machine"] = ways["commands"]
            if ways["commands"].get("host_sudo"):
                from src.hosts import as_root       # `B2917`: on the card already, so the yes is for it
                out["do"] = as_root(act["do"])
            out["root"] = bool(ways["commands"].get("host_root") and _ROOT.search(out["do"]))
        elif act.get("type") or act.get("say"):
            from src import cli_dialects
            out.update(_lines(act, entry, what))
            if out.get("type") and "undo" not in act and what.startswith("Step"):      # with the undo most such lines have
                raise PlanRefused(f"{what} types on “{act['on']}”, so it needs “undo”: the lines that put it back. If nothing of it was there "
                                  "before, that is " + json.dumps(cli_dialects.backwards(out["type"], (entry.get("cli") or entry["console"])["family"]),
                                                                  ensure_ascii=False) + ". What was there before is put back by its own line.")
        elif act.get("request"):
            from src import infra_gear as G
            shut = G.never_changed(entry, act["request"])       # `B2904`: a server's own controller is only looked at
            if shut:
                raise PlanRefused(f"{what} can't be done from here. {shut}")
            if not entry.get("url"):
                signs_in = [f"“{e['name']}”" for e in whole if e.get("url") and doors(e, by_id)["login"]][:6]
                raise PlanRefused(f"{what} is a web request, and “{entry['name']}” has no web address on the map (an "
                                  "address and a port)." + (f" These have one and a login: {', '.join(signs_in)}."
                                                            if signs_in else ""))
            out["login"] = ways["login"]
            if (act.get("by_login") or any(s in R.slots(act["request"]) for s in R.LOGIN_SLOTS)) and not ways["login"]:
                raise PlanRefused(f"{what} signs in to “{entry['name']}”, and no login is linked to it for that "
                                  "address. The person drags one onto it on the Network page.")
        return out

    steps = []
    for n, step in enumerate(plan["steps"], 1):
        s = _on(step, f"Step {n}")
        if step.get("undo"):
            s["undo"] = _on({"on": step["on"], **step["undo"]}, f"The undo of step {n}")
        s["timer"] = bool(step.get("do") and step.get("undo", {}).get("do") and _risky(step))
        if s["timer"] and s["root"] != s["undo"]["root"] and not going_back:
            raise PlanRefused(f"Step {n} has a timer on “{s['machine']['name']}”, which runs it and its undo from one account. "
                              "Write `sudo -n` in both or in neither.")
        if step.get("moves"):
            s["moves"] = _moves(step["moves"], s, everything, n)
            s["timer"] = s["timer"] or bool(s["moves"]["itself"])
            moved[s["moves"]["from"]] = s["moves"]["to"]
        steps.append(s)
    if not going_back:
        _made_live(steps)
    consoles = {s["entry"]["id"] for s in steps if s.get("over") == "console"}
    checks = [_on({**c, "over": "console"} if c.get("say") and (I.pick(everything, c["on"]) or {}).get("id") in consoles else c,
                  f"Check {n}") for n, c in enumerate(plan["check"], 1)]
    if consoles:
        _only_consoles(steps, checks, consoles)
    if plan.get("each") and not going_back:
        _one_by_one(steps, bool(consoles))
    from src import infra_gear as G
    for n, c in enumerate(checks, 1):       # `B2904`
        if c.get("request") and not G.only_looks(c["entry"], c["request"]):
            raise PlanRefused(f"Check {n} only looks, and {c['request']['method']} {c['request']['path'][:80]} can change something on "
                              f"“{c['entry']['name']}”. Its request is a GET, or what its maker asks with.")
    return new, steps, checks


def _one_by_one(steps: List[Dict[str, Any]], console: bool) -> None:
    """`B2921`. What “each” may go through: things that are not the same one twice, so one is
    done before the next is touched, and none on its console, where a rehearsal and the
    way back are for one plan on one device."""
    if console:
        raise PlanRefused("What is typed on a console is rehearsed, approved and taken back as one plan for one device, so it does not go "
                          "through many with “each”. Write one plan for each.")
    seen: Dict[str, str] = {}
    for lot in range(steps[-1]["lot"] + 1):
        mine = [s for s in steps if s["lot"] == lot]
        name = mine[0]["entry"]["name"]
        keys = {mine[0]["entry"]["id"], *(s["machine"]["host"] for s in mine if s.get("machine"))}
        for key in keys & set(seen):
            raise PlanRefused(f"“{name}” is in “each” twice." if seen[key] == name else
                              f"“{seen[key]}” and “{name}” in “each” are one machine. Name it once.")
        seen.update(dict.fromkeys(keys, name))


def each_names(steps: List[Dict[str, Any]]) -> List[str]:
    """What a plan with “each” goes through, by its names on the map: a model may have
    written an id, or “the firewall”, and the yes is for what that is."""
    return list(dict.fromkeys(s["entry"]["name"] for s in sorted(steps, key=lambda s: s["lot"])))


def _made_live(steps: List[Dict[str, Any]]) -> None:
    """A change that its gear only writes down needs the request that makes it live after
    it, or a plan ends well and nothing is different."""
    from src import infra_gear as G
    for n, s in enumerate(steps, 1):
        path = G.live_by(s["entry"], s.get("request"))
        if path and not any(o["entry"]["id"] == s["entry"]["id"] and o.get("request") and o["request"]["path"].split("?")[0].rstrip("/") == path for o in steps[n:]):
            raise PlanRefused(f"Step {n} is only written down on “{s['entry']['name']}” until another request makes it live. Add this as the step after: "
                              + json.dumps({"on": s["entry"]["name"], "request": f"POST {path}"}, ensure_ascii=False) + ". It needs no undo of its own.")


def _lines(act: Dict[str, Any], entry: Dict[str, Any], what: str) -> Dict[str, Any]:
    """Lines for a device's command line, held to the one they are for: `over` says
    whether that is its SSH on an ordinary network or its console."""
    from src import cli_dialects, command_lines, console_trials
    from src.console_words import LineRefused, look
    from src.consoles import LOOKS, ConsoleRefused
    cli = entry.get("cli")
    try:
        if not cli or act.get("over") == "console":
            c = console_trials.device(entry, what)
            if act.get("type"):
                return {"over": "console", "type": console_trials.clean_lines(act["type"], what)}
        else:
            c = cli
            problem = command_lines.usable(entry["name"], cli, change=bool(act.get("type")))
            if problem:
                raise PlanRefused(f"{what}: {problem}")
            if act.get("type"):
                return {"over": "cli", "type": cli_dialects.clean_lines(cli_dialects.BY_NAME[cli["facts"]["os"]], act["type"], what)}
    except ConsoleRefused as e:
        raise PlanRefused(e.sentence) from None
    except LineRefused as e:
        raise PlanRefused(str(e)) from None
    if not look(c["family"], act["say"]):
        raise PlanRefused(f"{what}: “{act['say']}” is not a line that only looks. {(LOOKS if c is not cli else command_lines.LOOKS)[c['family']]}")
    return {"over": "cli" if c is cli else "console"}


def _only_consoles(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]], consoles: set) -> None:
    """`B2796`. What a plan on a console may hold beside it: nothing that was not
    rehearsed with it."""
    if not all(s.get("over") == "console" for s in steps):
        raise PlanRefused("A plan that types on a console holds only such steps, each with “undo”: the lines that put it back. "
                          "Make anything else a plan of its own.")
    for n, c in enumerate(checks, 1):
        if c.get("do") or c.get("request"):
            raise PlanRefused(f"Check {n}: after typing on a console, look on it (“say” and “expect”) or name what must be up.")
        if c.get("say") and c["entry"]["id"] not in consoles:
            raise PlanRefused(f"The check on “{c['entry']['name']}” looks on a console no step types on, so there is no spare to rehearse it "
                              "on. Use `infra read` there, or name it as something that must be up.")


def _moves(move: Dict[str, str], step: Dict[str, Any], whole: List[Dict[str, Any]], n: int) -> Dict[str, Any]:
    """What a step moves, or `PlanRefused`: `itself` when the command runs on the
    machine that moves, so the way back in is at the new address."""
    e = I.pick(whole, move["on"])
    if e is None or not e.get("address"):
        raise PlanRefused(f"Step {n} moves “{move['on']}”, which is not a thing on the map with an address of its own.")
    other = next((o for o in whole if o.get("address") == move["address"] and o["id"] != e["id"]), None)
    if other:
        raise PlanRefused(f"Step {n} gives “{e['name']}” the address {move['address']}, which “{other['name']}” has. Pick a free one.")
    itself = bool(step.get("do") and step["machine"]["id"] == e["id"])
    if itself and not (step.get("undo") or {}).get("do"):
        raise PlanRefused(f"Step {n} moves the machine it runs on, so its undo is a command there too.")
    return {"id": e["id"], "name": e["name"], "from": e["address"], "to": move["address"], "host": e.get("host"), "itself": itself}


def _target(act: Dict[str, Any], new: bool) -> str:
    """What one act stands on, for comparing with what a card showed: never
    shown, so a digest. Something the plan adds has no id until it is there."""
    e, machine, login = act["entry"], act.get("machine") or {}, act.get("login") or {}
    spoken = e["url"] if login or e.get("scheme") else [e["at"], e["port"]]
    stands = [I.key_of(e["name"]) if new else e["id"], spoken, machine.get("host"), machine.get("at"),
              login.get("id") or login.get("label")]
    if act.get("type") or act.get("say"):       # the device that answered there, and the way to it
        c = e["cli"] if act.get("over") == "cli" else e["console"]
        stands.append([c["port"], c["classical"], c["facts"]] if act.get("over") == "cli" else
                      [c["says"], c.get("via"), c.get("suffix"), c.get("first"), c["facts"]])
    return hashlib.sha256(json.dumps(stands).encode()).hexdigest()[:24]


def _acts(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [a for s in steps for a in (s, s.get("undo")) if a] + checks


def edges(card: Any) -> List[List[str]]:
    """What a card said each step does to the zones, for `carry_out`."""
    return [list(s.get("edges") or []) for s in (card or {}).get("steps") or []]


def targets(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> List[List[Any]]:
    """`[is it new, digest, may it be root, the way in to its machine]` for every step,
    undo and check, in order."""
    return [[bool(a["entry"].get("ghost")), _target(a, bool(a["entry"].get("ghost"))), bool(a.get("root")), _way(a)]
            for a in _acts(steps, checks)]


def _way(act: Dict[str, Any]) -> Optional[List[str]]:
    """Which host a command is sent to, and what is proven of it there
    (`infra.entries`, `host_way`): its name can be given to another."""
    return (act.get("machine") or {}).get("host_way")


def _moved(seen: Any, acts: List[Dict[str, Any]], access: Any = None) -> Optional[str]:
    """The sentence for what is not what the card showed, or None. `access`: what the
    person gave on that very card, so root there and a way in made for it are not news."""
    if not isinstance(seen, list) or len(seen) != len(acts):
        return "This plan was not shown on a card, so it does not run."
    for (new, digest, root, *way), a in zip(seen, acts):     # `way`: kept with plans since it was sealed too
        if a.get("root") and not root and not (access and access.root(a["machine"]["host"])):
            return (f"“{a['machine']['name']}” lets a plan run any command as root now, and did not when you saw this "
                    "plan. Ask for the plan again and look at it.")
        if access and (a.get("machine") or {}).get("id") in access.opened:
            a = {**a, "machine": {**a["machine"], "host": None, "host_way": None}}
        if way and way[0] != _way(a):
            return (f"The way in to “{a['machine']['name']}” is not what it was when you saw this plan: its address, its port, its "
                    "account or its key is another now. Ask for the plan again and look at it.")
        if _target(a, new) != digest:
            return (f"“{a['entry']['name']}” is not what it was when you saw this plan: its address, its login or the "
                    "machine under it is another now. Ask for the plan again and look at it.")
    return None


def _no_commands(entry: Dict[str, Any], what: str, command: str = "") -> str:
    if entry.get("host"):
        return (f"{what} runs a command on “{entry['name']}”, which this account may look at and not change. Its owner "
                "lets them in Settings → Host access.")
    same = R.from_curl(command, entry)
    if same:        # `B2919`: the very step, written the way that goes through
        return (f"{what} runs curl on “{entry['name']}”, where no command can be run. Its web API is asked from here, and its login is put "
                "in by itself. Write that step as " + json.dumps({"on": entry["name"], **same}, ensure_ascii=False) + ", with its “undo”.")
    return (f"{what} runs a command on “{entry['name']}”, and Apollo has no way into it or anything it runs inside. The "
            "person opens one with “Let Apollo in” on the Network page" + (
                ", or use a request to its web API." if entry.get("url") else "."))


def _new_says(add: Dict[str, Any]) -> str:
    """What a new thing will say of itself on the map, beside its name on the
    card: the map keeps it as the person's own, so they read it first."""
    want = I.clean({k: v for k, v in add.items() if k != "inside"})
    port = f":{want['port']}" if want.get("port") else ""
    at = (want.get("address") or "") + port
    said = [f"at {at}" if want.get("address") else f"port {port[1:]}" if port else "",
            f"page {want['path']}" if want.get("path") else ""]
    said += [f"connected to “{c['to']}”" + (f" ({c['label']})" if c["label"] else "") for c in want.get("connects") or []]
    said.append(f"note: “{want['notes']}”" if want.get("notes") else "")
    return ", ".join(t for t in said if t)


def _named(names: List[str]) -> List[str]:
    """Names for a card, and how many more there are where it can't hold all."""
    return names if len(names) <= TOUCHES_MAX else [*names[:TOUCHES_MAX], f"and {len(names) - TOUCHES_MAX} more, not named here"]


def _where(act: Dict[str, Any]) -> str:
    """Where one act goes, beside it on the card: the machine when it is not the
    thing itself, or the address and the login's name."""
    if act.get("type") or act.get("say"):
        return "on its command line, over SSH" if act.get("over") == "cli" else f"on its console, over {act['entry']['console']['says']}"
    if act.get("do"):
        machine = act["machine"]
        return ", ".join([f"on “{machine['name']}”"] * (machine["id"] != act["entry"]["id"])
                         + ["as root"] * bool(_ROOT.search(act["do"])))
    if not act.get("request"):
        return ""
    return f"to {act['entry']['url']}" + (f", signed in with “{act['login']['label']}”" if act.get("login") else "")


def card(plan: Dict[str, Any], whole: List[Dict[str, Any]], *, owner: Optional[str] = None,
         rehearsing: bool = False, asking: Optional[str] = "") -> Dict[str, Any]:
    """What the approval card and the drawing show: everything the yes is for.
    `rehearsing`: the same plan on the spares (`B2796`). `asking` (`B3040`): the agent the
    card is for, or None for Apollo; the card then holds what the plan lacks and `owner` may
    give (`src/access_asks.py`)."""
    new, steps, checks = fit(plan, whole, opening=owner if asking != "" and not rehearsing else None)
    asks = _asks(plan, steps, checks, owner, asking) if asking != "" and not rehearsing else []
    paths = _to_the_drawing(steps, checks, owner)
    drawing = _drawing_card(plan, steps, whole, owner) if "drawing" in plan else {}
    typed = [s for s in steps if s.get("over") == "cli"]
    if rehearsing and typed:
        raise PlanRefused("Only a plan for a console is rehearsed. This one runs with `change`.")
    consoles = (_console_card(steps, checks, whole, owner, rehearsing) if _over_console(steps) else
                _line_card(typed, steps, whole) if typed else {})
    by_id = {e["id"]: e for e in whole + new}
    rows = []
    logins = list(dict.fromkeys(a["login"]["label"] for a in _acts(steps, checks) if a.get("login")))
    per = len(steps) // len(plan["each"]) if plan.get("each") else len(steps)
    open_ = {at + i for at in range(0, len(steps), per) for i in _held_open(steps[at:at + per])}
    for n, s in enumerate(steps):
        risky = _risky(s)
        rows.append({
            "on": s["entry"]["name"], "id": s["entry"]["id"], "command": say(s), "why": s.get("why", ""), "tag": tag(s),
            "where": _where(s),
            "undo": say(s["undo"]) if s.get("undo") else "",
            "note": (_line_note(s["entry"]["cli"], n in open_) if s.get("over") == "cli" else
                     "Puts itself back if Pantheon can't get in after it." if s["timer"] else
                     "If this cuts Pantheon off from it, it can't be put back from here." if risky else ""),
            "edges": paths.get(n, []),
            "paths": paths.get(n, []) + ([f"“{s['moves']['name']}” is at {s['moves']['to']} after this, and was at {s['moves']['from']}."]
                                         if s.get("moves") else []),
            **({"moves": s["moves"]} if s.get("moves") else {}),
        })
    root = list(dict.fromkeys(a["machine"]["name"] for a in _acts(steps, checks) if a.get("root")))
    says = {I.key_of(a["name"]): _new_says(a) for a in plan["add"]}
    no_way_back = [n for n, s in enumerate(steps, 1) if not s.get("undo")]
    return {
        "kind": "infra_plan", "title": plan["title"], "steps": rows, "logins": logins,
        **({"each": each_names(steps)} if plan.get("each") else {}),
        "adds": [{"name": e["name"], "id": e["id"], "inside": e["inside"], "kind": e["shown_kind"], "port": e["port"],
                  "at": e["at"], "says": says.get(I.key_of(e["name"]), ""),
                  "inside_name": by_id[e["inside"]]["name"] if e["inside"] else ""} for e in new],
        "checks": [c["entry"]["name"] + (f": {say(c)}" + (f" {_where(c)}" if _where(c) else "")
                                         + (f", which must say “{c['expect']}”" if c.get("expect") else "")
                                         if c.get("do") or c.get("request") else
                                         f": {c['say']}, which must say “{c['expect']}”" if c.get("say") else " is up")
                   for c in checks],
        "targets": targets(steps, checks),
        "root": (f"On {' and '.join(f'“{n}”' for n in root)} you let a plan run any command as root, so what you see here is "
                 "the only check." if root else ""),
        "back": "If a step or a check fails, the steps before it are put back." + _no_way(no_way_back),
        "approve_label": "Allow and go" if asks else "Go",
        **({"asks": asks} if asks else {}),
        **drawing,
        **consoles,
        **({"back": _each_back(steps, bool(typed), len(plan["each"]))} if plan.get("each") else {}),
    }


def _asks(plan: Dict[str, Any], steps, checks, owner: Optional[str], agent: Optional[str]) -> List[Dict[str, Any]]:
    from src import access_asks as Q
    try:
        return Q.for_plan(steps, checks, _saves(plan), owner, agent)
    except Q.NotTheirs as e:
        no = PlanRefused(str(e))
        no.who_can = True
        raise no from None


def _no_way(steps: List[int]) -> str:
    return f" Step{'s' if len(steps) > 1 else ''} {', '.join(map(str, steps))} can't be: no way was given." if steps else ""


def _each_back(steps: List[Dict[str, Any]], typed: bool, many: int) -> str:
    """`B2921`. What becomes of a plan with “each” that goes wrong halfway."""
    return ("One after the other, in that order. At the first that fails" + (", or that something no longer answers after," if typed else ",")
            + " what was done on it is put back, the ones before it stay as they are, and the ones after it are not touched."
            + (" Each is saved once its own checks passed." if typed else "")
            + _no_way([n for n, s in enumerate(steps[:len(steps) // many], 1) if not s.get("undo")]))


def _line_note(cli: Dict[str, Any], to_the_end: bool) -> str:
    """What holds a change on one command line, on the card."""
    if cli["timer"]:
        return f"The device puts itself back after {cli['timer']} minutes unless " + (
            "every check passed and Pantheon can still get in." if to_the_end else "Pantheon can still get in.")
    return "If this cuts Pantheon off from it, it stays that way until it restarts." + (f" {cli['no_timer']}" if cli["no_timer"] else "")


def _hangs(typed: List[Dict[str, Any]], steps: List[Dict[str, Any]], whole: List[Dict[str, Any]]) -> List[str]:
    """What the map says hangs on what is typed on, but for what the plan itself changes."""
    from src.console_trials import touches
    ids = {s["entry"]["id"] for s in steps}
    return sorted({t["name"] for s in typed for t in touches({**s["entry"], "console": {}}, whole) if t["id"] not in ids})


def _line_card(typed: List[Dict[str, Any]], steps: List[Dict[str, Any]], whole: List[Dict[str, Any]]) -> Dict[str, Any]:
    """`B2911`. What a card says when steps are typed on a switch or router: what the
    map says hangs on it, and when it is saved there."""
    down = _hangs(typed, steps, whole)
    names = " and ".join(dict.fromkeys(f"“{s['entry']['name']}”" for s in typed))
    return {"console": {"lead": f"Typed on the command line of {names}, line by line as below.", "touches": _named(down), "proof": []},
            "back": "If a step or a check fails, or something that answers now no longer does, the steps before it are put back. "
                    f"It is saved on {names} only once everything passed."}


def _drawing_card(plan, steps, whole: List[Dict[str, Any]], owner: Optional[str]) -> Dict[str, Any]:
    """`B2788`. What a plan for the drawing is for: what is drawn and not so, what
    is left to the person, and what hangs on the things it changes."""
    from src import zones as Z
    from src.agent_tools.hosts_tools import _admin
    from src.console_trials import touches
    admin = _admin(owner)

    def read(db):
        diff = Z.difference(db, owner, I.entries(db, owner, admin=admin), admin=admin)
        return diff, Z.digest(diff, owner, admin=admin)
    diff, digest = _db(read)
    wanted = {z.casefold() for z in plan["drawing"]}
    mine = [d for d in diff if not wanted or d["zone"].casefold() in wanted]
    if not mine:
        raise PlanRefused("Nothing of that is drawn and not in place, so there is nothing to bring to the drawing. `infra zones` says "
                          "what is.")
    changed = {s["entry"]["id"] for s in steps} | {s["moves"]["id"] for s in steps if s.get("moves")}
    hang = sorted({t["name"] for e in whole if e["id"] in changed for t in touches({**e, "console": e.get("console") or {}}, whole)
                   if t["id"] not in changed})
    return {"drawing": {"zones": list(dict.fromkeys(d["zone"] for d in mine)), "says": [d["text"] for d in mine], "digest": digest,
                        "by_hand": plan["by_hand"], "touches": _named(hang)}}


def _to_the_drawing(steps, checks, owner: Optional[str]) -> Dict[int, List[str]]:
    """`B2798`. The plan held to the zones the person drew: what each step opens
    between them, for the card, or `PlanRefused`. A way back may open again what
    its own step closes, and nothing else."""
    from src import networks as N
    from src import zones as Z
    nets = N.declared_networks(owner=owner)
    try:
        out = Z.judge([(s, say(s)) for s in steps], nets, say)
        Z.judge([(c, say(c)) for c in checks if c.get("do")], nets)
    except Z.ZoneRefused as e:
        raise PlanRefused(e.sentence) from None
    return out


def _console_card(steps, checks, whole, owner: Optional[str], rehearsing: bool) -> Dict[str, Any]:
    """What a card says when the steps are typed on consoles, or `PlanRefused`:
    what the map says can go down, and the rehearsal it stands on."""
    from src import console_trials as T
    from src.consoles import ConsoleRefused
    try:
        down = {e["id"]: e["name"] for s in steps for e in T.judge(s["entry"], whole)}
        spares = {s["entry"]["name"]: T.spare_for(s["entry"], whole)["name"] for s in steps} if rehearsing else {}
        proof = None if rehearsing else T.evidence(owner, T.digest(steps, checks, whole))
    except ConsoleRefused as e:
        raise PlanRefused(e.sentence) from None
    down = sorted({n for i, n in down.items() if i not in {s["entry"]["id"] for s in steps}})
    if rehearsing:
        return {"rehearsal": True, "approve_label": "Rehearse",
                "console": {"lead": "A rehearsal. These lines are typed on " + ", ".join(
                    f"“{spare}”, the spare for “{real}”" for real, spare in spares.items()) + ". The real one is only looked at.",
                            "touches": [], "proof": []},
                "back": "At the end it is undone on the spare, and the whole configuration is compared with how it was."}
    return {"console": {"lead": "Typed on a console of the out-of-band network, one of the highest-privilege networks you have.",
                        "touches": down, "proof": proof["said"], "proof_at": proof["at"]},
            "back": "If a line, a check or anything named here fails, every line is taken back over the same console and the "
                    "configuration is compared with how it was, also if Pantheon stops partway. Nothing is saved on the "
                    "device: until a person saves it there, a restart brings the old configuration back."}


# ── what is kept ─────────────────────────────────────────────────────────────

def _db(work: Callable[[Any], Any]) -> Any:
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        return work(db)
    finally:
        db.close()


def _map(db, owner: Optional[str], agent: Optional[str]) -> List[Dict[str, Any]]:
    from src.agent_tools.hosts_tools import _admin
    return I.entries(db, owner, admin=_admin(owner), agent=agent, for_agent=True, login_ids=True)


def _their_map(db, owner: Optional[str]) -> List[Dict[str, Any]]:
    """The map with every login of the person's on it, those they gave to other agents too:
    for a card that asks them for one (`B3043`), and never for a model."""
    from src import vault as V
    held = V.lent.set(frozenset(r.id for r in V._rows(db, V.account(owner))))
    try:
        return _map(db, owner, None)
    finally:
        V.lent.reset(held)


def shown(plan: Dict[str, Any], owner: Optional[str], *, rehearsing: bool = False, agent: Optional[str] = None) -> Dict[str, Any]:
    """The card for `plan`, against `owner`'s map as it is now, for the agent that asks. What
    that one can't do for want of a login the person holds is asked for on it."""
    try:
        return card(plan, _db(lambda db: _map(db, owner, agent)), owner=owner, rehearsing=rehearsing, asking=agent)
    except PlanRefused as no:
        if rehearsing:
            raise
        try:
            return card(plan, _db(lambda db: _their_map(db, owner)), owner=owner, asking=agent)
        except PlanRefused:
            raise no from None      # in the words of what this agent may know


def _keep(plan_id: str, **fields: Any) -> None:
    from core.database import InfraPlan

    def work(db):
        row = db.query(InfraPlan).filter(InfraPlan.id == plan_id).first()
        if row is not None:
            for k, v in fields.items():
                setattr(row, k, json.dumps(v) if k in ("results", "saved", "made") else v)
            db.commit()
    _db(work)


def _begin(owner: Optional[str], session_id: Optional[str], plan: Dict[str, Any], shown: Dict[str, Any]) -> str:
    from core.database import InfraPlan
    plan_id = uuid.uuid4().hex

    def work(db):
        acct = I.account(owner)
        db.add(InfraPlan(id=plan_id, account=acct, session_id=str(session_id or ""), title=plan["title"],
                         plan=json.dumps(plan), card=json.dumps(shown), state="running"))
        old = (db.query(InfraPlan.id).filter(InfraPlan.account == acct)
               .order_by(InfraPlan.created_at.desc(), InfraPlan.id).offset(PLANS_KEPT).all())
        if old:
            db.query(InfraPlan).filter(InfraPlan.id.in_([o[0] for o in old])).delete(synchronize_session=False)
        db.commit()
    _db(work)
    return plan_id


#: Plans this process is running now. A row that says running and is not here
#: was cut off: the chat was stopped, or Pantheon was.
_running: Dict[str, bool] = {}
#: Plans this process gave up waiting for, that are not over (`B3061`), as they were then:
#: one that was written since is carried on, here or by another copy of Pantheon.
_let_go: Dict[str, Any] = {}


def let_go(plan_id: str) -> None:
    from core.database import InfraPlan
    _let_go[plan_id] = _db(lambda db: (lambda r: r.updated_at if r else None)(db.get(InfraPlan, plan_id)))


def _to_undo(row: Dict[str, Any]) -> bool:
    """A step that ran and was not put back: `ran` is one that did what it does
    and still ended badly, because its answer lacked a value to save."""
    return bool(row.get("step")) and bool(row["ok"] or row.get("ran")) and row.get("back") not in ("done", "unknown")


def _now() -> datetime:
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


#: How long a plan says nothing before it is taken to have been cut off, how often
#: one that runs says so however long its step takes (`_said_to_run`), and since when
#: this process could have.
_QUIET = timedelta(minutes=6)
_SAYS_SECONDS = 60.0
_BEGAN = _now()


@contextlib.asynccontextmanager
async def _said_to_run(plan_id: str) -> AsyncIterator[None]:
    """A plan being carried out here, to this process and to every other copy of
    Pantheon on the same database: none of them takes it for one that was cut off."""
    from core.database import InfraPlan

    def say_so(db) -> None:
        db.query(InfraPlan).filter(InfraPlan.id == plan_id).update({"updated_at": _now()}, synchronize_session=False)
        db.commit()

    async def goes_on() -> None:
        while True:
            await sleep_jittered(_SAYS_SECONDS)
            with contextlib.suppress(Exception):        # said again in a minute
                await asyncio.to_thread(_db, say_so)
    _running[plan_id] = True
    _let_go.pop(plan_id, None)
    saying = spawn_tracked(goes_on())
    try:
        yield
    finally:
        _running.pop(plan_id, None)
        saying.cancel()
        await asyncio.wait([saying])


#: What a plan is changing now, `{the machine or address: the plan's title}`.
_busy: Dict[Any, str] = {}


@contextlib.contextmanager
def _alone(steps: List[Dict[str, Any]], title: str) -> Iterator[Optional[str]]:
    """What these steps change, for one plan at a time: the sentence that says which is
    on it, or None. Two at once undo each other's work, whoever made them."""
    on = {("host", s["machine"]["host"]) if s.get("machine") else ("at", s["entry"]["at"], s["entry"]["port"]): s["entry"]["name"] for s in steps}
    taken = next((name for key, name in on.items() if key in _busy), None)
    if taken:
        yield f"Another plan is changing “{taken}” now. One at a time: do this one again when that is done."
        return
    _busy.update(dict.fromkeys(on, title))
    try:
        yield None
    finally:
        for key in on:
            _busy.pop(key, None)


def _live(row: Any) -> bool:
    """Whether a plan is being carried out: here, or by another copy of Pantheon
    on the same database, which writes down every step as it goes."""
    if row.state not in ("running", "undoing") or row.id in _let_go and row.updated_at == _let_go[row.id]:
        return False
    return row.id in _running or (row.updated_at > _BEGAN and row.updated_at > _now() - _QUIET)


def _public(row: Any, jobs: Any = ()) -> Dict[str, Any]:
    """`jobs`: those of its steps that still run on their machines (`B3061`)."""
    results = json.loads(row.results or "[]")
    live, said = _live(row), row.said or ""
    if row.state in ("running", "undoing") and not live and not jobs:      # as `_count_cut` will write it down
        _cut(results, json.loads(row.plan)["steps"], _awaited(json.loads(row.saved or "{}")))
        said = said or CUT_OFF
    # One nobody waits for here, whose job goes on there, is not over: it is taken up again.
    state = "running" if live or jobs and row.state in ("running", "undoing") else "stopped" if row.state in ("running", "undoing") else row.state
    for job in jobs:
        for r in results:
            if r.get("step") == job["step"]:
                r["live"] = job
    return {"id": row.id, "title": row.title, "state": state, "session_id": row.session_id,
            "card": json.loads(row.card or "{}"), "results": results, "said": said,
            "can_put_back": state in ("done", "stopped", "failed") and any((_to_undo(r) or r.get("job")) and r.get("undo") for r in results),
            "at": row.created_at.isoformat() + "Z" if row.created_at else None}


def listing(db, owner: Optional[str], limit: int = 10) -> List[Dict[str, Any]]:
    """The newest plans that ran, newest first."""
    from core.database import InfraPlan
    from src import host_jobs as J
    rows = (db.query(InfraPlan).filter(InfraPlan.account == I.account(owner))
            .order_by(InfraPlan.created_at.desc(), InfraPlan.id).limit(limit).all())
    jobs = J.of_plans(db, [r.id for r in rows])
    return [_public(r, jobs.get(r.id, ())) for r in rows]


def waiting(owner: Optional[str]) -> List[Dict[str, Any]]:
    """The plans that wait for this person's yes, as cards for the drawing: each
    the very card its chat shows, taken when it was made."""
    from src.tool_approvals import tool_approval_store
    out = []
    for p in tool_approval_store.pending_for(owner, "infra"):
        if not p.shown:
            continue
        out.append({"id": p.approval_id, "title": p.shown["title"], "state": "waiting", "session_id": p.session_id,
                    "card": p.shown, "results": [], "said": "", "can_put_back": False, "held": p.held_by_run,
                    "expires_at": p.expires_at})
    return out


_SUDO = re.compile(r"(?:^|[;&|(]\s*)sudo((?:\s+-[a-zA-Z]+)*)\s+([^;&|()<>]+)")


def _sudo_uses(command: str) -> int:
    """How many commands in it are `sudo`, wherever they stand, as a shell reads it."""
    from src.shell_reading import commands_run
    uses = 0
    for run in commands_run(command)[0]:
        first = next((w for w in run.split() if not re.match(r"[A-Za-z_]\w*=", w)), "")
        uses += first.rsplit("/", 1)[-1] == "sudo"
    return uses


def _root_problem(host: Dict[str, Any], act: Dict[str, Any]) -> Optional[str]:
    """A command run as root that this machine would refuse, before anything
    runs: its change account may run as root only the lines its owner listed
    (`host_ssh.elevate_of`), so a plan would stop there halfway."""
    from src import host_ssh as S
    if host.get("backend") not in ("ssh", "tailscale") or act.get("root"):
        return None
    name, command = act["machine"]["name"], act["do"]

    def _same(line: str) -> str:
        first, _, rest = " ".join(line.split()).partition(" ")
        return f"{first.rsplit('/', 1)[-1]} {rest}".strip()
    may = [_same(line) for line in S.elevate_of(host)]
    lines = [line for _, line in _SUDO.findall(command)]
    # One that stands where that doesn't look (a loop, `sh -c`, after a variable) is on no list either.
    lines += [command] * (_sudo_uses(command) > len(lines))
    for line in lines:
        if _same(line) not in may:
            from src.access_asks import _who_can, plain
            return (f"`{plain(line, 80)}` would run as root on “{plain(name)}”, which its owner has not allowed. {_who_can(host)} can: on the "
                    f"Network page, open “{plain(name)}”, press “Set up again”, open “What it may run as root”, tick “Any command, in a plan I "
                    "approve”, and press “This is my machine. Let Apollo in”.")
    return None


# ── running it ───────────────────────────────────────────────────────────────

def known_to(lot: Optional[int], saved: Dict[str, str], names: set) -> Dict[str, str]:
    """What earlier steps saved, as one act may use it. With “each”, that is what this very
    machine gave: the number of a rule on one is another rule on the next."""
    if lot is None:
        return saved
    return {**{k: v for k, v in saved.items() if k not in names}, **{n: saved[f"{lot}:{n}"] for n in names if f"{lot}:{n}" in saved}}


class _Run:
    """One plan being carried out: where from, as whom, and what was learned."""
    plan_id = ""
    access: Any = None                        # what the person gave on the card (`B3040`)
    goes_on = False                           # this stops here, and the plan is not over

    def __init__(self, owner: Optional[str], session_id: Optional[str], agent: Optional[str],
                 station_workspace: Optional[str]):
        self.owner, self.session_id, self.agent, self.station = owner, session_id, agent, station_workspace
        self.admin = False
        self.place: Any = None
        self.saved: Dict[str, str] = {}
        self.secret: List[str] = []           # saved values to keep out of sight
        self.jars: Dict[str, Dict[str, str]] = {}
        self.names: set = set()               # every name a step of the plan saves
        self.pins: Dict[str, Tuple[str, str]] = {}     # entry id -> (vault item id, pinned certificate)
        self.sessions: Dict[str, Dict[str, Any]] = {}  # entry id -> the session opened there (`B2904`)
        self.opened = 0
        self.consoles: Dict[str, Any] = {}    # entry id -> its console (`B2796`)
        self.lines: Dict[str, Any] = {}       # entry id -> its command line (`B2911`)
        self.held: Dict[int, Any] = {}        # step -> its change, while the device's own timer runs (`B2923`)
        self.did: List[Dict[str, Any]] = []   # what each step changed on the spare
        self.at: Dict[str, str] = {}          # host -> the address a step gave it (`B2788`)
        self.past: Dict[int, Any] = {}        # step -> what it answered before Pantheon was restarted (`B3062`)
        self.over: List[str] = []             # jobs that ended, until the plan has it written down
        self.old_gate: Dict[str, Dict[str, Any]] = {}   # what was asked for a job: `old_gate` where its machine keeps none

    def may_be_root(self, host: Dict[str, Any], root: bool) -> Dict[str, Any]:
        return self.access.on(host) if self.access and root else host

    def known(self, act: Dict[str, Any]) -> Dict[str, str]:
        return known_to(act.get("lot"), self.saved, self.names)

    def moved(self, move: Dict[str, Any], to: str) -> None:
        if move.get("host"):
            self.at[move["host"]] = to

    async def ready(self, steps: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> Optional[str]:
        """Everything that could stop it, asked before anything changes; the
        sentence, or None."""
        from src import hosts as H
        from src.agent_tools.hosts_tools import _admin
        from src.agent_tools.network_tools import _refusal
        from src.infra_check import From
        self.admin = await asyncio.to_thread(_admin, self.owner)
        acts = _acts(steps, checks)
        for entry in {a["entry"]["id"]: a["entry"] for a in acts if a.get("request")}.values():
            refused = _refusal(entry["at"])
            if refused:
                return refused
        problem = await self._consoles_problem(acts)
        if problem:
            return problem
        if any(a.get("request") for a in acts) or any(not a.get("do") and not a.get("say") for a in checks):
            self.place = From(self.owner, self.station)
            problem = await self.place.open()
            if problem:
                return problem
        for a in acts:
            if a.get("login"):
                problem = await asyncio.to_thread(self._login_problem, a)
                if problem:
                    return problem
        for name in dict.fromkeys(a["machine"]["host"] for a in acts if a.get("machine")):
            try:
                host = await asyncio.to_thread(H.pick, name, self.owner, admin=self.admin)
            except H.HostError as e:
                return str(e)
            if not await asyncio.to_thread(H.may_change, host, self.owner, admin=self.admin):
                return (f"This account may not change “{name}”. Its owner, holding “Fix hosts”, or an admin does.")
            here = [a for a in acts if a.get("machine") and a["machine"]["host"] == name]
            for a in here:
                problem = await asyncio.to_thread(_root_problem, host, a)
                if problem:
                    return problem
            # The account a plan is root from, and a timer, are there once the
            # host's setup was run again: asked now, not halfway.
            for root in {bool(a.get("root")) for a in here if a.get("timer") or a.get("root")}:
                problem = await H.guard_problem(self.may_be_root(host, root), root=root)
                if problem:
                    return problem
        return None

    async def _consoles_problem(self, acts: List[Dict[str, Any]]) -> Optional[str]:
        """`B2796`, `B2911`. Whether what these acts are typed on may be used now."""
        from src import command_lines as L
        from src import consoles as C
        try:
            for a in acts:
                if not a.get("type") and not a.get("say"):
                    continue
                if a.get("over") == "cli":
                    problem = await asyncio.to_thread(L.may, self.owner) or await asyncio.to_thread(L.way_problem, a["entry"])
                    if problem:
                        return problem
                    self.lines[a["entry"]["id"]] = await asyncio.to_thread(L.load, self.owner, a["entry"]["id"], agent=self.agent, for_agent=True)
                    continue
                refused = await asyncio.to_thread(C.may, self.owner)
                if refused:
                    return refused
                self.consoles[a["entry"]["id"]] = await asyncio.to_thread(
                    C.load, self.owner, a["entry"]["id"], agent=self.agent, for_agent=True)
        except C.ConsoleRefused as e:
            return e.sentence
        return None

    async def _typed(self, act: Dict[str, Any]) -> Dict[str, Any]:
        """A step's lines on its console, or the undo of one, held against how
        the device was before it (`state:<n>`, a digest)."""
        from src import console_trials as T
        from src.consoles import _audit
        c, key = self.consoles[act["entry"]["id"]], f"state:{act.get('n', 0)}"
        who = {"owner": self.owner, "who": "Apollo", "agent": self.agent, "session_id": self.session_id}
        if act.get("back"):
            # How it was is kept before the first line is typed, so without it none was.
            got = (await T.take_back(c, act["type"], self.saved[key], **who) if key in self.saved else
                   {"ok": True, "said": "Nothing had been typed there."})
        else:
            async def first(before: str) -> None:
                self.saved[key] = before
                await asyncio.to_thread(_keep, self.plan_id, saved=_plain(self))
            got = await T.apply(c, act["type"], first=first, did=self.did[act["n"] - 1], **who)
        await asyncio.to_thread(_audit, "console_change", self.owner, act["entry"],
                                {"lines": act["type"], "undo": bool(act.get("back")), "outcome": got["said"][:300],
                                 "approved_by": self.owner or ""}, self.agent)
        return {"ok": got["ok"], "said": _short(got["said"]), "ran": bool(got.get("ran"))}

    async def _lined(self, act: Dict[str, Any]) -> Dict[str, Any]:
        """`B2911`. A step's lines on a command line, or the undo of one."""
        from src import command_lines as L
        from src.consoles import _audit
        n, thing = act.get("n", 0), act["entry"]["id"]
        c, who = self.lines[thing], {"owner": self.owner, "agent": self.agent, "session_id": self.session_id}
        held = self.held.pop(n, None) if act.get("back") else None
        gone = await L.let_go(c, held, act["type"], **who) if held else {"ok": False, "ran": True}
        if gone["ok"] or not gone.get("ran"):
            got = gone
        elif act.get("back"):
            before = self.saved.get(f"state:{n}")
            got = {"ok": True, "said": "Nothing had been typed there."} if before is None else \
                {"ok": True, "said": "It had changed nothing there."} if self.saved.get(f"same:{n}") else \
                await L.take_back(c, act["type"], before, self.saved.get(f"after:{n}", ""), save_it=self.saved.get(f"kept:{thing}") == "yes", **who)
        else:
            async def first(before: str, saved: bool) -> None:
                self.saved[f"state:{n}"] = before
                self.saved.setdefault(f"clean:{thing}", "yes" if saved else "no")
                await asyncio.to_thread(_keep, self.plan_id, saved=_plain(self))
            got = await L.apply(c, act["type"], first=first, undo=(act.get("undo") or {}).get("type"), hold=bool(act.get("hold")), **who)
            if got.get("held"):
                self.held[n] = got["held"]
            if got["ok"]:
                self.saved[f"after:{n}"] = got["after"]
                if not got["ran"]:
                    self.saved[f"same:{n}"] = "yes"
        await asyncio.to_thread(_audit, "line_change", self.owner, act["entry"],
                                {"lines": act["type"], "undo": bool(act.get("back")), "outcome": got["said"][:300], "approved_by": self.owner or ""},
                                self.agent)
        return {"ok": got["ok"], "said": _short(got["said"]), "ran": bool(got.get("ran")), "put_back": bool(got.get("put_back")),
                "unknown": bool(got.get("unknown"))}

    async def let_stay(self, n: int, step: Dict[str, Any]) -> Dict[str, Any]:
        """`B2923`. Every check passed, so the device is told to keep what step `n` typed."""
        from src import command_lines as L
        try:
            return await L.let_stay(self.lines[step["entry"]["id"]], self.held.pop(n), owner=self.owner, agent=self.agent, session_id=self.session_id)
        except Exception as e:  # noqa: BLE001 — as `act`: a plan goes on to its way back
            logger.warning("a change on a command line was not kept", exc_info=True)
            return {"ok": False, "ran": True, "said": f"It broke off here ({type(e).__name__})."}

    async def save_lines(self) -> str:
        """`B2911`. Everything passed: each command line that was changed is saved there,
        and what is said of it."""
        from src import command_lines as L
        said = []
        for thing, clean in [(k[6:], v) for k, v in self.saved.items() if k.startswith("clean:") and f"kept:{k[6:]}" not in self.saved]:
            got = await L.keep_for_good(self.lines[thing], clean == "yes", owner=self.owner, agent=self.agent, session_id=self.session_id)
            if got["ok"]:
                self.saved[f"kept:{thing}"] = "yes"
            said.append(got["said"])
        return "".join(f" {s}" for s in said)

    def _login_problem(self, act: Dict[str, Any]) -> Optional[str]:
        """Finds the vault item behind a login once, by what the map links: the
        agent's view of the map holds a login's name and never its id."""
        from src import vault as V

        def work(db):
            if V.is_locked(db, self.owner):
                return V.LOCKED_SENTENCE
            whole = I.entries(db, self.owner, admin=self.admin, agent=self.agent, for_agent=True, login_ids=True)
            mine = next((e for e in whole if e["id"] == act["entry"]["id"]), None)
            login = (mine or {}).get("login")
            row = V._find(db, V.account(self.owner), login["id"]) if login else None
            if row is None or not V.may_use(row, self.agent):
                return f"The login for “{act['entry']['name']}” may not be used here any more."
            pin = V.pinned(row).get(V.origin_of(mine["url"]), {}) if mine["url"].startswith("https") else {}
            self.pins[act["entry"]["id"]] = (row.id, str(pin.get("sha256") or ""))
            return None
        return _db(work)

    async def _login(self, entry_id: str) -> Tuple[Dict[str, Any], str]:
        from core.database import SessionLocal
        from src import vault as V
        item, pin = self.pins[entry_id]
        db = SessionLocal()
        try:
            return await V.resolve(db, self.owner, item, by="infra", session=self.session_id, agent=self.agent), pin
        except V.VaultRefused as e:
            raise R.RequestRefused(e.sentence) from None
        finally:
            db.close()

    async def act(self, act: Dict[str, Any], *, timer_undo: str = "") -> Dict[str, Any]:
        """Do one thing: `{ok, said, unknown?, ran?, put_back?}`. Never raises:
        what broke here may have run there, so it is said to be unknown."""
        try:
            return await (self._lined(act) if act.get("over") == "cli" else
                          self._typed(act) if act.get("type") else
                          self._command(act, timer_undo) if act.get("do") else self._request(act))
        except Exception as e:  # noqa: BLE001 — a plan goes on to its way back, whatever this was
            logger.warning("an infrastructure step broke off", exc_info=True)
            if act.get("type"):         # half a change on a console is taken back all the same
                return {"ok": False, "ran": True, "said": f"It broke off here ({type(e).__name__})."}
            return {"ok": False, "unknown": True, "said": f"It broke off here ({type(e).__name__}), so what it did is not known."}

    async def _command(self, act: Dict[str, Any], timer_undo: str) -> Dict[str, Any]:
        from src import hosts as H
        written = {**act, "do": timer_undo}
        try:
            command, timer_undo = self._with_saved(act["do"], act), self._with_saved(timer_undo, act)
        except R.RequestRefused as e:
            return {"ok": False, "said": str(e)}
        no = await asyncio.to_thread(self._off_the_drawing, act, command) or (
            await asyncio.to_thread(self._off_the_drawing, written, timer_undo) if timer_undo else None)
        if no:
            return {"ok": False, "said": no}
        try:
            host = await asyncio.to_thread(H.pick, act["machine"]["host"], self.owner, admin=self.admin)
        except H.HostError as e:
            return {"ok": False, "said": str(e)}
        root = bool(act.get("root"))
        host = self.may_be_root(host, root)
        if act["machine"]["host"] in self.at:
            host = H.moved_to(host, self.at[act["machine"]["host"]])
        planned = "back" if act.get("back") else "step"
        name = f"{'back' if act.get('back') else 'job'}:{act['n']}" if act.get("n") and not timer_undo else ""
        job = None
        if name:        # written down first, so whoever stops here can still ask how it ended
            self.saved[name] = secrets.token_hex(16)
            await asyncio.to_thread(_keep, self.plan_id, saved=_plain(self))
            job = {"id": self.saved[name], "owner": self.owner, "agent": self.agent, "session": self.session_id, "plan": self.plan_id,
                   "step": act["n"], "back": bool(act.get("back")), "undo": say(act["undo"]) if act.get("undo") else ""}
            self.old_gate[name] = job
        result = await (H.change_guarded(host, command, timer_undo, root=root, planned=planned,
                                         **({"then": act["lands"]} if act.get("lands") else {})) if timer_undo else
                        H.change(host, command, root=root, planned=planned, job=job))
        return await self.answered(act, host, command, result, name, timer=bool(timer_undo))

    async def answered(self, act: Dict[str, Any], host: Dict[str, Any], command: str, result: Dict[str, Any], name: str = "",
                       timer: bool = False) -> Dict[str, Any]:
        """What a machine answered, audited and as a step says it. A job that may still run
        there (`open`) keeps its `name`, so its end can be asked for."""
        from src import hosts as H
        from src.agent_tools.hosts_tools import _audit
        if name in self.saved and not result.get("open"):
            self.over.append(self.saved.pop(name))
        await asyncio.to_thread(_audit, host, self.owner, self.agent, act.get("n", 0), command, result,
                                plan=self.plan_id, **({"tier": "once" if host.get("lent") else "root"} if act.get("root") else {}))
        code = result.get("exit_code")
        ok = not result.get("error") and code == 0
        out = D.said("\n".join(t for t in ((result.get("output") or "").rstrip(), (result.get("stderr") or "").rstrip()) if t))
        said = (str(result.get("error")) if result.get("error") else f"exit {code}") if not ok else ""
        return {"ok": ok, "said": _short("\n".join(t for t in (said, out) if t) or "done"), "job": bool(result.get("open")), "ran": bool(result.get("ran")),
                # With a timer, what the host neither kept, put back nor refused is not known
                # here, also when it says that its way back failed.
                "put_back": bool(result.get("put_back")), "unknown": bool(result.get("unknown") or result.get("timed_out") or (
                    timer and not result.get("put_back") and H._lost(result))),
                # One of several commands failed: the ones before it did what they do.
                "half": bool(code and str(result.get("error") or f"exit {code}").startswith(f"exit {code}") and _several(command)),
                **({"whole": out} if act.get("expect") else {})}

    async def written(self) -> None:
        """The plan has it on its row: nobody has to be told of these ends again."""
        from src import host_jobs as J
        while self.over:
            await asyncio.to_thread(J.settle, self.over.pop())

    def _with_saved(self, command: str, act: Dict[str, Any]) -> str:
        """A command with what earlier steps saved in place of `{name}`: a plain
        id only, so nothing a service answered can add to the command, and never
        a value to keep out of sight. Any other braces are the command's own."""
        known = self.known(act)
        for name in self.names | set(known):
            if f"{{{name}}}" in command:
                value = known.get(name)
                if value is None:
                    raise R.RequestRefused(f"Nothing is known for {{{name}}}: it was not kept, or no step got that far.")
                if value in self.secret or not R.PLAIN.match(value):
                    raise R.RequestRefused(f"What came back for “{name}” is not a plain id, so it was not put in a "
                                           "command.")
                command = command.replace(f"{{{name}}}", value)
        return command

    def _off_the_drawing(self, act: Dict[str, Any], filled: str) -> Optional[str]:
        """`B2798`. The card held this step to the zones as it was written; with what
        came back in place of a `{name}` it may reach further. Why it does not run,
        or None."""
        from src import networks as N
        from src import zones as Z
        written = say(act)
        if filled == written:
            return None
        nets, act = N.declared_networks(owner=self.owner), {**act, "undo": None}
        try:
            Z.judge([(act, written)], nets)
        except Z.ZoneRefused:
            return None         # a way back that opens again what its own step closed, as the card said
        try:
            Z.judge([(act, filled)], nets)
        except Z.ZoneRefused as e:
            return e.sentence.replace("Step 1", "With what came back filled in, this step", 1)
        return None

    async def _signed(self, entry: Dict[str, Any], req: Dict[str, Any], login: Optional[Dict[str, Any]],
                      pin: str, saved: Optional[Dict[str, str]] = None) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """The request, and the login, with the sign-in this maker wants where it says
        none itself (`src/infra_gear.py`, `B2904`): a header for a key, or a session
        opened once and ended with the run."""
        from src import infra_gear as G
        req = await asyncio.to_thread(G.dressed, entry, req)
        how = await asyncio.to_thread(G.sign_in, entry) if login and not R.explicit(req, self.saved if saved is None else saved) else None
        if how is None:
            return req, login
        name, sign = how
        is_key = login.get("kind") == "key"
        carry = sign.key if is_key else sign.login
        carry = carry(login) if callable(carry) else carry
        if carry and "{basic}" in str(carry):       # a key in two halves, sent as a name and a password
            return req, {**login, "kind": "login"}
        if carry is None and sign.first and (not is_key or "{user}" not in str(sign.first)):
            session = self.sessions.get(entry["id"]) or await self._open(entry, name, sign, login, pin, req)
            carry = self._carrying(session, writes=req["method"] not in R.READS)
            if session["open"]:
                login = None
        return ({**req, "headers": {**carry, **(req.get("headers") or {})}} if carry else req), login

    @staticmethod
    def _carrying(session: Dict[str, Any], *, writes: bool) -> Dict[str, str]:
        sign = session["sign"]
        if session["open"]:
            return {}
        return {h: R._SLOT.sub(lambda m: "{" + session["slots"][m.group(1)] + "}", v)
                for h, v in {**sign.then, **(sign.writes if writes else {})}.items()}

    async def _open(self, entry: Dict[str, Any], name: str, sign: Any, login: Dict[str, Any], pin: str,
                    req: Dict[str, Any]) -> Dict[str, Any]:
        """One session with one thing, for as long as this run: what opens it is fixed in
        `infra_gear.SIGN_INS`, and what it gives is kept out of sight."""
        from src import infra_gear as G
        user = login.get("username") or ""
        who = {**login, "username": f"{user}@pam" if sign.pam and user and "@" not in user else user}
        first = G.dressed(entry, R.parse(sign.first(req) if callable(sign.first) else sign.first))
        got = await R.send(self.place, entry, first, login=who, pin=pin, hidden=self.secret, cookies={})
        self.secret += [h for h in got["hidden"] if h not in self.secret]
        no = None if not got["ok"] else G.failed_inside(got["body"])
        if not got["ok"] or no:
            from src.vault import scrub
            raise R.RequestRefused(f"“{entry['name']}” did not take the login “{login.get('label') or name}”: "
                                   + scrub(no or f"HTTP {got['status']} {got['text'][:200]}", self.secret))
        self.jars.setdefault(entry["id"], {}).update(got["cookies"])
        session = {"slots": {}, "entry": entry, "sign": sign, "pin": pin, "open": False}
        self.opened += 1
        for word, path in sign.keep.items():
            try:
                value = got["heads"].get(path[7:].lower(), "") if path.startswith("header:") else R.dig(got["body"], path)
            except R.RequestRefused:
                value = ""
            if not value:
                if sign.open_door and '"valid":true' in got["body"].replace(" ", ""):
                    session["open"] = True      # it has no password set, and says so
                    break
                raise R.RequestRefused(f"“{entry['name']}” took the login and gave no session, so nothing more was asked of it.")
            slot = f"session_{self.opened}_{word}"
            self.saved[slot], session["slots"][word] = value, slot
            self.secret.append(value)
        self.sessions[entry["id"]] = session
        return session

    async def close(self) -> None:
        """End every session this run opened. One that does not end runs out by itself."""
        while self.sessions:
            _, s = self.sessions.popitem()
            if not s["sign"].last or s["open"]:
                continue
            try:
                from src import infra_gear as G
                req = G.dressed(s["entry"], R.parse(s["sign"].last))
                req["headers"] = {**(req.get("headers") or {}), **self._carrying(s, writes=True)}
                await R.send(self.place, s["entry"], req, pin=s["pin"], saved=self.saved, hidden=self.secret, cookies=self.jars.get(s["entry"]["id"]))
            except Exception:  # noqa: BLE001 — the work is done; the session ends on its own
                logger.debug("a session was not ended", exc_info=True)

    async def _request(self, act: Dict[str, Any]) -> Dict[str, Any]:
        from src.events import record_access_audit
        entry, req = act["entry"], act["request"]
        jar = self.jars.setdefault(entry["id"], {})
        got: Dict[str, Any] = {}
        try:
            no = await asyncio.to_thread(self._off_the_drawing, act, R.words(R._fill(req, self.known(act))))
            if no:
                raise R.RequestRefused(no)
            login, pin = await self._login(entry["id"]) if act.get("login") else (None, "")
            req, login = await self._signed(entry, req, login, pin, self.known(act))
            got = await R.send(self.place, entry, req, login=login, pin=pin, saved=self.known(act), hidden=self.secret,
                               cookies=jar)
            jar.update(got["cookies"])
            self.secret += [h for h in got["hidden"] if h not in self.secret]
            if got["ok"] and act.get("look") is None and req["method"] not in R.READS:
                from src import infra_gear as G
                no = G.failed_inside(got["body"])
                if no:      # it answered 200 and says inside that it did not do it
                    got = {**got, "ok": False, "text": f"it says it failed: {R.shown(no, self.secret)}"}
            saved = {}
            if got["ok"]:
                for name, path in (req.get("save") or {}).items():
                    value = R.dig(got["body"], path)
                    self.saved[name if act.get("lot") is None else f"{act['lot']}:{name}"] = value
                    if R.is_secret(name, path, value) or any(h in value for h in self.secret):
                        self.secret.append(value)
                    else:
                        saved[name] = value
            status = f"HTTP {got['status']}" if got["status"] else ""
            more = f", sent on to {got['location']}, which was not followed" if got["location"] and not got["ok"] else ""
            from src.vault import scrub
            said = got["text"]
            if act.get("look") is not None and got["ok"]:
                said = R.answered(got["body"], self.secret, find=act["look"], path=req["path"])
            whole = scrub(f"{status} {R.shown(got['body'], self.secret, limit=R.ANSWER_MAX)}", self.secret) if act.get("expect") else ""
            result = {"ok": got["ok"], **({"whole": whole} if whole else {}), "said": _short(scrub(f"{status}{more} {said}".strip(), self.secret), R.SHOWN_MAX + 400 if act.get("look") is not None else SAID_MAX),
                      "unknown": got["unknown"], "saved": saved}
        except R.RequestRefused as e:
            # A value that was not in the answer comes after the request ran, so
            # that step is one to put back.
            result = {"ok": False, "said": f"It ran. {e}" if got.get("ok") else str(e), "ran": bool(got.get("ok"))}
        await asyncio.to_thread(
            record_access_audit, "infra_request", actor=self.owner or "", actor_id=str(self.agent or ""),
            subject="infra", subject_id=entry["id"],
            detail={"name": entry["name"], "to": entry["url"], "request": f"{req['method']} {req['path']}"[:300],
                    "login": (act.get("login") or {}).get("label") or "", "answered": got.get("status"),
                    "approved_by": self.owner or "", "error": "" if result["ok"] else result["said"][:300]})
        return result

    async def check(self, c: Dict[str, Any]) -> Dict[str, Any]:
        """One proof: the thing is up, or the command or page says so."""
        from src.infra_check import _one
        if c.get("over") == "cli":
            from src import command_lines as L
            return await L.saw(self.lines[c["entry"]["id"]], c["say"], c["expect"], owner=self.owner, agent=self.agent, session_id=self.session_id)
        if c.get("say"):
            from src import console_trials as T
            return await T.saw(self.consoles[c["entry"]["id"]], c["say"], c["expect"], owner=self.owner, who="Apollo",
                               agent=self.agent, session_id=self.session_id)
        if not c.get("do") and not c.get("request"):
            got = await _one(self.place, {**c["entry"], "address": c["entry"]["at"]})
            return {"ok": got["state"] == "up", "said": _short(got["said"])}
        got = await self.act(c)
        if got["ok"] and c.get("expect") and not R.holds(got.get("whole") or got["said"], c["expect"]):
            return {"ok": False, "said": _short(f"It does not say “{c['expect']}”: {got['said']}")}
        return got


def _short(text: str, most: int = SAID_MAX) -> str:
    text = str(text)
    return text if len(text) <= most else text[:most] + f"… ({len(text) - most} more characters)"



async def still_as_seen(plan: Dict[str, Any], steps, checks, whole, owner: Optional[str], seen: Any, paths: Any,
                        drawing: str, access: Any = None) -> Tuple[Optional[str], Optional[List[str]]]:
    """Why the plan is not what the yes was for any more, or None; and the zones it draws."""
    problem = _moved(seen, _acts(steps, checks), access)
    # The drawing may have changed since the card, and what a step opens with it.
    opens = await asyncio.to_thread(_to_the_drawing, steps, checks, owner)
    if problem:
        return problem, None
    if [opens.get(n, []) for n in range(len(steps))] != paths:
        return "What this opens or closes between your zones is not what you saw. Ask for the plan again and look at it.", None
    if "drawing" not in plan:
        return None, None
    now = await asyncio.to_thread(_drawing_card, plan, steps, whole, owner)
    if now["drawing"]["digest"] != drawing:
        return "The drawing is another one than when you saw this plan. Ask for the plan again and look at it.", None
    return None, now["drawing"]["zones"]


async def carry_out(plan: Dict[str, Any], *, owner: Optional[str], seen: Any, session_id: Optional[str] = None,
                    agent: Optional[str] = None, station_workspace: Optional[str] = None, drawing: str = "",
                    paths: Any = None, access: Any = None) -> Dict[str, Any]:
    """Run an approved plan. `{ok, text, plan}`; `text` is what the model reads.
    `seen` is the card's `targets`: what the yes was for, `drawing` the drawing it
    was for, `paths` what each step does to the zones (`edges`) and `access` what the
    person gave with it, taken back when this ends (`src/access_asks.py`)."""
    from src import access_asks as Q
    run = _Run(owner, session_id, agent, station_workspace)
    if access:
        run.access, run.saved[LENT] = access, Q.written(access)
    async with lending(run):
        return await _carry_out(run, plan, seen, drawing, paths)


#: Under this a plan keeps what a person gave it (`access_asks.written`) for as long as it runs.
LENT = "lent:"


@contextlib.asynccontextmanager
async def lending(run: _Run) -> AsyncIterator[None]:
    """What `run` does inside, it does with what the person gave for it. After it that goes
    back, but where the plan is not over: a job of it goes on, and it is taken up again (`B3062`)."""
    from src import vault as V
    held = V.lent.set(run.access.logins if run.access else frozenset())
    try:
        yield
    finally:
        V.lent.reset(held)
        if run.access and not run.goes_on:
            await asyncio.shield(spawn_tracked(_goes_back(run.access, run.plan_id, run.at)))


async def _goes_back(access: Any, plan_id: str, at: Optional[Dict[str, str]] = None) -> None:
    from core.database import InfraPlan
    from src import access_asks as Q

    def forget(db) -> None:
        row = db.get(InfraPlan, plan_id) if plan_id else None
        saved = json.loads(row.saved or "{}") if row else {}
        if saved.pop(LENT, None) is not None:
            db.query(InfraPlan).filter(InfraPlan.id == plan_id).update({"saved": json.dumps(saved), "updated_at": InfraPlan.updated_at}, synchronize_session=False)
            db.commit()
    await Q.over(access, at=at)
    await asyncio.to_thread(_db, forget)


def as_lent(steps: List[Dict[str, Any]], checks: List[Dict[str, Any]], access: Any) -> None:
    _as_lent(_acts(steps, checks), access)


def _as_lent(acts: List[Dict[str, Any]], access: Any) -> None:
    """What a person let act as root for this plan does so: the steps that say it."""
    for a in acts:
        if access and a.get("machine") and access.root(a["machine"]["host"]) and _ROOT.search(a["do"]):
            a["root"] = True


async def _carry_out(run: _Run, plan: Dict[str, Any], seen: Any, drawing: str, paths: Any) -> Dict[str, Any]:
    owner, session_id, agent, access = run.owner, run.session_id, run.agent, run.access
    whole = await asyncio.to_thread(_db, lambda db: _map(db, owner, agent))
    _, steps, checks = fit(plan, whole)
    as_lent(steps, checks, access)
    run.names = _saves(plan)
    problem, zones = await still_as_seen(plan, steps, checks, whole, owner, seen, paths, drawing, access)
    if agent and _moved(seen, _acts(steps, checks), access):
        _, theirs, looks = fit(plan, await asyncio.to_thread(_db, lambda db: _map(db, owner, None)))
        if _moved(seen, _acts(theirs, looks), access) is None:
            problem = ("The person let other agents use a login this plan signs in with, and not this one. They change that "
                       "on the login, in Settings → Vault.")
    if not problem and on_consoles(plan):
        shown_now = await asyncio.to_thread(card, plan, whole, owner=owner)       # rehearsed, and still what it was
        if _over_console(steps):
            problem = await _somebody_there(owner, session_id)
            run.did = await asyncio.to_thread(_tested, owner, steps, checks, whole)
        checks = checks + (await _before_each(run, steps, whole, checks) if plan.get("each") else
                           await _before(run, shown_now["console"]["touches"], whole, checks))
    else:
        shown_now = None
    problem = problem or await run.ready(steps, checks)
    if problem:
        return {"ok": False, "text": f"Nothing was changed. {problem}", "plan": None}
    from src.consoles import kept_for
    with kept_for([*run.consoles.values(), *run.lines.values()], "Apollo") as taken, _alone(steps, plan["title"]) as busy:
        taken = taken or busy
        if taken:
            return {"ok": False, "text": f"Nothing was changed. {taken}", "plan": None}
        plan_id = await asyncio.to_thread(_begin, owner, session_id, plan, shown_now or card(plan, whole, owner=owner))
        async with _said_to_run(plan_id):
            return await _carried(run, plan, steps, checks, plan_id, zones)


async def _carried(run: _Run, plan, steps, checks, plan_id: str, zones: Optional[List[str]],
                   results: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """`results`: what its steps answered before Pantheon was restarted (`B3062`)."""
    run.plan_id, results = plan_id, [] if results is None else results
    try:
        return await _carry(run, plan, steps, checks, plan_id, results, zones)
    except asyncio.CancelledError:
        if on_consoles(plan):
            await asyncio.shield(asyncio.create_task(_called_off(run, steps, results, plan_id)))
            raise
        from src import host_jobs as J
        if J.leaving() and any(k.startswith(("job:", "back:")) and not run.old_gate.get(k, {}).get("old_gate") for k in run.saved):
            run.goes_on = True
            raise           # Pantheon is being restarted, and nobody stopped the plan: it is taken up again (`B3062`)
        # The person pressed Stop, or the chat went away. What ran stays as it
        # is, and is written down, so it can be put back by hand or by a press.
        goes_on = _stopped_here(run, steps, results)
        await asyncio.shield(asyncio.to_thread(_keep, plan_id, state="stopped", results=results,
                                               saved=_plain(run), said="Stopped partway. Nothing was put back." + goes_on))
        raise
    except Exception:
        await asyncio.to_thread(_keep, plan_id, state="stopped", results=results, saved=_plain(run),
                                said="Pantheon broke off partway. Nothing was put back.")
        raise
    finally:
        await run.close()


def _stopped_here(run: _Run, steps, results: List[Dict[str, Any]]) -> str:
    """The step a plan was on when it was stopped, as what it is now: over there it may have
    been done, and a long job goes on by itself. What to say of that."""
    said = ""
    for row in results:
        if row.get("state") != "running":
            continue
        if not row.get("step"):
            row.update(state="failed", said="It was stopped here.")
        elif f"job:{row['step']}" in run.saved and not run.old_gate.get(f"job:{row['step']}", {}).get("old_gate"):
            row.update(state="unknown", job=True, said="It goes on there by itself until it ends. Stopping here did not stop it.",
                       **({"undo": say(steps[row["step"] - 1]["undo"])} if steps[row["step"] - 1].get("undo") else {}))
            said = f" Step {row['step']} goes on by itself on “{row['on']}” until it ends."
        else:
            run.saved.pop(f"job:{row['step']}", None)       # a machine that keeps no jobs can't be asked for its end
            row.update(state="unknown", said="It was stopped here, so what it did is not known.")
    for row in results:
        if row.get("back") == "running" and (f"back:{row['step']}" not in run.saved or run.old_gate.get(f"back:{row['step']}", {}).get("old_gate")):
            row["back"] = "unknown"
    return said


def _finished(saved: Dict[str, str]) -> set:
    """`B2921`. The machines of a plan with “each” that were done, checked and saved."""
    return {int(k[4:]) for k in saved if k.startswith("lot:")}


def _open_rows(steps, results: List[Dict[str, Any]], saved: Dict[str, str]) -> List[Dict[str, Any]]:
    """What a plan that was cut off is taken back of: not what was finished before."""
    done = _finished(saved)
    return [r for r in results if not r.get("step") or steps[r["step"] - 1].get("lot") not in done]


async def _called_off(run: _Run, steps, results, plan_id: str) -> None:
    """A stop in the middle of typing on a console: what was typed is taken back
    (`B2796`), since half of it is a state nobody rehearsed."""
    _cut([r for r in results if r.get("step") and not steps[r["step"] - 1].get("type")], steps)
    for row in results:
        if row.get("step") and row.get("state") == "running":
            row.update(state="failed", ran=True, said="It was stopped here.", undo=say(steps[row["step"] - 1]["undo"]))
        elif row.get("state") == "running":
            row.update(state="failed", said="It was stopped here.")

    async def note(**more):
        await asyncio.to_thread(_keep, plan_id, results=results, saved=_plain(run), **more)
        await run.written()
    stuck, left = await _undo(run, steps, _open_rows(steps, results, run.saved), note)
    await note(state=_after(stuck, run.saved), said=f"Stopped partway. {left}{_stay(steps, run.saved)}")


def _after(stuck: bool, saved: Dict[str, str]) -> str:
    return "failed" if stuck else "stopped" if _finished(saved) else "put_back"


def _stay(steps, saved: Dict[str, str]) -> str:
    done = _finished(saved)
    names = list(dict.fromkeys(s["entry"]["name"] for s in steps if s.get("lot") in done))
    return f" Done and checked before it, and left as they are: {', '.join(names)}." if names else ""


def _tested(owner: Optional[str], steps, checks, whole) -> List[Dict[str, Any]]:
    """What the rehearsal this plan stands on changed, step by step."""
    from src import console_trials as T
    from src.consoles import ConsoleRefused
    try:
        return T.evidence(owner, T.digest(steps, checks, whole))["did"]
    except ConsoleRefused as e:
        raise PlanRefused(e.sentence) from None


async def _somebody_there(owner: Optional[str], session_id: Optional[str]) -> Optional[str]:
    from src.consoles import NOBODY, person_is_there
    return None if await asyncio.to_thread(person_is_there, owner, session_id) else NOBODY


async def _before(run: _Run, names: List[str], whole: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """`B2796`. Of what a console change can take down, what answers now: each is
    one more thing that must answer after it."""
    from src.infra_check import AT_ONCE, From, _one
    there = [e for e in whole if e["name"] in names and e["port"] and e["at"] and not e.get("console") and not e.get("cli")
             and not (e.get("network") or {}).get("closed")
             and not any(c["entry"]["id"] == e["id"] for c in checks)][:TOUCHES_MAX]
    if not there:
        return []
    place = From(run.owner, run.station)
    if await place.open():
        return []       # nothing can be asked from here now; the plan's own checks still are
    gate = asyncio.Semaphore(AT_ONCE)

    async def look(e: Dict[str, Any]) -> Dict[str, Any]:
        async with gate:
            return await _one(place, {**e, "address": e["at"]})
    got = await asyncio.gather(*(look(e) for e in there), return_exceptions=True)
    return [{"on": e["name"], "entry": e} for e, g in zip(there, got) if isinstance(g, dict) and g.get("state") == "up"]


async def _before_each(run: _Run, steps: List[Dict[str, Any]], whole: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """`_before` for “each”: what hangs on one of them must answer once that one is done."""
    more = []
    for lot in range(steps[-1]["lot"] + 1):
        mine = [s for s in steps if s["lot"] == lot]
        names = _hangs([s for s in mine if s.get("over") == "cli"], mine, whole)
        more += [{**c, "lot": lot} for c in await _before(run, names, whole, [c for c in checks if c["lot"] == lot])]
    return more


def _saves(plan: Dict[str, Any]) -> set:
    return {name for s in plan["steps"] for name in ((s.get("request") or {}).get("save") or {})}


async def _carry(run: _Run, plan, steps, checks, plan_id: str, results: List[Dict[str, Any]], zones: Optional[List[str]] = None) -> Dict[str, Any]:
    async def note(**more):
        await asyncio.to_thread(_keep, plan_id, results=results, saved=_plain(run), **more)
        await run.written()

    if plan.get("each"):
        return await _carry_each(run, plan, steps, checks, plan_id, results, note)
    failed = await _one_go(run, list(enumerate(steps, 1)), checks, results, note)
    if _still_there(results):
        return await _not_over(run, plan, plan_id, results, note)
    if failed:
        stuck, left = await _undo(run, steps, results, note)
        state = "failed" if stuck else "put_back"
        said = f"{failed} {left}"
        await note(state=state, said=said)
        return {"ok": False, "text": _text(plan, results, said), "plan": plan_id}
    made = await asyncio.to_thread(_put_on_map, run, plan)
    made += await asyncio.to_thread(_moved_on_map, run, steps)
    said = "Every step ran" + (" and every check passed." if checks else ". Nothing was checked, so look before saying it works.")
    said += await run.save_lines()
    if _over_console(steps):
        said += " It is not saved on the device: tell the person to look, and to save it on its console when they are happy."
    if "drawing" in plan:
        said += await _in_place(run, plan, zones or [])
    await note(state="done", said=said, made=[m["change"] for m in made if m.get("change")])
    return {"ok": True, "text": _text(plan, results, said + "".join(f" {m['said']}" for m in made)), "plan": plan_id}


def _still_there(results: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """`B3061`. The step whose machine stopped answering while its job runs: it goes on there."""
    return next((r for r in results if r.get("job")), None)


async def _not_over(run: _Run, plan: Dict[str, Any], plan_id: str, results: List[Dict[str, Any]], note: Any) -> Dict[str, Any]:
    """Whoever asked for the plan is not kept any longer, and the plan is not over: nothing is
    put back under a job that may still run, and the rest comes once its end is known
    (`infra_resume.take_up`)."""
    row, run.goes_on = _still_there(results) or {}, True
    row.update(state="running")
    said = (f"Step {row.get('step')} is not over: {str(row.get('said') or '').splitlines()[0]} The plan goes on by itself once “{row.get('on')}” "
            "answers, and the person is told how it ended.")
    await note(said=said)
    await asyncio.to_thread(let_go, plan_id)
    return {"ok": False, "text": _text(plan, results, said), "plan": plan_id}


async def _carry_each(run: _Run, plan, steps, checks, plan_id: str, results: List[Dict[str, Any]], note: Any) -> Dict[str, Any]:
    """`B2921`. One machine at a time. One that passed its checks is done, whatever
    becomes of the next; the first that fails is put back, and nothing goes on to the rest."""
    names, failed, said, before_it = each_names(steps), "", "", _finished(run.saved)
    for lot, name in enumerate(names):
        if lot in before_it:
            continue        # done and checked before Pantheon was restarted
        mine = [r for r in results if (steps[r["step"] - 1].get("lot") if r.get("step") else r.get("lot")) == lot]

        async def on_it(**more):
            results[len(results) - on_it.had:] = mine
            on_it.had = len(mine)
            await note(**more)
        on_it.had = len(mine)
        failed = await _one_go(run, [(n, s) for n, s in enumerate(steps, 1) if s["lot"] == lot], [c for c in checks if c["lot"] == lot], mine, on_it)
        if _still_there(mine):
            return await _not_over(run, plan, plan_id, results, on_it)
        if failed:
            stuck, left = await _undo(run, steps, mine, on_it)
            before, after = names[:lot], names[lot + 1:]
            said = (f"It stopped at “{name}”, {lot + 1} of {len(names)}. {failed} {left}"
                    + (f" Done and checked before it: {', '.join(before)}." if before else " Nothing else had been touched.")
                    + (f" Not touched: {', '.join(after)}." if after else ""))
            state = "failed" if stuck else "stopped" if before else "put_back"
            await on_it(state=state, said=said)
            return {"ok": False, "text": _text(plan, results, said), "plan": plan_id}
        kept = await run.save_lines()       # what this one's checks proved is saved before the next is begun
        said += kept
        run.saved[f"lot:{lot}"] = "done"
        await on_it()
    said = f"All {len(names)} are done, and each was checked before the next." + said
    await note(state="done", said=said)
    return {"ok": True, "text": _text(plan, results, said), "plan": plan_id}


def _held_open(steps: List[Dict[str, Any]]) -> set:
    """`B2923`. The steps whose device keeps its own timer until the checks passed, by their place:
    the last ones typed on a command line, each on another device. A device has one timer, and what
    another kind of step takes can't be told, so those before them are kept as soon as Pantheon gets in
    again. Three at most: more of them, and the first one's timer could end before the last was typed."""
    out, seen = set(), set()
    for i in range(len(steps) - 1, -1, -1):
        s = steps[i]
        if s.get("over") != "cli" or s["entry"]["id"] in seen or len(seen) == 3:
            break
        seen.add(s["entry"]["id"])
        out.add(i)
    return out


async def _kept_now(run: _Run, steps: List[Tuple[int, Dict[str, Any]]], results: List[Dict[str, Any]], note: Any) -> str:
    """`B2923`. Every check passed: each device that still holds its timer keeps the change. What
    was not kept, or ""."""
    for n, s in steps:
        if n not in run.held:
            continue
        got = await run.let_stay(n, s)
        if got["ok"]:
            continue
        row = next(r for r in results if r.get("step") == n)
        row.update(ok=False, ran=bool(got.get("ran")), said=_short(got["said"]), state="put_back" if got.get("put_back") else "unknown" if got.get("unknown") else "failed")
        await note()
        return f"Every check passed, and what step {n} typed did not stay on “{s['entry']['name']}”."
    return ""


async def _one_go(run: _Run, steps: List[Tuple[int, Dict[str, Any]]], checks, results: List[Dict[str, Any]], note: Any) -> str:
    """Steps in order, then checks, to the first that fails: what failed, or ""."""
    failed, open_ = "", {steps[i][0] for i in _held_open([s for _, s in steps])}
    for n, s in steps:
        was = run.past.pop(n, None)         # `B3062`: a step from before Pantheon was restarted is never done again
        row = next((r for r in results if r.get("step") == n), None) if was else None
        if row and row["state"] == "done":
            continue
        if row is None:
            row = {"step": n, "on": s["entry"]["name"], "what": say(s), "state": "running", "ok": False}
            results.append(row)
        await note()
        got = was or await run.act({**s, "n": n, "hold": n in open_, **({"lands": s["moves"]["to"]} if (s.get("moves") or {}).get("itself") else {})},
                            timer_undo=s["undo"]["do"] if s["timer"] else "")
        if got["ok"] and s.get("moves"):
            run.moved(s["moves"], s["moves"]["to"])
        row.update({k: v for k, v in got.items() if v not in (False, {}, None) or k == "ok"})
        row["state"] = "done" if got["ok"] else "put_back" if got.get("put_back") else "unknown" if got.get("unknown") else "failed"
        if _to_undo(row) and s.get("undo"):
            row["undo"] = say(s["undo"])
        await note()
        if not got["ok"]:
            failed = f"Step {n} failed" + (": what it did there is not known" if row["state"] == "unknown" else "") + "."
            break
    if not failed:
        for c in checks:
            row = {"check": c["entry"]["name"], "what": say(c) if c.get("do") or c.get("request") or c.get("say") else "is it up",
                   "state": "running", "ok": False, **({"lot": c["lot"]} if "lot" in c else {})}
            results.append(row)
            await note()
            got = await run.check(c)
            row.update(ok=got["ok"], said=got["said"], state="done" if got["ok"] else "failed")
            await note()
            if not got["ok"]:
                failed = f"The check on “{c['entry']['name']}” failed."
                break
    return failed or await _kept_now(run, steps, results, note)


def _plain(run: _Run) -> Dict[str, str]:
    return {k: v for k, v in run.saved.items() if v not in run.secret}


async def _undo(run: _Run, steps, results, note) -> Tuple[bool, str]:
    """Put back what was done, last first: whether an undo failed, and how it
    stands now in a sentence."""
    from src import infra_gear as G
    stuck, without, back = [], [], 0
    again: Dict[str, Dict[str, Any]] = {}       # what makes the undo live, once all of it is written down
    unknown = [str(r["step"]) for r in results if r.get("step") and r.get("state") == "unknown"]
    half = [str(r["step"]) for r in results if r.get("step") and r.get("half") and r.get("state") == "failed"]
    cut = [str(r["step"]) for r in results if r.get("step") and r.get("back") == "unknown"]
    alone = any(r.get("step") and r.get("state") == "put_back" for r in results)
    for row in reversed([r for r in results if _to_undo(r)]):
        s = steps[row["step"] - 1]
        if s.get("undo"):       # written down first: cut off here, it may be done already, and is not done twice
            row["back"] = "running"
            await note()
        if G.makes_live(s["entry"], s.get("request")):
            again[s["entry"]["id"] + s["request"]["path"]] = {**s, "n": row["step"], "back": True}
        if not s.get("undo"):
            if not G.makes_live(s["entry"], s.get("request")):
                without.append(str(row["step"]))
            continue
        move = s.get("moves") or {}
        got = await run.act({**s["undo"], "n": row["step"], "back": True, "lot": s.get("lot"), **({"lands": move["from"]} if move.get("itself") else {})},
                            timer_undo=s["do"] if move.get("itself") else "")
        if got["ok"] and move:
            run.moved(move, move["from"])
        row["back"] = "done" if got["ok"] else "running" if got.get("job") else "failed"
        row["back_said"] = got["said"]
        back += got["ok"]
        if not got["ok"]:
            stuck.append(f"step {row['step']} ({got['said'][:200]})")
        await note()
    for s in again.values() if back else ():
        got = await run.act({k: v for k, v in s.items() if k != "undo"})
        if not got["ok"]:
            stuck.append(f"it is written down on “{s['entry']['name']}” and not live yet ({got['said'][:200]})")
    said = "What was done was put back." if back else "" if stuck or without or unknown or half or cut else \
        "The machine put its own step back, and nothing else needed it." if alone else "Nothing needed putting back."
    if without:
        said += (f" Step{'s' if len(without) > 1 else ''} {', '.join(sorted(without, key=int))} ran and "
                 f"{'have' if len(without) > 1 else 'has'} no way back in the plan.")
    if stuck:
        said += f" Still changed, because putting it back failed: {'; '.join(stuck)}."
    if unknown:
        said += f" Step {', '.join(unknown)} may have changed something and was not put back, so look at it there."
    if half:
        said += (f" Step {', '.join(half)} is several commands and one of them failed: what the ones before it did is still there. It is not "
                 "undone by itself, because its undo could take away what was there before, so look at it there.")
    if cut:
        said += f" Pantheon was stopped while it put step {', '.join(cut)} back, so whether that is done is not known. Look at it there."
    return bool(stuck or unknown or half or cut), said.strip()


def _put_on_map(run: _Run, plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The new things, on the map as the card said they would be."""
    out = []

    def work(db):
        for a in plan["add"]:
            whole = I.entries(db, run.owner)
            if any(I.key_of(e["name"]) == I.key_of(a["name"]) for e in whole):
                continue
            inside = I.pick(whole, a.get("inside"))
            a = {**a, "inside": inside["name"]} if inside else a
            try:
                _, change = I.add(db, run.owner, a, by="apollo", via="plan", session_id=run.session_id)
                out.append({"change": change, "said": f"“{a['name']}” is on the map."})
            except I.InfraRefused as e:
                db.rollback()
                out.append({"said": f"“{a['name']}” was not put on the map: {e.sentence}"})
    _db(work)
    return out


def _moved_on_map(run: _Run, steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """What the plan moved, at its new address: on the map, and where Apollo gets
    in to it."""
    out = []

    def work(db):
        for m in (s["moves"] for s in steps if s.get("moves")):
            try:
                _, change = I.update(db, run.owner, m["id"], {"address": m["to"]}, by="apollo", via="plan", session_id=run.session_id)
                out.append({"change": change, "said": f"“{m['name']}” is at {m['to']} on the map."})
            except I.InfraRefused as e:
                db.rollback()
                out.append({"said": f"“{m['name']}” still has its old address on the map: {e.sentence}"})
    _db(work)
    _hosts_at(run, {m["host"]: m["to"] for m in (s["moves"] for s in steps if s.get("moves")) if m.get("host")})
    return out


def _hosts_at(run: _Run, at: Dict[str, str]) -> None:
    from src import hosts as H
    for name, address in at.items():
        try:
            H.set_address(H.pick(name, run.owner, admin=run.admin)["id"], address)
        except H.HostError as e:
            logger.warning("“%s” was moved and its way in still has the old address: %s", name, e)


async def _in_place(run: _Run, plan: Dict[str, Any], zones: List[str]) -> str:
    """`B2788`. The network was brought to the drawing: try the lines, and keep that
    it was, but for what is still the person's to do."""
    from src import zones as Z
    names = zones or None
    await asyncio.to_thread(_db, lambda db: Z.accept(db, run.owner, names, admin=run.admin,
                                                     by_hand={n: plan["by_hand"] for n in names or []} if plan["by_hand"] else None))
    got = await Z.check(run.owner, admin=run.admin)
    mine = [r for r in got["tried"] if not names or r["a"] in names or r["b"] in names]
    through = [r for r in mine if r["state"] == "through"]
    held = [r for r in mine if r["state"] == "held"]
    said = "".join(f" STILL OPEN: “{r['from']}” in “{r['a']}” got through to “{r['to']}” in “{r['b']}”, port {r['port']}." for r in through[:6])
    if not through:
        said = (f" The zones were tried from inside: {len(held)} connection{'s' if len(held) != 1 else ''} the drawing says no to "
                f"{'were' if len(held) != 1 else 'was'} held." if held else
                " No machine here could try whether the zones hold, so that is not proven. Say so.")
    if plan["by_hand"]:
        said += " Still the person's to do: " + " ".join(plan["by_hand"])
    return said


def _text(plan: Dict[str, Any], results: List[Dict[str, Any]], said: str) -> str:
    lines = [f"{plan['title']}: {said}"]
    for r in results:
        head = f"{r['step']}. On “{r['on']}”: {r['what']}" if r.get("step") else f"Check on “{r['check']}”: {r['what']}"
        lines.append(f"{head}\n   {r['state'].replace('_', ' ')}" + (f": {r['said']}" if r.get("said") else ""))
        if r.get("back"):
            lines.append(f"   put back: {r['back']}" + (f" ({r['back_said']})" if r["back"] == "failed" else ""))
    left = len(plan["steps"]) - sum(1 for r in results if r.get("step"))
    if left > 0:
        lines.append(f"The {left} step{'s' if left > 1 else ''} after it did not run.")
    return "\n".join(lines)


async def _jobs_ended(run: _Run, steps, results: List[Dict[str, Any]]) -> bool:
    """`B2920`. A long job that was still going when its plan was stopped: how it ended, as
    its step's row, and whether there was one. While it goes on nothing is put back under it."""
    from src import host_jobs as J
    from src import hosts as H
    from src.agent_tools.hosts_tools import _admin
    asked, run.admin = False, await asyncio.to_thread(_admin, run.owner)
    for row in results:
        for what in ("job", "back"):
            name = f"{what}:{row.get('step')}"
            if name not in run.saved:
                continue
            asked, act = True, steps[row["step"] - 1]
            act = {**(act if what == "job" else act.get("undo") or act), "n": row["step"]}
            try:
                host = await asyncio.to_thread(H.pick, act["machine"]["host"], run.owner, admin=run.admin)
            except H.HostError as e:
                raise I.InfraRefused(f"Nothing was changed. {e}", 409) from None
            job = await asyncio.to_thread(J.load, run.saved[name])
            host = J.way(host, job or {})
            got = await J.look(host, run.saved[name], root=bool(act.get("root") or job and job["root"]))
            if got["state"] in ("running", "silent"):
                raise I.InfraRefused(f"Nothing was put back: step {row['step']} " + (
                    f"still runs on “{row['on']}” by itself. Try again when it has ended, or stop it first." if got["state"] == "running" else
                    f"was still running on “{row['on']}” when this was stopped, and that machine does not answer now. Try again when it does."), 409)
            _came_to(row, what, await run.answered(act, host, act["do"], got["result"], name))
    return asked


def _came_to(row: Dict[str, Any], what: str, got: Dict[str, Any]) -> None:
    """How a job ended, on its step's row: the step itself, or its way back."""
    row.pop("job", None)
    if what == "back":
        row.update(back="done" if got["ok"] else "failed", back_said=got["said"])
    else:
        row.update({k: v for k, v in got.items() if v not in (False, {}, None) or k == "ok"})
        row["state"] = "done" if got["ok"] else "unknown" if got["unknown"] else "failed"


async def put_back(owner: Optional[str], plan_id: str, *, cut_off: bool = False) -> str:
    """The person's *Put it back* on a plan that ran: its undos, last first, and
    what it put on the map taken off; the sentence that says how it went. `cut_off`: by
    itself after a restart (`recover`), and then only what was not finished. What it was
    lent went back when it ended, so a way back that needs root asks for it again
    (`access_asks.AskFirst`), and the next press uses the yes to that."""
    from src import access_asks as Q
    access = Q.take(f"back:{plan_id}", owner)
    try:
        return await _put_back(owner, plan_id, cut_off, access)
    finally:
        await asyncio.shield(spawn_tracked(Q.over(access)))     # nothing, where it was used and is back already


async def _put_back(owner: Optional[str], plan_id: str, cut_off: bool, access: Any) -> str:
    from core.database import InfraPlan
    from src import access_asks as Q
    from src import host_jobs as J

    def _row(db):
        row = db.query(InfraPlan).filter(InfraPlan.account == I.account(owner), InfraPlan.id == plan_id).first()
        if row is None:
            raise I.InfraRefused("That plan is not there any more.", 404)
        _count_cut(db, row)
        if _live(row) or row.state == "running" and not cut_off and J.of_plans(db, [row.id]):
            raise I.InfraRefused("It is running now. Wait until it is done, or stop the step that runs.", 409)
        if not _public(row)["can_put_back"]:
            raise I.InfraRefused("There is nothing of it left to put back.", 409)
        return row

    def read(db):
        row = _row(db)
        return (json.loads(row.plan), json.loads(row.results or "[]"), json.loads(row.saved or "{}"),
                json.loads(row.made or "[]"), row.session_id, _map(db, owner, None), json.loads(row.card or "{}"),
                (row.state, row.updated_at))
    plan, results, saved, made, session_id, whole, shown_card, as_read = await asyncio.to_thread(_db, read)
    went = [s["moves"] for s in shown_card.get("steps") or [] if s.get("moves")]
    for m in went:          # as it was when the yes was given; what answers where, `run.at` says
        whole = [{**e, "address": m["from"] if e["address"] == m["to"] else e["address"], "at": m["from"]}
                 if e["at"] == m["to"] else e for e in whole]
        whole = [{**e, "url": I.url_of(e), **({"host_way": [m["from"], *e["host_way"][1:]]} if (e.get("host_way") or [""])[0] == m["to"] else {})}
                 for e in whole]
    names = {I.key_of(e["name"]) for e in whole}
    try:
        _, steps, _ = fit({**plan, "add": [a for a in plan["add"] if I.key_of(a["name"]) not in names], "check": []}, whole, going_back=True)
    except PlanRefused as e:
        raise I.InfraRefused(f"It can't be put back from here any more. {e}", 409) from None
    run = _Run(owner, session_id, None, None)
    access = access or await asyncio.to_thread(Q.kept, saved.get(LENT), owner)     # Pantheon was restarted in the middle of it
    run.plan_id, run.saved, run.names, run.access = plan_id, saved, _saves(plan), access
    for m in went:
        run.moved(m, m["to"])
    for r in results:
        if r.get("state") == "running" and r.get("step"):       # Pantheon stopped here, and nobody wrote how it went
            r.update(state="unknown", said="Pantheon stopped here, so what it did is not known.")
    if await _jobs_ended(run, steps, results):
        await asyncio.to_thread(_keep, plan_id, results=results, saved=saved)
        await run.written()
        if plan_id in _let_go:
            await asyncio.to_thread(let_go, plan_id)        # written just now by this one
        as_read = await asyncio.to_thread(_db, lambda db: (lambda row: (row.state, row.updated_at))(_row(db)))
    rows = _open_rows(steps, results, saved) if cut_off else results
    need = [steps[r["step"] - 1] for r in rows if _to_undo(r) and steps[r["step"] - 1].get("undo")]
    for s in need:
        undo = s["undo"]
        used = R.slots(undo["request"]) if undo.get("request") else [n for n in run.names if f"{{{n}}}" in undo.get("do", "")]
        mine = known_to(s.get("lot"), saved, run.names)
        gone = [n for n in used if n not in mine and n not in R.LOGIN_SLOTS]
        if gone:
            raise I.InfraRefused(f"Undoing it on “{s['entry']['name']}” needs {{{gone[0]}}}, a one-time value that was "
                                 "not kept. Ask Apollo to plan the way back.", 409)
    flags = list(zip(shown_card.get("targets") or [], _acts(steps, [])))
    for (_, _, root, *_), a in flags:
        if not root:        # it ran from the account that has the list, and goes back from there
            a["root"] = False
    if access:
        _as_lent([s["undo"] for s in need], access)
    elif not cut_off:
        await asyncio.to_thread(Q.to_put_back, plan_id, [s["undo"] for s in need], owner)
    seen = [t for t, a in flags if any(a is s["undo"] for s in need)]
    problem = _moved(seen, [s["undo"] for s in steps if any(s is n for n in need)], access)
    if problem:
        raise I.InfraRefused(f"Nothing was changed. {problem}", 409)
    problem = await run.ready([{**s["undo"], "timer": False} for s in need], [])
    if problem:
        raise I.InfraRefused(f"Nothing was changed. {problem}", 409)

    def take(db):
        # In one step, and only as it was read above, so of two presses, or two
        # copies of Pantheon, one puts it back and the other is told so.
        _row(db)
        took = db.query(InfraPlan).filter(
            InfraPlan.id == plan_id, InfraPlan.state == as_read[0], InfraPlan.updated_at == as_read[1]).update(
            {"state": "undoing", "updated_at": _now()}, synchronize_session=False)
        db.commit()
        if not took:
            raise I.InfraRefused("It is being put back already.", 409)
    from src.consoles import kept_for
    with kept_for([*run.consoles.values(), *run.lines.values()], "Apollo") as taken, _alone(need, plan["title"]) as busy:
        taken = taken or busy
        if taken:
            raise I.InfraRefused(f"Nothing was changed. {taken}", 409)
        await asyncio.to_thread(_db, take)
        async with lending(run), _said_to_run(plan_id):
            return await _went_back(run, plan, plan_id, steps, results, shown_card, made, cut_off)


async def _went_back(run: _Run, plan, plan_id: str, steps, results, shown_card, made: List[str], cut_off: bool = False) -> str:
    owner = run.owner
    try:
        async def note(**more):
            await asyncio.to_thread(_keep, plan_id, results=results, saved=_plain(run), **more)
            await run.written()
        stuck, said = await _undo(run, steps, _open_rows(steps, results, run.saved) if cut_off else results, note)
        said += _stay(steps, run.saved) if cut_off else ""
        off = await asyncio.to_thread(_off_map, owner, made)
        back = {steps[r["step"] - 1]["moves"]["host"]: steps[r["step"] - 1]["moves"]["from"] for r in results
                if r.get("back") == "done" and steps[r["step"] - 1].get("moves")}
        await asyncio.to_thread(_hosts_at, run, {k: v for k, v in back.items() if k})
        if "drawing" in plan:
            off += await asyncio.to_thread(_not_in_place, run, shown_card)
        await note(state=_after(stuck, run.saved if cut_off else {}), said=said, made=[])
        return f"{said}{off}"
    except asyncio.CancelledError:
        from src import host_jobs as J
        run.goes_on = J.leaving() and any(k.startswith("back:") for k in run.saved)
        raise
    finally:
        await run.close()


def _not_in_place(run: _Run, shown_card: Dict[str, Any]) -> str:
    from src import zones as Z
    names = (shown_card.get("drawing") or {}).get("zones") or []
    _db(lambda db: Z.forget_done(db, run.owner, names, admin=run.admin))
    return " The drawing still has it, so it shows as not in place."


def _off_map(owner: Optional[str], made: List[str]) -> str:
    out: List[str] = []

    def work(db):
        for change in reversed(made):
            try:
                I.undo(db, owner, change)
            except I.InfraRefused as e:
                db.rollback()
                out.append(f" {e.sentence}")
    _db(work)
    return "".join(out)


def _other_way(owner: Optional[str], agent: Optional[str], name: str) -> str:
    """Where a refused `read` belongs: a command for the machine itself is a question
    to `host`."""
    entry = I.pick(_db(lambda db: _map(db, owner, agent)), name)
    if not entry or not entry.get("host"):
        return ""
    return (f" `read` asks a web API. To ask the machine itself: `host` with action “diagnose”, host “{entry['name']}” and a verb like "
            "“failed”, “service”, “journal” or “disk”.")


async def recover(owner_of: Callable[[Any], Optional[str]]) -> int:
    """`B2796`. Plans that typed on a console and were cut off, by a crash or a
    restart: taken back now, because half a change is a state nobody rehearsed
    and the person may not be able to get in to do it. How many were."""
    from core.database import InfraPlan
    from src import host_jobs as J

    def left(db):
        rows = db.query(InfraPlan).filter(InfraPlan.state.in_(("running", "undoing"))).all()
        return [(r.id, owner_of(r), r.state == "running") for r in rows if r.id not in _running and r.updated_at < _now() - _QUIET
                and on_consoles(json.loads(r.plan)) and not J.of_plans(db, [r.id])]      # not under a job that still runs
    done = 0
    for plan_id, owner, cut_off in await asyncio.to_thread(_db, left):
        try:
            said = await put_back(owner, plan_id, cut_off=cut_off)
        except I.InfraRefused as e:
            said = f"Pantheon stopped partway, and it could not be put back. {e}"
            await asyncio.to_thread(_keep, plan_id, said=said)
        logger.warning("a console plan was cut off: %s", said)
        await asyncio.to_thread(_tell, owner, plan_id, said)
        done += 1
    return done


async def give_back_left() -> int:
    """`B3040`. Plans cut off by a crash with nothing of them left to wait for: what a person
    lent them goes back now, and not only when its time is over. How many were."""
    from core.database import HostLongJob, InfraPlan
    from src import access_asks as Q

    def left(db):
        rows = db.query(InfraPlan).filter(InfraPlan.saved.contains(f'"{LENT}"'), InfraPlan.updated_at < _now() - _QUIET).all()
        waits = {j.plan_id for j in db.query(HostLongJob.plan_id).filter(HostLongJob.plan_id.in_([r.id for r in rows]), HostLongJob.settled.is_(False))}
        return [(r.id, owner_of(r), json.loads(r.saved)[LENT]) for r in rows if r.id not in waits and not _live(r)]
    done = 0
    for plan_id, owner, was in await asyncio.to_thread(_db, left):
        access = await asyncio.to_thread(Q.kept, was, owner, True)
        if access:
            await _goes_back(access, plan_id)
            done += 1
    return done


def _count_cut(db, row: Any) -> None:
    """A plan that was cut off: what became of the step it was on. On a console it may
    have typed something, so it is one to take back, by a press or by `recover`;
    anywhere else it may have been done, and that is said. One whose job goes on there, or
    has an end nobody wrote down yet, is not over: it is taken up again (`B3062`)."""
    from src import host_jobs as J
    if row is None or row.state not in ("running", "undoing") or _live(row):
        return
    results, plan = json.loads(row.results or "[]"), json.loads(row.plan)
    if not on_consoles(plan) and J.waits(db, row.id):
        return
    steps = plan["steps"]
    _cut(results, steps)
    for got in results:
        if got.get("step") and got.get("state") == "running":
            got.update(state="failed", ran=True, said="Pantheon stopped here.", undo=say(steps[got["step"] - 1]["undo"]))
    row.results, row.state, row.said = json.dumps(results), "stopped", row.said or CUT_OFF
    db.commit()


CUT_OFF = "Pantheon was stopped partway. What had been done by then stays until it is put back."


def _awaited(saved: Dict[str, str]) -> set:
    """The steps whose job may not have been asked for its end yet."""
    return {int(k.partition(":")[2]) for k in saved if k.startswith(("job:", "back:"))}


def _cut(results: List[Dict[str, Any]], steps: List[Dict[str, Any]], awaited: Any = ()) -> None:
    """The rows of a plan nobody carries out any more, as what is known of them: nothing
    runs now, but for the `awaited`. What is typed is left to who takes it back by how the
    device was."""
    for row in results:
        if row.get("step") in awaited:
            continue
        step = steps[row["step"] - 1] if row.get("step") else {}
        if row.get("state") == "running" and not step.get("type"):
            timer = step.get("do") and (step.get("undo") or {}).get("do") and _risky(step)
            row.update({"state": "unknown"} if step else {"state": "failed"}, said="It was stopped here" + (
                ", so what it did is not known. Unless Pantheon had got back in by then, its machine put it back by itself." if timer else
                ", so what it did is not known." if step else "."))
        if row.get("back") == "running":
            row["back"] = "failed" if step.get("type") else "unknown"


async def say_cut(owner_of: Callable[[Any], Optional[str]]) -> int:
    """Plans that typed on nothing and were cut off, by a crash or a restart. They are
    not put back by themselves, so the person is told, once: half a change to a network
    should not be found out by looking."""
    from core.database import InfraPlan
    from src import host_jobs as J

    def left(db):
        out = []
        for row in db.query(InfraPlan).filter(InfraPlan.state.in_(("running", "undoing"))).all():
            if (row.id not in _running and row.updated_at < _now() - _QUIET and not on_consoles(json.loads(row.plan))
                    and not J.waits(db, row.id)):
                _count_cut(db, row)
                out.append((row.id, owner_of(row), f"“{row.title}”: {row.said}"))
        return out
    cut = await asyncio.to_thread(_db, left)
    for plan_id, owner, said in cut:
        logger.warning("a plan was cut off: %s", said)
        await asyncio.to_thread(_tell, owner, plan_id, said, "A change to your network was cut off")
    return len(cut)


def _tell(owner: Optional[str], plan_id: str, said: str, title: str = "A change on a console was cut off") -> None:
    from src import notifications
    from src.owner_ids import account_id_of
    who = account_id_of(owner)
    if who:
        notifications.file([who], kind="infra", actor_id=None, title=title, body=said,
                           link="#/infrastructure", subject=plan_id)


def owner_of(row: Any) -> Optional[str]:
    """Whose plan it is, as their sign-in name: the chat it was made in says so,
    and where that is gone, whose account it is filed under."""
    from core.database import Session
    from src.auth_manager_access import shared_auth_manager
    found = _db(lambda db: db.query(Session.owner).filter(Session.id == row.session_id).first())
    names = [found[0]] if found else []
    return next((n for n in [*names, *(shared_auth_manager().users or {})] if I.account(n) == row.account), None)


async def recover_loop() -> None:
    """Every few minutes, for as long as Pantheon runs (`app.py`)."""
    while True:
        try:
            await recover(owner_of)
            await say_cut(owner_of)
            await give_back_left()
        except Exception:  # noqa: BLE001 — looked at again in a moment
            logger.warning("cut-off console plans were not looked at", exc_info=True)
        await sleep_jittered(60)


async def rehearse(plan: Dict[str, Any], *, owner: Optional[str], seen: Any, session_id: Optional[str] = None,
                   agent: Optional[str] = None) -> Dict[str, Any]:
    """`B2796`. An approved rehearsal of `plan` on the spares. `{ok, text}`."""
    from src import console_trials as T
    from src import consoles as C
    if not on_consoles(plan):
        raise PlanRefused("Only a plan that types on a console is rehearsed. This one runs with `change`.")
    whole = await asyncio.to_thread(_db, lambda db: _map(db, owner, agent))
    _, steps, checks = fit(plan, whole)
    await asyncio.to_thread(card, plan, whole, owner=owner, rehearsing=True)
    problem = (_moved(seen, _acts(steps, checks)) or await _somebody_there(owner, session_id)
               or await asyncio.to_thread(C.may, owner))
    if problem:
        return {"ok": False, "text": f"Nothing was typed. {problem}"}
    try:
        return await T.rehearse(plan["title"], steps, checks, whole, owner=owner, agent=agent, session_id=session_id)
    except C.ConsoleRefused as e:
        raise PlanRefused(e.sentence) from None


def example(content: Any, owner: Optional[str]) -> str:
    """`B2915`. A plan's shape on the very thing the model named, by the way there is
    into it. Told only which words were missing, two small models wrote the same thing
    again and then asked the person to press what they could not write."""
    try:
        raw = content if isinstance(content, dict) else json.loads(str(content or "{}"))
        adds = raw.get("add") if isinstance(raw.get("add"), list) else [raw.get("add")]
        each = raw.get("each") if isinstance(raw.get("each"), list) else [raw.get("each")]
        names = [raw.get("name"), raw.get("on"), *(re.sub(r"^on\s+", "", e.strip()) for e in each if isinstance(e, str)), *(a.get(k) for a in adds if isinstance(a, dict) for k in ("name", "inside"))]
        entries = _db(lambda db: _map(db, owner, None)) if owner else []
        entry = next((e for e in (I.pick(entries, n) for n in names if isinstance(n, str) and n.strip()) if e), None)
    except Exception:  # noqa: BLE001 — an example is a kindness, and never the reason a refusal is not said
        logger.debug("no example could be made", exc_info=True)
        return ""
    if entry is None:
        return ""
    way = way_in(entry)
    if not way:
        return ""
    step = {"on": entry["name"], **{"type": {"type": ["the line"], "undo": ["the line that takes it back"]},
                                    "do": {"do": "the command", "undo": "the command that takes it back"},
                                    "request": {"request": "POST /the/path", "body": {}, "undo": {"request": "DELETE /the/path"}}}[way]}
    plan = {"action": "change", "title": "what this gets the person", "steps": [step]}
    if way == "type":
        plan["check"] = [{"on": entry["name"], "say": "show …", "expect": "what it says once it worked"}]
    return " On this one that is: " + json.dumps(plan, ensure_ascii=False)


def way_in(entry: Dict[str, Any]) -> str:
    """How a thing on the map is worked: `type` at its command line, `do` on a machine,
    `request` to its web API, or nothing yet."""
    return "type" if entry.get("cli") else "do" if entry.get("host") else "request" if entry.get("url") and entry.get("login") else ""


def early(content: Any, owner: Optional[str]) -> Optional[str]:
    """`B2907`. Why a plan can't run, before a card is shown for it: a yes to something
    that is then refused teaches a person to press yes, and leaves the model that wrote
    it nothing to put right. The sentence, or None."""
    from src.agent_tools.infra_tools import card_summary, parse_args
    args, problem = parse_args(content)
    if problem:
        return problem + (example(content, owner) if "needs “steps”" in problem else "")
    if args["action"] == "change":
        # `B3041`. Whether a machine can hold a timer or a long job is asked now, not after the yes.
        from src.access_asks import look_first
        try:
            look_first(fit(args["plan"], _db(lambda db: _map(db, owner, None)))[1], owner)
        except PlanRefused:
            pass        # the card says why
    if args["action"] not in ("change", "rehearse"):
        return None
    shown_now = card_summary(content, owner) or {}
    from src.access_asks import WhoCan
    return WhoCan(shown_now["problem"]) if shown_now.get("who_can") else shown_now.get("problem")


async def read_one(owner: Optional[str], name: str, raw: Any, *, session_id: Optional[str] = None,
                   agent: Optional[str] = None, station_workspace: Optional[str] = None) -> str:
    """`infra read`: ask a thing's own web API something, signed in with the
    login linked to it. A GET, so it only looks; what it says, for the model."""
    if raw.get("say") or raw.get("changed_since"):
        from src import consoles as C
        entry = I.pick(await asyncio.to_thread(_db, lambda db: _map(db, owner, agent)), name)
        if entry is None:
            raise I.InfraRefused(f"“{str(name)[:60]}” is not the name of a thing on the map.")
        if raw.get("changed_since"):
            from src import config_copies as K
            if not entry.get("cli"):
                raise I.InfraRefused(f"Copies are kept of a configuration read at a command line, and “{entry['name']}” has none set up here.")
            try:
                return await K.what_changed(owner, entry, str(raw["changed_since"]), agent=agent, session_id=session_id)
            except C.ConsoleRefused as e:
                raise I.InfraRefused(e.sentence) from None
        if entry.get("cli") and raw.get("over") != "console":
            from src import command_lines as L
            try:
                return f"“{entry['name']}” answered:\n" + await L.ask(owner, entry, raw["say"], find=" ".join(str(raw.get("find") or "").split())[:100],
                                                                     agent=agent, session_id=session_id)
            except C.ConsoleRefused as e:
                raise I.InfraRefused(e.sentence + (" Its console on the out-of-band network is another way to it: add “over”: “console”."
                                                   if entry.get("console") else "")) from None
        try:
            return f"“{entry['name']}” answered on its console:\n" + await C.ask(owner, entry, str(raw["say"]), agent=agent,
                                                                                  session_id=session_id)
        except C.ConsoleRefused as e:
            raise I.InfraRefused(e.sentence) from None
    from src import infra_gear as G
    try:
        find = " ".join(str(raw.get("find") or "").split())[:100] if isinstance(raw, dict) else ""
        req = R.parse(R.meant(raw)[0])
        req.pop("save", None)
        plan = {"title": "read", "steps": [{"on": name, "request": req}], "add": [], "check": []}
        _, steps, _ = fit(plan, await asyncio.to_thread(_db, lambda db: _map(db, owner, agent)))
        if not await asyncio.to_thread(G.only_looks, steps[0]["entry"], req):
            raise R.RequestRefused("`read` only looks, and that request can change something there. Ask it another way, or put it in a "
                                   "`change`, which the person sees first.")
    except (R.RequestRefused, PlanRefused) as e:
        raise I.InfraRefused(str(e).replace("Step 1 is on", "That is").replace("Step 1 is a", "That is a")
                             + await asyncio.to_thread(_other_way, owner, agent, name)) from None
    run = _Run(owner, session_id, agent, station_workspace)
    problem = await run.ready(steps, [])
    if problem:
        raise I.InfraRefused(problem)
    try:
        got = await run.act({**steps[0], "look": find})
    finally:
        await run.close()
    name = steps[0]["entry"]["name"]
    if not got["ok"]:
        sheets = await asyncio.to_thread(G.sheets_for, steps[0]["entry"], owner)
        raise I.InfraRefused(f"“{name}” answered {req['method']} {req['path']} with: {got['said']}"
                             + (f" Its sheet has the paths that work: `use_skill` with name “{sheets[0]['name']}”." if sheets else ""))
    return f"“{name}” answered: {got['said']}"


__all__ = ["PlanRefused", "early", "on_consoles", "recover", "recover_loop", "rehearse",      # `B2796`
           "carry_out", "card", "doors", "fit", "listing", "parse", "put_back", "read_one", "shown", "tag",
           "touches_network", "waiting"]
