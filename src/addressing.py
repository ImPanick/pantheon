# SPDX-License-Identifier: AGPL-3.0-or-later
"""Address sums, and which address is free. `B2903`.

Splitting a network, fitting networks to what goes in them, and finding an address
nobody uses are most of what planning a network is, and a model of any size gets
them wrong in its head: it has to be right to the last bit. So they are worked out
here, and the model asks.

`plan` is the sums and touches nothing. `taken` is what is known of who uses what:
the person's map, the hosts of the networks they declared, and what the machines
Apollo may ask on that network have spoken to or leased out. That is asked of those
machines (`netagent/diag.py`, `neighbours` and `leases`), one question each. Nothing
is swept or pinged: an address nobody has seen is said to be that, and not to be free
for certain.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

Net = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]
PARTS_MAX = 64
ASKED_MAX = 4
SECONDS = 12.0


class AddressRefused(ValueError):
    """A sentence: why the sum can't be done."""


def network(raw: Any) -> Net:
    text = str(raw or "").strip().replace(" ", "")
    try:
        if "/" not in text:
            raise ValueError
        return ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise AddressRefused(f"“{str(raw)[:60]}” is not a network. Write it like 10.0.0.0/24.") from None


def _count(value: Any) -> Optional[int]:
    m = re.search(r"\d+", str(value)) if not isinstance(value, bool) else None
    return (int(m.group(0)) if len(m.group(0)) <= 12 else 10 ** 12) if m else None      # more than any network holds


def wanted(raw: Any) -> List[Tuple[str, int]]:
    """`[(name, machines)]` from `[100, 50]`, `{"office": 100}` or `["office 100"]`."""
    rows = list(raw.items()) if isinstance(raw, dict) else [
        (str(r.get("name") or ""), r.get("machines", r.get("hosts", r.get("size")))) if isinstance(r, dict)
        else (re.sub(r"[\d:=]+", " ", str(r)).strip(), r) for r in (raw if isinstance(raw, (list, tuple)) else [raw])]
    out = []
    for name, value in rows:
        n = _count(value)
        if not n:
            raise AddressRefused("“sizes” is how many machines each network holds, like [100, 50, 10].")
        out.append((" ".join(str(name).split())[:40], n))
    if not 0 < len(out) <= PARTS_MAX:
        raise AddressRefused(f"At most {PARTS_MAX} networks at a time.")
    return out


def usable(net: Net) -> Tuple[Any, Any, int]:
    """`(first, last, how many)` a machine can have."""
    n = net.num_addresses
    if n == 1:
        return net[0], net[0], 1
    if n == 2:                      # a link between two (RFC 3021, RFC 6164)
        return net[0], net[1], 2
    if net.version == 6:
        return net[1], net[-1], n - 1
    return net[1], net[-2], n - 2


def said(net: Net, name: str = "") -> str:
    first, last, n = usable(net)
    many = f"{n:,} machines" if n < 10 ** 9 else "room for any number of machines"
    end = f", broadcast {net.broadcast_address}, mask {net.netmask}" if net.version == 4 and net.num_addresses > 2 else ""
    return (f"{name}: " if name else "") + f"{net}, usable {first} to {last}{end}, {many}"


def split(net: Net, parts: int) -> List[Net]:
    """`parts` equal networks, or the next power of two that holds them."""
    if not 1 < parts <= PARTS_MAX:
        raise AddressRefused(f"“parts” is how many equal networks, from 2 to {PARTS_MAX}.")
    deeper = (parts - 1).bit_length()
    if net.prefixlen + deeper > net.max_prefixlen:
        raise AddressRefused(f"{net} is too small for {parts} networks.")
    return list(net.subnets(prefixlen_diff=deeper))


def fit(net: Net, sizes: List[Tuple[str, int]]) -> Tuple[List[Tuple[str, int, Net]], List[Net]]:
    """The smallest network for each size, biggest first, and what is left over."""
    if net.version == 6:
        raise AddressRefused("In IPv6 every network is a /64, whatever goes in it. Give “parts” instead.")
    left, out = [net], []
    for name, machines in sorted(sizes, key=lambda s: -s[1]):
        prefix = net.max_prefixlen - (machines + 1).bit_length()
        room = [n for n in left if n.prefixlen <= prefix]
        if not room:
            raise AddressRefused(f"{net} does not hold them all: there is no room left for {name or 'the one'} with {machines} machines.")
        at = max(room, key=lambda n: (n.prefixlen, -int(n.network_address)))     # the tightest hole it goes in
        mine = next(at.subnets(new_prefix=prefix))
        left.remove(at)
        if mine != at:
            left += list(at.address_exclude(mine))
        out.append((name, machines, mine))
    return sorted(out, key=lambda r: int(r[2].network_address)), list(ipaddress.collapse_addresses(sorted(left)))


def plan(raw: Any, *, parts: Any = None, sizes: Any = None) -> str:
    """The sum in words."""
    net = network(raw)
    if sizes not in (None, "", [], {}):
        rows, left = fit(net, wanted(sizes))
        lines = [f"{said(mine, name)} (for {machines})" for name, machines, mine in rows]
        lines.append("Left over: " + (", ".join(str(n) for n in left) if left else "nothing") + ".")
        return f"{net} holds them:\n" + "\n".join(lines)
    if parts not in (None, ""):
        n = _count(parts) or 0
        nets = split(net, n)
        more = f" ({n} is not a power of two, so it makes {len(nets)})" if len(nets) != n else ""
        return f"{net} in {len(nets)} equal networks{more}:\n" + "\n".join(said(s) for s in nets)
    return said(net)


