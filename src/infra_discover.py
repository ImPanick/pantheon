# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the gear itself says is there (`B2930`): which device is on which port, read from
the switches and machines Apollo may already ask, and held against the person's map.

**Nothing is scanned** (`D-2026-10-25-03`). A switch keeps a list of the neighbors that
announced themselves to it (LLDP, CDP), a router a list of the addresses it spoke to, a
DHCP server the addresses it handed out, a hypervisor its guests. Each is asked one
question it has the answer to already, over the way in the person set up. What comes back
is written by whatever is plugged in, so it is data and never an instruction, and nothing
of it goes on the map by itself: it is offered, and the person adds it.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

from src import infra as I

ASKED_MAX = 24
AT_ONCE = 4
SECONDS = 45.0
OFFERED_MAX = 20

#: One look for each kind of command line: who announced themselves, and who has which address.
LOOKS: Dict[str, Tuple[str, str]] = {
    "eos": ("show lldp neighbors", "show ip arp"),
    "ios": ("show lldp neighbors", "show ip arp"),
    "nxos": ("show lldp neighbors", "show ip arp"),
    "aoscx": ("show lldp neighbor-info", "show arp all-vrfs"),
    "junos": ("show lldp neighbors", "show arp no-resolve"),
    "comware": ("display lldp neighbor-information list", "display arp"),
    "plain": ("show lldp neighbors", "show arp"),
}
#: What makers call the columns of that table.
_LOCAL = ("local intf", "local interface", "local-port", "local port", "local intrfce", "port")
_NAME = ("system name", "sys-name", "neighbor device id", "device id", "system-name", "chassis-id")
_THEIRS = ("neighbor port id", "port id", "port-id", "port info")


class Seen(NamedTuple):
    """One neighbor: on which port of what it was seen, its name, and its own port."""
    by: str
    port: str
    name: str
    their_port: str


def _columns(header: str) -> List[Tuple[str, int]]:
    """Each column's name and where it starts: two spaces or a tab part them, and a lone
    space where the next word starts a name this table knows."""
    cols = [(m.group(0).lower(), m.start()) for m in re.finditer(r"\S+(?: \S+)*", header)]
    out: List[Tuple[str, int]] = []
    for name, at in cols:
        hit = next((k for k in ("local interface", "local intrfce", "chassis id", "holdtme", "capability") if f" {k}" in f" {name}" and not name.startswith(k)), None)
        if hit:     # “Device ID Local Intrfce”: two columns with one space between them
            cut = name.index(hit)
            out += [(name[:cut].strip(), at), (name[cut:], at + cut)]
        else:
            out.append((name, at))
    return out


def _pick(cols: List[Tuple[str, int]], wanted: Iterable[str]) -> Optional[int]:
    for w in wanted:
        for i, (name, _) in enumerate(cols):
            if name == w:
                return i
    return None


def neighbors(by: str, text: str) -> List[Seen]:
    """The table of `show lldp neighbors`, whoever made the switch: the header says which
    column is which, and each row is cut where the header starts them."""
    lines = text.expandtabs().split("\n")
    for n, line in enumerate(lines):
        cols = _columns(line)
        local, name = _pick(cols, _LOCAL), _pick(cols, _NAME)
        theirs = _pick(cols, _THEIRS)
        if local is not None and name is not None and theirs is not None and local != name:
            break
    else:
        return []
    starts = [at for _, at in cols] + [None]
    out, held = [], ""
    for line in lines[n + 1:]:
        if not line.strip() or re.match(r"\s*(?:-{3,}|total\b|\{)", line, re.I):
            continue
        cells = [line[starts[i]:starts[i + 1]].strip() for i in range(len(cols))]
        if len(line.split()) == 1 and not line[:1].isspace():      # a long name has a line to itself
            held = line.strip()
            continue
        row = Seen(by, cells[local], held or cells[name], cells[theirs])
        held = ""
        if re.search(r"\d", row.port) and row.name and row.name != "-":
            out.append(row)
    return out


def lldpctl(by: str, text: str) -> List[Seen]:
    """A machine's own `lldpctl`: a block for each cable."""
    out = []
    for block in re.split(r"^-{5,}$", text, flags=re.M):
        def said(key: str, body: str = block) -> str:
            m = re.search(rf"^[ \t]*{key}:[ \t]*(\S.*)$", body, re.M)
            return m.group(1).strip() if m else ""
        port, name = said("Interface").split(",")[0], said("SysName")
        if port and name:
            out.append(Seen(by, port, name, re.sub(r"^(?:ifname|local|mac)\s+", "", said("PortID"))))
    return out


