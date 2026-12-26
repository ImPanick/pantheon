# SPDX-License-Identifier: AGPL-3.0-or-later
"""The out-of-band network: what keeps it closed, and the one switch that stops
everything on it. `B2790`, `B2791`, `D-2026-12-25-20`.

The owner, 2026-12-25: *"we need to safeguard, label this network and inform
Apollo that this network is one of the highest privilege networks... and MUST be
safeguarded and protected with zero destructive commands unless backed up by
tested blast radius, and other failsafes..."*

An admin marks a network out-of-band in Settings → Networks (`networks.OOB`).
From then on nothing reaches it but a console a person set up
(`src/consoles.py`). The adversary is a model that was told, by a page or a
device's own banner, to go there some other way. What holds, strongest first:

  1. **The kernel**, for every command run in a workstation: the network gate
     and the VM host refuse the ranges in every network mode, root in there
     included (`workstation/netrules.closed_ruleset`). A workstation that can't
     hold them runs nothing (`workstation_access._sync_closed`).
  2. **No command on Pantheon's own machine** (`command_place`): that process
     has a route there and no kernel rule of ours in the way, so while a network
     is out-of-band the agent's commands run in a workstation or not at all.
  3. **Pantheon's own connections** are judged by the address they resolve to
     (`networks.untrusted_refusal`, `url_safety`).
  4. **By name**, here: a call that can run code or open a connection and names
     an address there is refused before it runs, and a change on a host in that
     network, or naming an address in it, is refused at the one door every fix,
     playbook, plan and Autopilot step goes through (`hosts.change`).

What this does not hold: a program an admin added that runs beside Pantheon (an
MCP server) and a host Pantheon signs in to can still open a connection there by
an address nobody sees written down. `firewall_words` says the rule to put on
the network itself, which is the wall that holds them, and `walls` says it is
not something Pantheon can check.
"""
from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import re
import socket
from typing import Any, Dict, List, Optional

from src import networks as N

logger = logging.getLogger(__name__)

#: Off until an admin turns it on: nothing opens a console before that.
ENABLED_SETTING = "consoles_enabled"
#: The stop: no console opens and an open one is closed, until a person lifts it.
HOLD_SETTING = "consoles_stopped"

#: How far Pantheon goes for gear that can't do better: "" not at all, "ssh" a
#: classical key exchange, "clear" that and Telnet. It allows nothing by itself:
#: a person says so for each thing as well (`consoles.save`).
OLD_GEAR_SETTING = "consoles_old_gear"
OLD_GEAR = ("", "ssh", "clear")

OFF = ("Consoles are off. An admin turns them on in Settings → Networks, under Out-of-band.")
STOPPED = ("Everything on the out-of-band network is stopped. A person starts it again in Settings → Networks, "
           "under Out-of-band.")

COMMANDS_REFUSAL = ("“{name}” is marked out-of-band, so commands run only in a workstation, where the kernel keeps "
                    "that network closed. This one would run on the machine Pantheon itself runs on, so it was not "
                    "run. An admin can turn the workstation on for this person in Settings → Workstation.")


def _setting(key: str) -> Any:
    from src.settings import get_setting
    return get_setting(key, False)


def enabled() -> bool:
    return _setting(ENABLED_SETTING) is True


def stopped() -> bool:
    """Whether everything there is stopped. Unreadable settings stop it."""
    try:
        return _setting(HOLD_SETTING) is not False
    except Exception:  # noqa: BLE001
        logger.warning("could not read whether consoles are stopped; treating them as stopped", exc_info=True)
        return True


def refusal() -> Optional[str]:
    """Why no console may open now, or None."""
    if stopped():
        return STOPPED
    return None if enabled() else OFF


def old_gear() -> str:
    """One of `OLD_GEAR`; whatever else is stored is no."""
    level = _setting(OLD_GEAR_SETTING)
    return level if level in OLD_GEAR else ""


def marked() -> List[N.Network]:
    return N.oob_networks()


# ── by name ──────────────────────────────────────────────────────────────────