# ── who uses what ────────────────────────────────────────────────────────────

_ADDRESS = re.compile(r"(?<![\w.:])(\d{1,3}(?:\.\d{1,3}){3}|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})(?![\w:]|\.\d)")


def addresses_in(text: Any, net: Net) -> List[Any]:
    out: Dict[Any, None] = {}
    for word in _ADDRESS.findall(str(text or "")):
        try:
            ip = ipaddress.ip_address(word)
        except ValueError:
            continue
        if ip.version == net.version and ip in net:
            out[ip] = None
    return list(out)


def _holds(net: Net, address: Any) -> bool:
    try:
        ip = ipaddress.ip_address(str(address or "").strip("[]"))
    except ValueError:
        return False
    return ip.version == net.version and ip in net


async def taken(net: Net, whole: List[Dict[str, Any]], *, owner: Optional[str], admin: bool) -> Tuple[Dict[Any, str], List[str], List[str]]:
    """`({address: who says so}, the machines that answered, the ones that did not)`."""
    from src import hosts as H
    from src import networks as N
    known: Dict[Any, str] = {}
    for e in whole:
        if _holds(net, e.get("address")):
            known.setdefault(ipaddress.ip_address(e["address"].strip("[]")), f"“{e['name']}”")
    for n in await asyncio.to_thread(N.declared_networks, owner=owner):
        for h in n.hosts:
            if _holds(net, h):
                known.setdefault(ipaddress.ip_address(h), f"a host of the network “{n.name}”")
    if await asyncio.to_thread(N.untrusted_refusal, str(net.network_address)):
        return known, [], []
    here = list(dict.fromkeys(e["host"] for e in whole if e.get("host") and _holds(net, e.get("at"))))[:ASKED_MAX]

    async def ask(name: str) -> Tuple[str, Optional[List[Any]]]:
        try:
            host = await asyncio.to_thread(H.pick, name, owner, admin=admin)
            got = await asyncio.gather(*(H.diagnose(host, verb) for verb in ("neighbours", "leases")))
        except H.HostError:
            return name, None
        if got[0].get("error"):
            return name, None
        # A neighbour that never answered (FAILED, INCOMPLETE) is an address somebody asked for, not one in use.
        lines = [line for line in str(got[0].get("output") or "").splitlines() if not re.search(r"\b(FAILED|INCOMPLETE)\b|incomplete", line)]
        return name, addresses_in("\n".join(lines + [str(got[1].get("output") or "")]), net)
    saw, not_asked = [], []
    if here:
        done, late = await asyncio.wait([asyncio.create_task(ask(n), name=n) for n in here], timeout=SECONDS)
        for t in late:
            t.cancel()
            not_asked.append(t.get_name())
        for t in done:
            name, seen = t.result()
            if seen is None:
                not_asked.append(name)
                continue
            saw.append(name)
            for ip in seen:
                known.setdefault(ip, f"seen by “{name}”")
    return known, sorted(saw), sorted(not_asked)


def free(net: Net, known: Iterable[Any], many: int = 5) -> List[Any]:
    """The first addresses nobody is known to use, after the ones a gateway
    usually has at the start."""
    have = set(known)
    first, last, n = usable(net)
    out: List[Any] = []
    at = first + (min(10, n // 8) if n > 16 else 0)
    while at <= last and len(out) < many:
        if at not in have:
            out.append(at)
        at += 1
    return out


async def about(raw: Any, whole: List[Dict[str, Any]], *, owner: Optional[str], admin: bool, parts: Any = None, sizes: Any = None) -> str:
    """What `infra addresses` answers: the sum, or who uses this network and what is free in it."""
    net = network(raw)
    from src import networks as N
    clash = []
    for n in await asyncio.to_thread(N.declared_networks, owner=owner):
        for c in n.cidrs:
            if c.version == net.version and c.overlaps(net):
                clash.append(f"“{n.name}” ({c}, {n.trust})")
    where = f"It overlaps networks the person already has: {', '.join(clash)}." if clash else ""
    if parts not in (None, "") or sizes not in (None, "", [], {}):
        used = sorted({ipaddress.ip_address(e["address"].strip("[]")) for e in whole if _holds(net, e.get("address"))})
        busy = f"{len(used)} thing{'s' if len(used) != 1 else ''} on the map already ha{'ve' if len(used) != 1 else 's'} an address in it." if used else ""
        return "\n".join(t for t in (plan(raw, parts=parts, sizes=sizes), where, busy) if t)
    known, saw, not_asked = await taken(net, whole, owner=owner, admin=admin)
    lines = [said(net) + ("" if not clash else f". That is {', '.join(clash)}")]
    if known:
        rows = sorted(known.items(), key=lambda r: int(r[0]))
        lines.append(f"Known to be used, {len(rows)}: " + ", ".join(f"{ip} ({who})" for ip, who in rows[:60]) + ("…" if len(rows) > 60 else "") + ".")
    else:
        lines.append("Nothing is known to use an address in it.")
    open_ = free(net, known)
    lines.append(("Not used as far as anything here knows: " + ", ".join(str(ip) for ip in open_) + ".") if open_ else "No address in it is free.")
    lines.append("Asked: the map" + (f", and what {', '.join(f'“{n}”' for n in saw)} spoke to or leased out lately" if saw else "") + "."
                 + (f" {', '.join(f'“{n}”' for n in not_asked)} did not answer." if not_asked else "")
                 + " A machine that is off, or a DHCP server's own range, does not show here: say so with the address you give.")
    return "\n".join(lines)


__all__ = ["AddressRefused", "about", "fit", "free", "network", "plan", "split", "taken", "usable", "wanted"]