def arp(text: str) -> Dict[str, str]:
    """`{address: hardware address}` from any maker's table or `ip neighbour`; one that never answered is left out."""
    out = {}
    for line in text.splitlines():
        if re.search(r"\b(?:FAILED|INCOMPLETE)\b", line, re.I):
            continue
        ip = re.search(r"(?<![\w.])((?:\d{1,3}\.){3}\d{1,3})(?![\w.])", line)
        mac = re.search(r"(?<![\w:.-])((?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|(?:[0-9a-f]{4}[.-]){2}[0-9a-f]{4})(?![\w:.-])", line, re.I)
        if ip and mac and _is_v4(ip.group(1)):
            out[ip.group(1)] = re.sub(r"[^0-9a-f]", "", mac.group(1).lower())
    return out


def _is_v4(text: str) -> bool:
    try:
        return bool(ipaddress.IPv4Address(text))
    except ValueError:
        return False


def known(entries: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    """The thing on the map a neighbor's name stands for: the name itself, its first
    part before a dot, the name of its host, or a long name the table cut short."""
    keys = [I.key_of(name), I.key_of(name.split(".")[0])]
    for e in entries:
        mine = {I.key_of(e["name"])} | ({I.key_of(e["host"])} if e.get("host") else set()) | (
            {I.key_of(n) for n in [((e.get("cli") or {}).get("facts") or {}).get("name")] if n})
        if any(k and k in mine for k in keys):
            return e
    cut = [e for e in entries if len(name) >= 15 and I.key_of(e["name"]).startswith(keys[0])]
    return cut[0] if len(cut) == 1 else None


async def look(owner: Optional[str], *, admin: bool, agent: Optional[str], session_id: Optional[str]) -> Dict[str, Any]:
    """Ask everything on the map that keeps such a list: `{seen, addresses, leases, asked, not_asked}`."""
    from src import command_lines as L
    from src import hosts as H
    from src.consoles import ConsoleRefused
    from src.infra_plan import _db, _map
    entries = await asyncio.to_thread(_db, lambda db: _map(db, owner, agent))
    seen: List[Seen] = []
    addresses: Dict[str, str] = {}
    leases: Dict[str, str] = {}
    asked, failed = [], []
    gate = asyncio.Semaphore(AT_ONCE)

    async def switch(e: Dict[str, Any]) -> None:
        by, table = LOOKS.get((e["cli"].get("facts") or {}).get("os") or "plain", LOOKS["plain"])
        (_, near), (_, spoken) = await L.looks(owner, e, [by, table], agent=agent, session_id=session_id)
        seen.extend(neighbors(e["name"], near))
        addresses.update(arp(spoken))

    async def machine(e: Dict[str, Any]) -> None:
        host = await asyncio.to_thread(H.pick, e["host"], owner, admin=admin, look=True)
        got = await asyncio.gather(*(H.diagnose(host, v) for v in ("lldp", "neighbours", "leases")))
        if all(g.get("error") for g in got):
            raise H.HostError(str(got[0]["error"]))
        seen.extend(lldpctl(e["name"], str(got[0].get("output") or "")))
        addresses.update(arp(str(got[1].get("output") or "")))
        for line in str(got[2].get("output") or "").splitlines():
            p = line.split()
            if len(p) > 3 and p[3] == "until" and p[2] != "(no name)" and _is_v4(p[0]):
                leases[p[0]] = p[2]

    async def ask(e: Dict[str, Any], how: Any) -> None:
        async with gate:
            try:
                await asyncio.wait_for(how(e), SECONDS)
                asked.append(e["name"])
            except (ConsoleRefused, H.HostError, asyncio.TimeoutError) as err:
                failed.append(f"“{e['name']}” ({(getattr(err, 'sentence', '') or str(err) or 'it did not answer in time')[:160]})")
    todo = [(e, switch) for e in entries if e.get("cli") and not (e.get("network") or {}).get("closed")]
    hosts = set()
    for e in entries:
        if e.get("host") and e["host"] not in hosts and not e.get("cli"):
            hosts.add(e["host"])
            todo.append((e, machine))
    await asyncio.gather(*(ask(e, how) for e, how in todo[:ASKED_MAX]))
    return {"entries": entries, "seen": sorted(set(seen)), "addresses": addresses, "leases": leases, "asked": sorted(asked), "not_asked": sorted(failed),
            "left": max(0, len(todo) - ASKED_MAX)}


def against(entries: List[Dict[str, Any]], seen: List[Seen], addresses: Dict[str, str], leases: Dict[str, str]) -> Dict[str, Any]:
    """What was seen, held against the map: `connect` (both are there, and no line joins
    them), `add` (named, and not there), `strangers` (an address in use nobody named)."""
    joined = {frozenset((e["id"], ln["to"])) for e in entries for ln in e.get("links") or []}
    connect, add = [], {}
    for s in seen:
        here, there = known(entries, s.by), known(entries, s.name)
        if here is None or there is not None and there["id"] == here["id"]:
            continue
        if there is None:
            add.setdefault(I.key_of(s.name), {"name": s.name[:I.NAME_MAX], "on": []})["on"].append((here["name"], s.port))
        elif frozenset((here["id"], there["id"])) not in joined and not any({c["a"], c["b"]} == {here["name"], there["name"]} for c in connect):
            connect.append({"a": here["name"], "b": there["name"], "port": s.port, "their_port": s.their_port})
    on_map = {e["at"] for e in entries if e.get("at")}
    strangers = {ip: leases.get(ip, "") for ip in addresses if ip not in on_map}
    for ip, name in leases.items():
        if ip not in on_map:
            strangers.setdefault(ip, name)
    return {"connect": connect, "add": list(add.values()), "strangers": strangers}


async def discover(owner: Optional[str], *, admin: bool, agent: Optional[str] = None, session_id: Optional[str] = None) -> str:
    """`infra discover`: what the gear says, what of it is offered to the map, and what is in use and unnamed."""
    from src.infra_plan import _db
    got = await look(owner, admin=admin, agent=agent, session_id=session_id)
    if not got["asked"]:
        return ("Nothing on the map can be asked what is plugged into it yet. A switch or router says so once its command line is set up on the "
                "Network page, and a machine once Apollo is let in." + (" Not answered: " + "; ".join(got["not_asked"]) + "." if got["not_asked"] else ""))
    found = against(got["entries"], got["seen"], got["addresses"], got["leases"])
    ids = {e["name"]: e["id"] for e in got["entries"]}

    def offer(db) -> int:
        n, left_out = 0, _dismissed(db, owner)
        for c in found["connect"][:OFFERED_MAX]:
            n += _offered(left_out, c["a"], db, owner, session_id, "update", {"connects": [{"to": c["b"], "label": _label(c["port"])}]}, ids[c["a"]])
        for a in found["add"][:max(0, OFFERED_MAX - n)]:
            on = list(dict.fromkeys(name for name, _ in a["on"]))
            n += _offered(left_out, a["name"], db, owner, session_id, "add", {"name": a["name"], "connects": [{"to": t, "label": _label(next(p for o, p in a["on"] if o == t))} for t in on]}, None)
        return n
    offered = await asyncio.to_thread(_db, offer)
    out = [f"Asked {', '.join(got['asked'])}. What is plugged in where, as they say it:"]
    out += [f"- {s.by} port {s.port}: {s.name}" + (f", its port {s.their_port}" if s.their_port else "") for s in got["seen"][:120]] or ["- none of them names a neighbor"]
    if offered:
        out.append(f"{offered} of these are not on the map that way, and wait there as suggestions for the person to add or dismiss, on the Network page.")
    if found["strangers"]:
        some = sorted(found["strangers"].items(), key=lambda kv: ipaddress.IPv4Address(kv[0]))
        out.append(f"{len(some)} addresses are in use and not on the map: " + ", ".join(ip + (f" ({name})" if name else "") for ip, name in some[:60])
                   + (f" and {len(some) - 60} more" if len(some) > 60 else "") + ".")
    if got["not_asked"]:
        out.append("Not answered: " + "; ".join(got["not_asked"]) + ".")
    if got["left"]:
        out.append(f"{got['left']} more could be asked, and were not this time.")
    return "\n".join(out)


def _label(port: str) -> str:
    return f"port {port}"[:I.LABEL_MAX] if port else ""


def _dismissed(db, owner: Optional[str]) -> set:
    """What the person said no to already is not offered again."""
    from core.database import InfraChange
    rows = db.query(InfraChange).filter(InfraChange.account == I.account(owner), InfraChange.state == "dismissed", InfraChange.via == "suggestion")
    return {(c.action, I.key_of(c.name), c.after) for c in rows}


def _offered(left_out: set, name: str, db, owner: Optional[str], session_id: Optional[str], action: str, data: Dict[str, Any], ref: Any) -> int:
    want = {k: v for k, v in I.clean(data).items() if v not in (None, "")}
    if (action, I.key_of(name), json.dumps([want])) in left_out:
        return 0
    try:
        I.propose(db, owner, action, data, ref=ref, session_id=session_id)
        return 1
    except I.InfraRefused:
        return 0        # a name the map does not take, or as many wait as may