_V4ISH = re.compile(r"(?<![\w.])((?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+)){3})(?:/(\d{1,2}))?(?![\w]|\.\d)", re.I)
#: One number for a whole address, or two or three parts of one: only where an
#: address goes, since `3.14` and a build number are written the same way.
_SHORT = re.compile(r"(?://|@)((?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+)){0,2})(?![\w.])", re.I)
_WHOLE = re.compile(r"(?<![\w.])(0x[0-9a-f]{7,8}|\d{8,10})(?![\w.])", re.I)
_V6ISH = re.compile(r"(?<![\w:.])([0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?::?\d+\.\d+\.\d+\.\d+)?)(?:/(\d{1,3}))?(?![\w:])", re.I)
#: The private blocks whole, as every firewall rule and route writes them. A
#: range inside one is judged; the block itself names no network in particular.
_BLOCKS = {ipaddress.ip_network(n) for n in ("0.0.0.0/0", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                             "100.64.0.0/10", "::/0", "fc00::/7", "fe80::/10")}


def _number(digits: str) -> int:
    """What a run of digits says, or more than any address holds."""
    digits = digits.lstrip("0") or "0"
    return int(digits) if len(digits) <= 10 else 2 ** 32


def _named_nets(text: str) -> List[Any]:
    """Every address and range `text` writes, in any spelling a program would
    read as one."""
    out: List[Any] = []

    def add(address: str, bits: Optional[str]) -> None:
        try:
            net = ipaddress.ip_network(f"{address}/{bits}" if bits else address, strict=False)
        except ValueError:
            return
        mapped = getattr(net.network_address, "ipv4_mapped", None)
        out.append(ipaddress.ip_network(mapped) if mapped is not None else net)

    def aton(token: str, bits: Optional[str] = None) -> None:
        try:
            add(socket.inet_ntoa(socket.inet_aton(token)), bits)
        except (OSError, ValueError):
            pass        # no address after all

    for m in _V4ISH.finditer(text):
        aton(m[1], m[2])                        # leading zeros read as octal, as libc does
        plain = ".".join(str(_number(p)) for p in m[1].split(".") if p.isdigit())
        if plain.count(".") == 3:
            add(plain, m[2])                    # …and as decimal, as most else does
    for pattern in (_SHORT, _WHOLE):
        for m in pattern.finditer(text):
            token = m[1]
            if token.isdigit() and _number(token) < 2 ** 32:
                add(str(ipaddress.ip_address(_number(token))), None)
            else:
                aton(token)
    for m in _V6ISH.finditer(text):
        add(m[1], m[2])
    return [n for n in out if n not in _BLOCKS]


def named_nets(text: Any, nets: List[N.Network]) -> List[N.Network]:
    """Which of `nets` have an address, a range or a listed host in `text`."""
    if not nets or not text:
        return []
    said = str(text).casefold()
    addresses = _named_nets(said)

    def named(net: N.Network) -> bool:
        return any(any(a.version == c.version and a.overlaps(c) for c in net.cidrs) or str(a.network_address) in net.hosts
                   for a in addresses) \
            or any(re.search(rf"(?<![\w.-]){re.escape(host)}(?![\w-]|\.\w)", said) for host in net.hosts)
    return [net for net in nets if named(net)]


def named_in(text: Any) -> Optional[str]:
    """The out-of-band network `text` names an address, range or listed host
    of, or None."""
    return next((net.name for net in named_nets(text, marked())), None)


def _refused(name: str) -> str:
    return (f"This names an address in “{name}”, an out-of-band network: consoles and management controllers, the "
            "highest privilege here. Nothing goes there from a command, a page or another tool. Look at a thing "
            "there with `infra read` and its console; changing one goes through a rehearsed `infra change`.")


def call_refusal(tool: Any, content: Any) -> Optional[str]:
    """The sentence refusing a tool call that names an address there and could
    connect to it, or None. Blocking: it reads settings."""
    shut = [n for n in N.declared_networks() if n.apart and n.closed and n.trust != N.OOB]      # `B2797`
    if not isinstance(tool, str) or tool == "infra" or not any(n.apart or n.trust == N.OOB for n in N.declared_networks()):
        return None
    if not _could_connect(tool):
        return None
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
    # A JSON argument can spell an address in escapes; it is read as the tool will.
    if "\\u" in text or "\\/" in text:
        try:
            text = text + "\n" + json.dumps(json.loads(text), ensure_ascii=False)
        except ValueError:
            pass        # not JSON: read as it stands
    name = named_in(text)
    if name:
        return _refused(name)
    from src import zones
    edge = zones.gear_refusal(tool, text) if tool != "host" else None        # `B2789`
    if edge:
        return edge
    # A host change is held to the drawing where it runs (`zones.host_refusal`),
    # since a rule about a zone has to name it.
    zone = next(iter(named_nets(text, shut)), None) if tool != "host" else None
    return (f"This names an address in “{zone.name}”, a zone kept apart that Apollo is not let into. The person can let it in: choose "
            f"“{zone.name}” on the Network page and turn on “Apollo may go there”. Changing a thing there is `infra change`."
            ) if zone else None


def _could_connect(tool: str) -> bool:
    from src.tool_capabilities import ToolEffect, capabilities_for_tool, widest_reach
    if tool.startswith("mcp__") or tool == "host" or not capabilities_for_tool(tool).known:
        return True
    return bool(widest_reach(tool) & {ToolEffect.EXECUTE_CODE, ToolEffect.BROKERED_NETWORK_READ,
                                      ToolEffect.NETWORK_EGRESS})


def host_in(host: Dict[str, Any]) -> Optional[str]:
    """The out-of-band network a host is in, whatever its way in makes of the
    address, and where a name leads now. Blocking: it may ask DNS."""
    if not marked():
        return None
    from src.infra import _host_address
    at = _host_address(host)
    if not at:
        return None             # it dials in, and is nowhere Pantheon connects to
    found = [at]
    try:
        ipaddress.ip_address(at)
    except ValueError:
        with contextlib.suppress(OSError, UnicodeError):        # no such name is no such place
            found += [str(a[4][0]) for a in socket.getaddrinfo(at, None)]
    return N.oob_network_of(*found)


def look_refusal(host: Dict[str, Any]) -> Optional[str]:
    """Why nothing of Pantheon's connects to `host` at all, or None. Blocking."""
    where = host_in(host)
    return (f"“{host.get('name') or host.get('address')}” is in “{where}”, an out-of-band network. Nothing connects there but its "
            "console, which a person sets up on the Network page.") if where else None


def host_refusal(host: Dict[str, Any], command: str, *, planned: str = "") -> Optional[str]:
    """Why a change may not run on `host`: it is in an out-of-band network
    itself, or the command names an address in one. A plan the person said yes to
    (`planned`: its "step", or the way "back") may close it further
    (`zones.only_closes`). Blocking."""
    if not marked():
        return None
    where = host_in(host)
    if where:
        return (f"“{host.get('name')}” is in “{where}”, an out-of-band network. Nothing there is changed over host "
                "access; use its console on the Network page.")
    name = named_in(command)
    if planned == "back":       # it opens what its own step closed and no more (`zones.judge`)
        return None
    if name and planned:
        from src.zones import only_closes
        name = None if only_closes(command) else name
    return _refused(name) if name else None


def commands_refusal() -> Optional[str]:
    """Why a command may not run on Pantheon's own machine now, or None."""
    nets = marked()
    return COMMANDS_REFUSAL.format(name=nets[0].name) if nets else None


# ── the switches and the mark are a person's ─────────────────────────────────

def _marks(networks: Any) -> List[Any]:
    if isinstance(networks, str):
        try:
            networks = json.loads(networks)
        except ValueError:
            networks = []
    return sorted((str(n.get("name") or "").strip(), sorted(map(str, n.get("cidrs") or [])),
                   sorted(map(str, n.get("hosts") or [])), n.get("enabled", True) is not False, n.get("trust") == N.OOB,
                   sorted(map(str, n.get("to") or [])), sorted(map(str, n.get("from") or [])), n.get("apollo") is True)
                  for n in networks if isinstance(n, dict) and (n.get("trust") == N.OOB or n.get("apart") is True)) \
        if isinstance(networks, list) else []


def person_only(key: str, value: Any) -> Optional[str]:
    """Why only a person at a screen may store `value`: it opens, or moves, what
    this module closes. Marking a network and stopping everything are anyone's
    who may write settings; None for those, for what is so already, and for every
    other key."""
    if key == HOLD_SETTING and value is False and stopped():
        return "Only a person starts the out-of-band network again, in Settings → Networks."
    if key == ENABLED_SETTING and value is True and not enabled():
        return "Only a person turns consoles on, in Settings → Networks."
    if key == OLD_GEAR_SETTING and (value not in OLD_GEAR or OLD_GEAR.index(value) > OLD_GEAR.index(old_gear())):
        return "Only a person lets old gear be reached in an older way, in Settings → Networks."
    if key == "networks":
        from src.settings import get_setting
        wanted = _marks(value)
        if any(m not in wanted for m in _marks(get_setting("networks", []))):
            return ("Only a person changes, turns off or removes an out-of-band network or a zone kept apart, on the Network page "
                    "or in Settings → Networks.")
        if _opened(value):
            return "Only a person draws a line into or out of a zone kept apart, on the Network page."
        if _over(value) != _over(get_setting("networks", [])):
            return ("Only a person changes which network an address or a thing in a zone kept apart counts as, on the Network page or in "
                    "Settings → Networks.")
    return None


def _over(networks: Any) -> List[Any]:
    """What else in the list holds part of a guarded zone's range, in order, and
    which things were put where: either could make a zone count as another."""
    raw = networks
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = []
    nets = [n for n in raw or [] if isinstance(n, dict)] if isinstance(raw, list) else []

    def ranges(n: Dict[str, Any]) -> List[Any]:
        out = []
        for c in n.get("cidrs") or []:
            try:
                out.append(ipaddress.ip_network(str(c).strip(), strict=False))
            except ValueError:
                continue        # `networks.validate_networks` refuses the list for it
        return out
    guarded = [n for n in nets if n.get("trust") == N.OOB or n.get("apart") is True]
    walls = [c for n in guarded for c in ranges(n)]
    hosts = {str(h).lower() for n in guarded for h in n.get("hosts") or []}
    return [(str(n.get("name")), sorted(str(c) for c in ranges(n) if any(c.version == w.version and c.overlaps(w) for w in walls)),
             sorted(h for h in map(str, n.get("hosts") or []) if h.lower() in hosts or any(
                 a.version == w.version and a.overlaps(w) for a in _named_nets(h.lower()) for w in walls)),
             sorted(map(str, n.get("things") or [])))
            for n in nets if n in guarded or n.get("things") or any(
                c.version == w.version and c.overlaps(w) for c in ranges(n) for w in walls)
            or any(h.lower() in hosts or any(a.version == w.version and a.overlaps(w) for a in _named_nets(h.lower()) for w in walls)
                   for h in map(str, n.get("hosts") or []))]


def _opened(networks: Any) -> bool:
    """Whether a list lets more across a zone's edge than the stored one, from
    the other end of the line."""
    from src.settings import get_setting
    from src.zones import may

    def lines(raw: Any) -> set:
        raw = json.loads(raw) if isinstance(raw, str) else raw
        nets = [N.Network(name=n.get("name"), trust=n.get("trust") or N.DEFAULT_TRUST, **N._zone_fields(n))
                for n in raw or [] if isinstance(n, dict) and n.get("name")]
        return {(a.name, b.name) for a in nets for b in nets if (a.apart or b.apart) and a.name != b.name and may(a, b)}
    try:
        return bool({p for p in lines(networks) if {n for n in p} & {m[0] for m in _marks(get_setting("networks", []))}}
                    - lines(get_setting("networks", [])))
    except ValueError:
        return True


# ── what holds it, said plainly ──────────────────────────────────────────────

def firewall_words() -> str:
    return ("On your router or switch, let only the machine Pantheon runs on reach this network, on the ports your consoles use, and "
            "nothing in this network start a connection out of it.")


def walls(daemon: Optional[Dict[str, Any]], *, station: bool) -> List[Dict[str, Any]]:
    """What keeps the marked networks closed, one line a wall: `holds` is True,
    False, or None where Pantheon can't know. `daemon` is `sync_config`'s
    answer, or None when the workstation did not give one."""
    held = (daemon or {}).get("closed_held_by")
    if not station:
        first = {"what": "Commands Apollo runs", "holds": True,
                 "says": "None run while a network is out-of-band: there is no workstation, and Pantheon's own machine "
                         "is not used for them."}
    elif held in ("host", "accounts"):
        first = {"what": "Commands Apollo runs", "holds": True,
                 "says": "The kernel refuses this network to everything in the workstation"
                         + (", root included." if held == "host" else ", where sudo is off.")}
    else:
        first = {"what": "Commands Apollo runs", "holds": True,
                 "says": "None run until the workstation can keep this network closed: "
                         "rebuild it with docker compose up -d --build."}
    return [first,
            {"what": "Pages, services and tools", "holds": True,
             "says": "Pantheon opens no connection there, and refuses a call or a change that names an address in it."},
            {"what": "Programs you added, and your other machines", "holds": None,
             "says": "Pantheon can't hold these. " + firewall_words()}]


__all__ = ["ENABLED_SETTING", "HOLD_SETTING", "OLD_GEAR", "OLD_GEAR_SETTING", "call_refusal", "commands_refusal", "enabled", "firewall_words",
           "host_in", "host_refusal", "look_refusal", "marked", "named_in", "named_nets", "old_gear", "person_only", "refusal", "stopped", "walls"]
