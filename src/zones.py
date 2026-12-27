# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zones: the networks a person draws and names on the Network page, what may talk
to what, and Apollo held to that. `B2797`-`B2799`, `D-2026-12-25-22`.

The owner, 2026-12-25: *"need to be able to build the network stuff around adding
additional labeled networks... so we have isolated zones like DMZ"*. A zone is a
network (`src/networks.py`), whatever it is called: there is no list of kinds and
nothing here knows a DMZ from a lab. One *kept apart* lets nothing cross its edge
but where a line is drawn, and a line goes one way: the end it starts from may
open connections, and answers come back.

THE DRAWING IS THE RULE. The adversary is a plan that quietly joins two zones,
because a model was told to or did not think of it. So:

  1. a command, or a request, on a thing in one zone that names an address in
     another the drawing does not join is refused before a card is shown
     (`judge`), and refused again at the door every fix, playbook and Autopilot
     step goes through (`host_refusal`);
  2. a change to a firewall, a route or a VLAN that would let one zone into
     another the drawing does not join is refused the same way, and one that
     opens a path the drawing has, or that can't be read to the end, says so on
     the card. The person draws the line first; no agent can (`oob.person_only`);
  3. a zone Apollo is not let into is closed to Pantheon's own connections and,
     by the kernel, to every command in a workstation (`networks.closed_ranges`).

THE DRAWING IS WHAT THE PERSON WANTS (`B2788`). The same day: *"The moment that
gets drawn, Apollo should verify the change, and then make the change where
applicable"*, and, asked how: *"Wait for my Go"*, *"these are protected and rule
based boundaries. They shouldnt be auto-piloted"*. So `difference` says what is
drawn and not known to be so, and each zone shows it until it is; Apollo turns it
into one plan, and only a person's yes to that plan runs it. No other door makes a
change to an edge: a fix, a playbook, Autopilot and a host that lets plans run
anything as root are refused one (`host_refusal`), and so is every other tool that
names the gear the edges are on (`gear_refusal`).

WHAT IT IS NOT. A drawing is not a wall. What keeps two zones apart is the
person's own firewall, router and switches; Pantheon reads what it is asked to
run, and a script on a machine can do what its text does not show. `check` tries
the lines from machines Apollo is let into, changes nothing, and says what got
through; `WALLS` is said beside every zone.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from src import networks as N

logger = logging.getLogger(__name__)

NAME_MAX = 40
THINGS_MAX = 300
INTERNET = N.OUTSIDE
#: Everything that can reach the machine a rule is on.
ANY = "any"

WALLS = ("Pantheon holds Apollo to these lines. What keeps the zones apart for everything else is your own firewall, router "
         "and switches; “Check it” tries them.")


class ZoneRefused(ValueError):
    """A sentence for the person."""

    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence, self.status = sentence, status


# ── what may talk to what ────────────────────────────────────────────────────

def _joined(zone: N.Network, own: Iterable[str], other: Optional[N.Network], others: Iterable[str]) -> bool:
    """Whether a line on either end lets this through the edge of `zone`. A
    person's own network can't open one an admin keeps apart."""
    if (other.name if other else INTERNET) in own:
        return True
    return other is not None and zone.name in others and (zone.person or not other.person)


def may(a: Optional[N.Network], b: Optional[N.Network]) -> bool:
    """Whether the drawing lets something in `a` start a connection to `b`. None
    is everywhere that is in no network."""
    if a is not None and b is not None and a.name == b.name:
        return True
    if any(n is not None and n.trust == N.OOB for n in (a, b)):
        return False
    return all((a is None or not a.apart or _joined(a, a.to, b, b.of if b else ()),
                b is None or not b.apart or _joined(b, b.of, a, a.to if a else ())))


def kept_apart(nets: Iterable[N.Network]) -> List[N.Network]:
    return [n for n in nets if n.apart or n.trust == N.OOB]


def _called(net: Optional[N.Network]) -> str:
    return f"“{net.name}”" if net else "the internet"


def _guarded_first(nets: Iterable[N.Network]) -> List[N.Network]:
    """A range two networks hold is the one's that is kept apart."""
    return sorted(nets, key=lambda n: not (n.apart or n.trust == N.OOB))


def of(address: Any, nets: Iterable[N.Network], entry_id: str = "") -> Optional[N.Network]:
    """The network a thing is in: by its address, or, for one that has none in any
    of them, where the person put it."""
    nets = _guarded_first(nets)
    return (next((n for n in nets if address and n.contains(str(address))), None)
            or next((n for n in nets if entry_id and entry_id in n.things), None))


# ── what a change would do to it ─────────────────────────────────────────────

#: What a change to a filter, a route, a link, a tunnel or a port's VLAN is
#: written with, whatever makes it. Words every system has, never one product's.
_FILTERS = re.compile(
    r"firewall|\b(ip6?tables|nft(ables)?|ufw|pfctl|ipset|ebtables|ipfw|acls?|access-(list|group|lists|class)|nat|dnat|snat|masquerade|"
    r"routes?|routing|vlans?|trunk|bridge|port[ _-]?forward\w*|forward(ing)?|ip_forward|filter|permit|deny|"
    r"security[-_ ]groups?|polic(y|ies)|networkpolic(y|ies)|zones?|isolat\w+|vlan_?(id|aware|filtering)|pvid|switchport|"
    r"docker\s+network|firewalld|netfilter|net\d+|shorewall|csf|apf|(nf|ip|ip6)_tables|"
    r"wg(-quick)?|wireguard|swanctl|ipsec|strongswan|openvpn|tailscale|zerotier-cli|netplan|nmcli|nmstatectl|ifup|ifdown|ifconfig|"
    r"ifreload|brctl|ovs-\w+|networking|networkd|networkmanager|vtysh|frr|bird|uci|attach-interface|detach-interface|"
    r"vconfig|tc)\b|\btag=\d|--net(work)?[= ]|/etc/sysctl|/proc/sys/net|"
    r"\bip( -[^ ]+)* (r|ro|route|rule)\b|\bset\s+interfaces?\b|"
    r"\bip( -[^ ]+)* (a|addr|address|l|link|netns|tunnel|tun|tuntap|n|neigh|xfrm) (a|add|d|del|delete|change|replace|flush|set|exec)\b|"
    r"/etc/(network|netplan|sysconfig/network\S*|systemd/network|iproute2)\b", re.I)
#: What lets through, whatever else the words around it say.
_LETS = re.compile(r"\b(allow|accept|permit|pass|masquerade|[ds]nat|redirect|port[ _-]?forward\w*|ip_forward|trunk|tagged|"
                   r"peer|advertise\S*)\b|\b(route|rule|r|ro)\s+(add|replace|append)\b|\bip route \d", re.I)
_BLOCKS = re.compile(r"\b(drop|deny|reject|block|blackhole|prohibit|unreachable|isolate\w*)\b", re.I)
_TAKES_OFF = re.compile(r"(?<!\S)(?-i:-[DFXZ])\b|--(delete|flush|remove\S*)\b|\b(flush|delete|del|remove|disable|stop|mask|down|reset|clear|no|"
                        r"off|false|undo)\b", re.I)
#: Rules that can only close, whole and in their own order of words. What is
#: written any other way is not said to close anything.
_WORDS = r"[\w.:,/\[\]+-]+"
_ONLY_CLOSES = tuple(re.compile(p, re.I) for p in (
    # One more rule that drops, or one less that accepts.
    rf"ip6?tables(?: -w)?(?: -t filter)? (?:-A|-I|--append|--insert) \w+(?: \d+)?(?: {_WORDS})* (?:-j|--jump) (?:DROP|REJECT)(?: --reject-with {_WORDS})?",
    rf"ip6?tables(?: -w)?(?: -t filter)? (?:-D|--delete) \w+(?: {_WORDS})+ (?:-j|--jump) ACCEPT",
    r"ip6?tables(?: -w)? (?:-P|--policy) \w+ DROP",
    rf"nft (?:add|insert) rule(?: {_WORDS})+ (?:drop|reject)(?: with {_WORDS}(?: {_WORDS})*)?",
    rf"ufw(?: route)?(?: insert \d+)? (?:deny|reject)(?: {_WORDS})*", rf"ufw(?: route)? delete allow(?: {_WORDS})+",
    rf"firewall-cmd(?: --(?:permanent|zone={_WORDS}))* --remove-(?:service|port|source|forward-port|masquerade|interface)(?:={_WORDS})?(?: --permanent)?",
    rf"ip(?: -[46])? route (?:add|replace) (?:blackhole|unreachable|prohibit) {_WORDS}",
    # An access list, as most switches and routers write one, and pf's.
    rf"(?:\d+ )?deny(?: {_WORDS})+", rf"access-list {_WORDS}(?: extended| line \d+)* deny(?: {_WORDS})+", rf"no (?:\d+ )?permit(?: {_WORDS})+",
    rf"(?:rule \d+ )deny(?: {_WORDS})+", rf"block(?: {_WORDS})+"))
#: In a request's body: what a rule does, and whether it counts.
_BODY = re.compile(r"\{\s*[\"']|\[\s*\{")
_DOES = re.compile(r"[\"'](?:rule_?)?(?:action|type|target|verdict|disposition|policy|permission)[\"']\s*:\s*[\"'](\w+)[\"']", re.I)
_COUNTS = re.compile(r"[\"'](?:enabled?|disabled?|active|inverse|invert|not|negate\w*|\w+_not|\w+_negate)[\"']\s*:\s*(?:true|[\"']?(?:1|yes|on)\b|false|[\"']?(?:0|no|off)\b)", re.I)
#: Words a person wrote beside a rule: no part of what it does.
_REMARKS = re.compile(r"(?:(?:-m\s+comment\s+)?--comment|--log-prefix|\blog\s+prefix|\bcomment|\bdescription|\bdescr|\bremark|\blabel)\s+"
                      r"(\"(?:[^\"\\]|\\.)*\"|'[^']*'|\S+)"
                      r"|([\"'](?:comment|descr\w*|note|notes|name|label|title|log\w*)[\"']\s*:\s*)(\"(?:[^\"\\]|\\.)*\"|\w+)", re.I)
#: A command that only reads, and starts no connection.
_PLAIN = r"[^;&|`$<>\n\r]*$"
_READS = re.compile(r"^\s*(sudo\s+(-n\s+)?)?(?:(cat|ls|grep|head|tail|ss|stat|test|less|wc|diff)\b|"
                    r"ip\s+(-(br|brief|4|6|d|s|j|c)\s+)*\w+(\s+(show|list|get)\b|\s*$)|nft\s+(-[ajns]+\s+)*list\b|ip6?tables\s+(-[nvt]+\s+(filter\s+|nat\s+)?)*(?-i:-[LS])\b(?!.*\s(?-i:-[A-KM-RT-Z])\b)|"
                    r"ufw\s+(status|show)\b|wg\s*(show\b|$)|nmcli\s+(-\S+\s+)*((dev|device|con|connection|general)\s*)?(status|show)\b|"
                    r"bridge\s+\w+\s+show\b|sysctl\s+(-n\s+|-a\s*)?[\w.]*$|systemctl\s+(status|is-active|is-enabled|show|cat)\b|"
                    r"docker\s+network\s+(ls|inspect)\b)" + _PLAIN, re.I)
#: What goes somewhere by itself, where a command stands. `_CONNECTS` below is
#: wider, for a command that names an address in passing.
_GOES = re.compile(r"(?:^|[;&|(`]|\b(?:sudo|exec|xargs|env|nohup|time|timeout [^ ]+) ) *(?:-[^ ]+ |\w+=[^ ]* )*(?:/[^ ]*/)?"
                   r"(curl|wget|https?|ssh|sshpass|scp|sftp|rsync|ftp|tftp|nc|ncat|netcat|socat|telnet|ping6?|traceroute|tracepath|mtr|nmap|"
                   r"arping|smbclient|openssl|snmp\w+|ipmitool|racadm|expect)\b", re.I)
#: A command whose text does not say what it runs.
_HIDDEN = re.compile(r"\bbase(64|32)\s+(-\w*d|--decode)|\bxxd\s+-\w*r|\beval\b|\$'|\|\s*(sudo\s+)?(ba|z|da|k)?sh\b|"
                     r"(?:^|[;&|(]|\bsudo\s)\s*[^\s=;&|]*\$|\bprintf\b.*\\[x0-7]", re.I)
#: What starts a connection to an address it names. Another command may only
#: write one down (a DHCP server's own file), and is shown and not refused.
_CONNECTS = re.compile(r"\b(curl|wget|https?|ssh|scp|sftp|rsync|ftp|tftp|nc|ncat|netcat|socat|telnet|ping6?|traceroute|tracepath|mtr|"
                       r"nmap|arping|dig|nslookup|host|mount|smbclient|mysql|psql|mongo(sh)?|redis-cli|openssl|git|docker|kubectl|"
                       r"rclone|restic|borg|iperf3?|snmp\w+|ldapsearch|proxy_pass|upstream|connect\w*)\b|://|/dev/(tcp|udp)/|"
                       r"(\d|\]):\d{1,5}\b|\bto\s+[\d\[]", re.I)
_ADDRESS = re.compile(r"(?<![\w.:])(?P<a>(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?:\s+(?:0|255)\.\d{1,3}\.\d{1,3}\.\d{1,3})?"
                      r"|[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?:/\d{1,3})?|any\b|anywhere\b)", re.I)
_FROM = re.compile(r"(?:(?<!\S)-s|--source|saddr|\bfrom|src|source)\W{0,4}(?:(?:net|address|ip|host|addr|zone|network)\b\W{0,4})?!?\s*$", re.I)
_TO = re.compile(r"(?:(?<!\S)-d|--destination|--to-destination|daddr|\bto|dst|dest|destination|target)\W{0,4}"
                 r"(?:(?:net|address|ip|host|addr|zone|network)\b\W{0,4})?!?\s*$", re.I)


def _net(text: str) -> Any:
    """What one written address stands for: a range, or ANY."""
    first, _, mask = text.partition(" ")
    if first.lower().startswith("any"):
        return ANY
    if mask.strip():
        mask = mask.strip()
        if mask.startswith("0."):      # a wildcard mask, the way an access list writes it
            mask = ".".join(str(255 - int(p)) for p in mask.split("."))
        first = f"{first}/{mask}"
    try:
        return ipaddress.ip_network(first, strict=False)
    except ValueError:
        return None


def _zone_of(net: Any, nets: List[N.Network]) -> Any:
    """The network a written range is in; ANY when it holds more than one; None
    for the internet; or the range itself, for a private one nobody named."""
    if net is ANY or net.prefixlen == 0:
        return ANY
    nets = _guarded_first(nets)
    for n in nets:
        if str(net.network_address) in n.hosts and net.num_addresses == 1:
            return n
        if any(net.version == c.version and net.subnet_of(c) for c in n.cidrs):
            return n
    if any(net.version == c.version and net.overlaps(c) for n in nets for c in n.cidrs):
        return ANY
    return None if net.is_global else net


def _clauses(text: str) -> List[str]:
    """Each rule of its own, as a shell reads it: without its remarks, one space
    between words, and no quote or backslash inside one. A request's body stays whole."""
    text = _REMARKS.sub(lambda m: (m[2] + '""') if m[2] else " ", text)
    if _BODY.search(text):
        return [" ".join(text.split())]
    text = re.sub(r"\\(.)", r"\1", text)
    return [" ".join(c.replace('"', "").replace("'", "").split()) for c in re.split(r"[\n;]|&&|\|\|", text) if c.strip()]


def _ends(clause: str, nets: List[N.Network]) -> Tuple[List[Any], List[Any]]:
    """The two ends a rule names, `(from, to)`: by the word in front of each, or,
    with none, the first is where it comes from."""
    starts, goes, plain = [], [], []
    for m in _ADDRESS.finditer(clause):
        net = _net(m["a"])
        if net is None:
            continue
        before = clause[max(0, m.start() - 40):m.start()]
        if re.search(r"\b(via|gw|gateway|next-?hop)\W{1,4}$", before, re.I):
            continue                # what it goes through is no end of it
        zone = _zone_of(net, nets)
        (goes if _TO.search(before) else starts if _FROM.search(before) else plain).append(zone)
    if len(plain) > 1 and not starts and not goes:
        return plain[:1], plain[1:]
    # One word says which end the marked ones are; what is left is the other.
    return (starts or (plain if goes else [])), (goes or (plain if not goes else []))


def _is_filter(clause: str) -> bool:
    """Whether this changes what may go where: by its words, or, for a request's
    body, by saying what is done between two ends."""
    if re.search(r"\bsysctl\b", clause, re.I) and re.search(r"-p\b|--(?:load|system)\b|\bnet[./]", clause, re.I):
        return True
    return bool(_FILTERS.search(clause) or _BODY.search(clause) and (
        any(_BLOCKS.fullmatch(d) or _LETS.fullmatch(d) for d in _DOES.findall(clause))
        or re.search(r"[\"'](?:source|src)\w*[\"']", clause, re.I) and re.search(r"[\"'](?:dest|dst)\w*[\"']", clause, re.I)))


def _verdict(clause: str) -> str:
    """What a filter's change does: `closes` only when it is one of the rules that
    can do nothing else, `opens`, or `unclear`, for the person to look at."""
    if _BODY.search(clause):
        does = [d.lower() for d in _DOES.findall(clause)]
        gone = re.match(r"DELETE\b|\w+\b[^{]*\b(?:del|delete|remove|toggle|disable)", clause, re.I)
        if does and all(_BLOCKS.fullmatch(d) for d in does) and not _COUNTS.search(clause) \
                and re.match(r"(?:POST|PUT)\b", clause, re.I) and not gone:
            return "closes"
        return "opens" if gone and _BLOCKS.search(clause) or any(_LETS.fullmatch(d) for d in does) or _LETS.search(clause) or not _BLOCKS.search(clause) else "unclear"
    rule = re.sub(r"^(?:sudo (?:-n )?)?(?:/\S*/)?", "", clause)
    if any(p.fullmatch(rule) for p in _ONLY_CLOSES) and len(re.findall(r"(?:^| )(?:-j|--jump)(?= )", rule)) < 2 \
            and not (rule.lower().startswith("nft") and re.search(r"\b(accept|jump|goto|return|[ds]nat|redirect|masquerade|not)\b", rule, re.I)):
        return "closes"
    off, blocks, lets = bool(_TAKES_OFF.search(clause)), bool(_BLOCKS.search(clause)), bool(_LETS.search(clause))
    if lets and not off or off and blocks or not off and not blocks:
        return "opens"
    return "unclear"


def _word(end: Any) -> str:
    return "anything" if end is ANY else _called(end) if end is None or isinstance(end, N.Network) else f"{end}, which is in no zone"


LOOK = "Pantheon can't tell from it what it opens, so look at it yourself."


def filter_change(text: str, nets: List[N.Network], closed: Iterable[Tuple[str, str]] = ()) -> Dict[str, Any]:
    """What a firewall, route or VLAN change in `text` does to the zones:
    `{"refused": sentence | None, "says": [lines for the card], "edge": bool,
    "closes": [(from, to)]}`. `edge`: it is a change to one, or can't be told not to
    be. `closed`: what the step it takes back closes, which it may open again."""
    out: Dict[str, Any] = {"refused": None, "says": [], "edge": False, "closes": []}
    guarded, closed = kept_apart(nets), set(closed)
    if not guarded:
        return out
    blind = False
    for clause in _clauses(text):
        if not _is_filter(clause) or _READS.match(clause):
            continue
        out["edge"] = True
        starts, goes = _ends(clause, nets)
        verdict = _verdict(clause)
        if verdict != "closes" and re.search(r"(?<!\S)!|\bnot\b", clause):
            verdict = "unclear" if verdict != "opens" else verdict
        ends = [(a, b) for a in starts or [ANY] for b in goes or [ANY]
                if a is not b and any(isinstance(z, N.Network) and z in guarded for z in (a, b))]
        if not ends:
            by_name = next((z for z in guarded if re.search(rf"(?<![\w-]){re.escape(z.name)}(?![\w-])", clause, re.I)), None)
            if verdict != "closes" and by_name:
                out["says"].append(f"Changes what goes in or out of {_called(by_name)}. {LOOK}")
            elif verdict != "closes":
                blind = blind or not (starts or goes) or ANY in starts + goes or verdict == "unclear"
            continue
        for a, b in ends:
            pair = (_word(a), _word(b))
            if verdict == "closes":
                out["closes"].append(pair)
                out["says"].append(f"Closes {pair[0]} to {pair[1]}.")
                continue
            if pair in closed:
                out["says"].append(f"Opens {pair[0]} to {pair[1]} again, which this plan closed.")
                continue
            held = next((z for z in (a, b) if isinstance(z, N.Network) and z.trust == N.OOB), None)
            if held:
                out["refused"] = (f"This would let something in or out of {_called(held)}, the out-of-band network, or can't be read as "
                                  "a rule that only closes it. No plan does that: a rule there may only close it.")
                return out
            if verdict == "unclear":
                out["says"].append(f"Changes a rule about {pair[0]} to {pair[1]}. {LOOK}")
            elif any(z is ANY or not (z is None or isinstance(z, N.Network)) for z in (a, b)):
                other = b if isinstance(a, N.Network) and a in guarded else a
                out["says"].append(f"Opens {pair[0]} to {pair[1]}. That is wider than your drawing" + (
                    "." if other is ANY else ": there is no line for it."))
            elif not may(a, b):
                out["refused"] = (f"This would open {_called(a)} to {_called(b)}, and the drawing has no line from "
                                  f"{_called(a)} to {_called(b)}. If the person wants that path, they draw the line on the "
                                  "Network page first.")
                return out
            else:
                out["says"].append(f"Opens {pair[0]} to {pair[1]}, as you drew it.")
    if blind:
        out["says"].append("Changes a filter, a route, a link or a VLAN and names no zone, so Pantheon can't tell what it opens. Look at "
                           "it yourself.")
    out["says"] = list(dict.fromkeys(out["says"]))
    return out


def crossing(homes: Iterable[Optional[N.Network]], text: str, nets: List[N.Network]) -> Tuple[Optional[str], List[str]]:
    """`(refused, lines for the card)` for what a thing in `homes` (where it is, and
    where it is drawn) runs: connecting to an address in a zone the drawing does not
    join it to is refused, and only naming one is said. A rule about both is
    `filter_change`'s."""
    homes, says = list(homes), []
    if not kept_apart(nets):
        return None, says
    from src import oob
    for clause in _clauses(text):
        # A rule that names two ends goes nowhere itself; `ssh` with one in it does.
        if _READS.match(clause) or _is_filter(clause) and not _GOES.search(clause):
            continue
        for net in oob.named_nets(clause, nets):
            if any(may(home, net) for home in homes):
                continue
            home = _called(homes[0]) if homes[0] else "a machine in no zone"
            if _CONNECTS.search(clause) or net.trust == N.OOB:
                return (f"This goes from {home} to {_called(net)}, and the drawing has no line for that. If the person wants that "
                        "path, they draw it on the Network page first."), []
            says.append(f"Names an address in {_called(net)}, which the drawing does not join to {home}.")
    return None, list(dict.fromkeys(says))


def _homes(thing: Dict[str, Any], nets: List[N.Network]) -> List[Optional[N.Network]]:
    """Where a thing is, and where the person drew it to be."""
    drawn = next((n for n in nets if thing["id"] in n.things), None)
    return [of(thing.get("at"), nets, thing["id"])] + ([drawn] if drawn else [])


#: Things an edge is made on.
GEAR = ("firewall", "router", "switch", "wifi")


def judge(acts: Iterable[Tuple[Dict[str, Any], str]], nets: List[N.Network], say: Callable[[Dict[str, Any]], str] = str
          ) -> Dict[int, List[str]]:
    """Hold a plan to the drawing: `acts` are its steps, each with its text.
    `{step's place: lines for the card}`, or `ZoneRefused`."""
    out: Dict[int, List[str]] = {}
    guarded = bool(kept_apart(nets))
    for n, (act, text) in enumerate(acts):
        thing = act.get("machine") or act["entry"]
        no, says = (None, []) if act.get("type") else crossing(_homes(thing, nets), text, nets)
        got = filter_change(text, nets)
        if no or got["refused"]:
            raise ZoneRefused(f"Step {n + 1}, on “{act['entry']['name']}”: {no or got['refused']}")
        out[n] = got["says"] + says
        if act.get("undo"):
            # The way back runs by itself, so what it opens is shown too.
            undone = say(act["undo"])
            back = filter_change(undone, nets, closed=got["closes"])
            no = None if act.get("type") else crossing(_homes(thing, nets), undone, nets)[0]
            if no or back["refused"]:
                raise ZoneRefused(f"The way back of step {n + 1}, on “{act['entry']['name']}”: {no or back['refused']}")
            out[n] += [f"If it is put back: {w[0].lower()}{w[1:]}" for w in back["says"] if w not in out[n]]
        if guarded and not out[n] and not got["edge"] and act["entry"].get("shown_kind") in GEAR and not _READS.match(text) \
                and not text.startswith("GET "):
            out[n] = [f"“{act['entry']['name']}” is a {act['entry']['shown_kind']}, which an edge of a zone may be on. Pantheon can't tell "
                      "from this whether it moves one."]
    return out


def _halves(command: str) -> Optional[Tuple[str, str]]:
    """What a command a machine puts back by itself does, and its undo; or the
    command alone. None for a wrapper that can't be read."""
    if not command.startswith("@"):
        return command, ""
    try:
        sent = json.loads(command.partition(" ")[2])
        return str(sent["do"]), str(sent.get("undo") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def only_closes(command: str) -> bool:
    """Whether every part of `command` that names an out-of-band address is a rule
    that closes it, and so may name it. An undo only puts back what was, on the
    machine itself, and was judged with its step (`_to_the_drawing`)."""
    from src import oob
    halves = _halves(command)
    return halves is not None and all(_is_filter(c) and _verdict(c) == "closes"
                                      for c in _clauses(halves[0]) if oob.named_nets(c, oob.marked()))


PLAN_IT = ("An edge of a zone is only ever changed by a plan the person says yes to, never by a fix, a playbook, a schedule or "
           "Autopilot. Make it one with `infra change`: its card shows what it opens and closes.")


def host_refusal(host: Dict[str, Any], command: str) -> Optional[str]:
    """`B2789`. Why a change outside a plan may not run on `host`: it touches an
    edge, may touch one, or goes across one."""
    if not kept_apart(N.declared_networks()):
        return None
    halves = _halves(command)
    if halves is None:
        return PLAN_IT
    return next((no for part in halves if part for no in [_part_refusal(host, part)] if no), None)


def _part_refusal(host: Dict[str, Any], command: str) -> Optional[str]:
    nets = N.declared_networks()
    if _READS.match(command):
        return None
    from src.infra import _host_address
    at = _host_address(host)
    no, says = crossing([of(at, nets)], command, nets)
    if no:
        return no
    got = filter_change(command, nets)
    if got["refused"]:
        return got["refused"]
    where = gear().get(_canonical(at))
    to = next((names_gear(c) for c in _clauses(command) if (_GOES.search(c) or _CONNECTS.search(c)) and names_gear(c)), None)
    if got["edge"] or says or where or to or _HIDDEN.search(command):
        about = where or to
        return (f"“{about}” is gear the edges of your zones are on. " if about and not got["edge"] else "") + PLAN_IT
    return None


_gear_cache: Dict[str, Any] = {}


def _canonical(address: Any) -> str:
    text = str(address or "").strip().lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(text)
        return str(getattr(ip, "ipv4_mapped", None) or ip)
    except ValueError:
        return text


def names_gear(text: str) -> Optional[str]:
    """The gear `text` names by its address, however that is spelt, or None."""
    from src import oob
    known = gear()
    if not known:
        return None
    low = text.lower()
    written = {str(n.network_address) for n in oob._named_nets(low) if n.num_addresses == 1}
    return next((name for address, name in known.items() if address in written
                 or not re.fullmatch(r"[\d.]+|[0-9a-f:]*:[0-9a-f:]*", address)
                 and re.search(rf"(?<![\w.-]){re.escape(address)}(?![\w-]|\.\w)", low)), None)


def gear() -> Dict[str, str]:
    """`{address: name}` of every firewall, router, switch and access point that a
    zone in force here may have its edge on: those on the maps of the install's
    admins and, in a person's run, on their own. Nobody else's map says it."""
    rows, admins = _all_gear()
    whose = {*admins, _state_key(N.bound_person(), admin=False)}
    return {address: name for account, address, name in rows if not admins or account in whose}


def _all_gear() -> Tuple[List[Tuple[str, str, str]], List[str]]:
    """`(account, address, name)` of all of it, and the admins' accounts (none where
    that can't be told, and then every map counts). Kept briefly."""
    import time
    if _gear_cache and time.monotonic() - _gear_cache["at"] < 20:
        return _gear_cache["got"]
    from core.database import InfraEntry, SessionLocal
    from src.infra import shown_kind
    db = SessionLocal()
    try:
        rows = [(r.account, _canonical(r.address), r.name) for r in db.query(InfraEntry).filter(InfraEntry.address != "").all()
               if shown_kind({"kind": r.kind, "name": r.name, "port": r.port, "inside": r.inside_id}, False) in GEAR]
    finally:
        db.close()
    from src.workstation_access import admin_accounts
    got = rows, admin_accounts()
    _gear_cache.update(at=time.monotonic(), got=got)
    return got


def gear_refusal(tool: str, text: str) -> Optional[str]:
    """`B2789`. Why a tool that can connect may not name `text`: it goes to gear an
    edge is on, where what it does could not be read (a shell with a login of its
    own, a browser's click). `infra` reads and changes it, where it can be."""
    if not kept_apart(N.declared_networks()):
        return None
    name = names_gear(text)
    return (f"This goes to “{name}”, gear the edges of your zones are on. Look at it with `infra read` or `host`, and change it "
            "with `infra change`, so the person sees what it opens and closes before it runs.") if name else None


def integration_refusal(method: str, url: str) -> Optional[str]:
    """`B2789`. Why a connected service may not be called: it is gear an edge is on,
    and this may change it."""
    if str(method or "GET").upper() in ("GET", "HEAD") or not kept_apart(N.declared_networks()):
        return None
    name = names_gear(str(url).partition("?")[0])
    return f"“{name}” is gear the edges of your zones are on. {PLAN_IT}" if name else None


def edge_said(zone: N.Network, nets: List[N.Network]) -> str:
    others = [n for n in nets if n.name != zone.name] + [None]
    out = [_called(n) for n in others if may(zone, n)]
    into = [_called(n) for n in others if may(n, zone)]
    return (f"From there, connections may start only to {', '.join(out) or 'nothing'}. Into it, only from "
            f"{', '.join(into) or 'nothing'}.")


def words(e: Dict[str, Any], nets: List[N.Network]) -> str:
    """What Apollo reads about the zone a thing is in."""
    zone = next((n for n in nets if e.get("network") and n.name == e["network"]["name"]), None)
    if zone is None or not zone.apart or zone.trust == N.OOB:
        return ""
    return (f"It is in “{zone.name}”, a zone kept apart. {edge_said(zone, nets)} Never plan a path the person did not draw; if one is needed, say "
            "which line they would draw." + ("" if zone.apollo else " Your own connections and commands don't go there."))


# ── drawing them ─────────────────────────────────────────────────────────────

def drawer(owner: Optional[str], *, admin: bool) -> str:
    """Whose list a zone drawn here goes in: the install's for an admin, a
    person's own where an admin lets people have them, or ""."""
    if admin:
        return "install"
    from src import person_networks as PN
    return "mine" if owner and PN.enabled() else ""


def listing(owner: Optional[str], *, admin: bool) -> List[Dict[str, Any]]:
    """Every network the person sees, as the map draws it, with every line on the
    end it leaves from."""
    nets = N.declared_networks(owner=owner)
    whose = drawer(owner, admin=admin)
    out = []
    for n in nets:
        ends = [(o.name, o) for o in nets if o.name != n.name] + [(INTERNET, None)]
        out.append({
            "name": n.name, "trust": n.trust, "cidrs": [str(c) for c in n.cidrs], "hosts": n.hosts, "mine": n.person,
            "yours": whose == ("mine" if n.person else "install"), "apart": n.apart, "apollo": not n.closed,
            "at": n.at, "things": n.things,
            "to": [name for name, o in ends if _line(n, o)],
            "from": [INTERNET] if _line(None, n) else []})
    return out


def _line(a: Optional[N.Network], b: Optional[N.Network]) -> bool:
    """Whether a line from `a` to `b` is drawn, and means something."""
    if not any(n is not None and n.apart for n in (a, b)) or any(n is not None and n.trust == N.OOB for n in (a, b)):
        return False
    return may(a, b)


def _change(owner: Optional[str], *, admin: bool, work: Callable[[List[Dict[str, Any]]], Any]) -> Any:
    """`work` on the stored list, held to every rule for one, and kept."""
    whose = drawer(owner, admin=admin)
    if not whose:
        raise ZoneRefused("An admin draws the zones here. They can let each person have their own in Settings → Networks.", 403)
    if whose == "mine":
        from core.database import SessionLocal
        from src import person_networks as PN
        db = SessionLocal()
        try:
            nets = PN.held(db, PN.account(owner))
            got = work(nets)
            PN.save(db, owner, nets)
            return got
        except PN.NetworksRefused as e:
            db.rollback()
            raise ZoneRefused(e.sentence, e.status) from None
        finally:
            db.close()
    from core.shared_store import holding
    from src import settings as S
    # From the read to the write, so a zone another tab, another admin or another
    # copy of Pantheon draws at the same moment is kept too.
    with holding(S.SETTINGS_FILE):
        S._invalidate_caches()
        settings = S.load_settings()
        nets = settings.get("networks")
        nets = json.loads(nets) if isinstance(nets, str) and nets.strip() else list(nets or [])
        got = work(nets)
        problems = N.validate_networks(nets)
        if problems:
            raise ZoneRefused(" ".join(problems))
        settings["networks"] = nets
        S.save_settings(settings)
    return got


def _find(nets: List[Dict[str, Any]], name: str) -> Dict[str, Any]:
    for n in nets:
        if str(n.get("name") or "").strip().lower() == str(name).strip().lower():
            return n
    raise ZoneRefused(f"“{str(name)[:60]}” is not a zone you can change here.", 404)


def _named(raw: Any) -> str:
    name = " ".join(str(raw or "").split())
    if not name or len(name) > NAME_MAX:
        raise ZoneRefused(f"Give the zone a name, up to {NAME_MAX} characters.")
    return name


def _ranges(raw: Any) -> List[str]:
    """Ranges as a person types them: `192.168.50.0/24`, `192.168.50.x`, more than
    one with a comma or a space."""
    parts = raw if isinstance(raw, list) else re.split(r"[\s,;]+", str(raw or ""))
    out = []
    for part in (str(p).strip() for p in parts):
        if not part:
            continue
        if part.endswith("::"):         # the first half of an IPv6 address, as the drawing guesses it
            part += "/64"
        m = re.fullmatch(r"((?:\d{1,3}\.){1,3})[x*]", part, re.I)
        if m:
            have = m[1].rstrip(".").split(".")
            part = ".".join(have + ["0"] * (4 - len(have))) + f"/{8 * len(have)}"
        try:
            out.append(str(ipaddress.ip_network(part, strict=False)))
        except ValueError:
            raise ZoneRefused(f"“{part[:60]}” is not a range of addresses. One looks like 192.168.50.0/24.") from None
    return list(dict.fromkeys(out))


def _spot(raw: Any) -> Optional[List[int]]:
    try:
        return [round(float(raw[0])), round(float(raw[1]))]
    except (TypeError, ValueError, IndexError, KeyError, OverflowError):
        return None


#: How a zone is kept, as its details offer it: a network like any other, one
#: with an edge, or the one the consoles are on.
KEPT = ("open", "apart", "out-of-band")


def _keep(net: Dict[str, Any], kept: Any) -> None:
    if kept not in KEPT:
        raise ZoneRefused(f"A zone is kept {', '.join(KEPT[:-1])} or {KEPT[-1]}.")
    if kept == "out-of-band":
        net.update(trust=N.OOB, apart=False, apollo=False)
        return
    if net.get("trust") == N.OOB:
        net["trust"] = N.DEFAULT_TRUST
    net["apart"] = kept == "apart"


def _hosts(raw: Any) -> List[str]:
    return [str(h).strip().lower() for h in raw or [] if str(h).strip()][:THINGS_MAX]


def add(owner: Optional[str], data: Dict[str, Any], *, admin: bool) -> str:
    """Draw one. Kept apart from the start: a line is what opens it."""
    name = _named(data.get("name"))
    net = {"name": name, "cidrs": _ranges(data.get("range")), "hosts": [], "trust": N.DEFAULT_TRUST, "enabled": True,
           "at": _spot(data.get("at")) or [0, 0], "to": [], "from": [], "things": [], "apollo": False}
    _keep(net, data.get("kept") or "apart")
    known = {n.name.lower(): n.name for n in N.declared_networks(owner=owner) if n.trust != N.OOB}
    if net["trust"] != N.OOB:
        for key in ("to", "from"):          # what the person saw and left ticked
            said = [str(x).strip().lower() for x in data.get(key) or [] if isinstance(x, str)]
            net[key] = list(dict.fromkeys(INTERNET if x == INTERNET else known[x] for x in said if x == INTERNET or x in known))
        # One taken off and put back by Undo comes back whole (`B3001`).
        net["hosts"] = _hosts(data.get("hosts"))
        net["apollo"] = data.get("apollo") is True
    _change(owner, admin=admin, work=lambda nets: nets.append(net))
    return name


def update(owner: Optional[str], ref: str, data: Dict[str, Any], *, admin: bool) -> str:
    def work(nets):
        net = _find(nets, ref)
        was = str(net["name"]).strip()
        if "name" in data:
            net["name"] = _named(data["name"])
            for n in nets:
                for key in ("to", "from"):
                    if was in (n.get(key) or []):
                        n[key] = [net["name"] if x == was else x for x in n[key]]
        if "range" in data:
            net["cidrs"] = _ranges(data["range"])
        if "hosts" in data:
            net["hosts"] = _hosts(data["hosts"])
        if "kept" in data:
            _keep(net, data["kept"])
        if "apollo" in data:
            net["apollo"] = data["apollo"] is True
        if _spot(data.get("at")):
            net["at"] = _spot(data["at"])
        elif not net.get("cidrs") and not net.get("hosts"):
            net.setdefault("at", [0, 0])         # one drawn here may be empty for now
        return net["name"]
    return _change(owner, admin=admin, work=work)


def remove(owner: Optional[str], ref: str, *, admin: bool) -> str:
    """Take one off. What was in it stays on the map."""
    def work(nets):
        net = _find(nets, ref)
        nets.remove(net)
        for n in nets:
            for key in ("to", "from"):
                if net["name"] in (n.get(key) or []):
                    n[key] = [x for x in n[key] if x != net["name"]]
        return net["name"]
    return _change(owner, admin=admin, work=work)


def line(owner: Optional[str], a: str, b: str, on: bool, *, admin: bool) -> str:
    """Draw or take off the line from `a` to `b`. Either may be the internet. It
    is written on an end this person may change."""
    seen = {n.name.lower(): n for n in N.declared_networks(owner=owner)}
    a, b = (INTERNET if str(x).strip().lower() == INTERNET else str(x).strip() for x in (a, b))
    ends = [seen.get(x.lower()) for x in (a, b)]
    if a.lower() == b.lower() or any(e is None and x != INTERNET for e, x in zip(ends, (a, b))):
        raise ZoneRefused("A line goes from one zone to another, or to or from the internet.", 404)
    if any(e is not None and e.trust == N.OOB for e in ends):
        name = next(e.name for e in ends if e is not None and e.trust == N.OOB)
        raise ZoneRefused(f"“{name}” is the out-of-band network. Nothing is let in or out of it.")
    if not any(e is not None and e.apart for e in ends):
        raise ZoneRefused("Neither of them is kept apart, so each can reach the other already.")
    if on and drawer(owner, admin=admin) == "mine" and any(e is not None and e.apart and not e.person for e in ends):
        raise ZoneRefused("An admin keeps one of them apart, so an admin draws that line.", 403)
    a, b = (e.name if e else INTERNET for e in ends)

    def work(nets):
        have = {str(n.get("name") or "").strip().lower(): n for n in nets}
        done = False
        for mine, key, other in ((have.get(a.lower()), "to", b), (have.get(b.lower()), "from", a)):
            if mine is None:
                continue
            mine[key] = [x for x in mine.get(key) or [] if x != other] + ([other] if on and not done else [])
            done = True
        if not done:
            raise ZoneRefused("An admin keeps those two zones, so an admin draws lines between them.", 403)
    _change(owner, admin=admin, work=work)
    now = {n.name: n for n in N.declared_networks(owner=owner)}
    if not on and may(now.get(a), now.get(b)):
        raise ZoneRefused("An admin drew that line, so an admin takes it off.", 403)
    word = [("the internet" if x == INTERNET else f"“{x}”") for x in (a, b)]
    return (f"{word[0]} may start connections to {word[1]} now." if on else f"{word[0]} may not start connections to {word[1]} any more.")


def put(owner: Optional[str], entry: Dict[str, Any], ref: Optional[str], *, admin: bool) -> str:
    """Draw a thing in a zone, or, with no `ref`, take it out of the one it was
    drawn in. Where it is now, its address says; until the two agree the drawing
    shows that it is not there yet (`difference`)."""
    name, at = entry["name"], entry["at"].lower()
    nets = N.declared_networks(owner=owner)
    now = next((n for n in nets if at and n.contains(at)), None)
    if not ref and now is not None and at not in now.hosts:
        raise ZoneRefused(f"“{name}” is at {entry['at']}, which is in “{now.name}”. Drop it in the network it should move to.")

    def work(stored):
        for n in stored:
            n["things"] = [t for t in n.get("things") or [] if t != entry["id"]]
            if at and at in [str(h).lower() for h in n.get("hosts") or []]:
                n["hosts"] = [h for h in n["hosts"] if str(h).lower() != at]
                if not n.get("cidrs") and not n["hosts"]:
                    n.setdefault("at", [0, 0])
        if not ref:
            return f"“{name}” is in no zone now."
        net = _find(stored, ref)
        said = f"“{name}” is drawn in “{net['name']}” now."
        if now is not None and now.name == net["name"] and at not in now.hosts:
            return said
        if at and not net.get("cidrs") and (now is None or at in now.hosts):
            net["hosts"] = [*(net.get("hosts") or []), at]      # a zone made of addresses, and this one is nowhere else
        else:
            net["things"] = [*net["things"], entry["id"]][-THINGS_MAX:]
            said += (f" It is still in “{now.name}” until it is moved." if now is not None and at not in now.hosts else
                     " It has no address yet." if not at else " Its address is not one of that zone's yet.")
        return said
    return _change(owner, admin=admin, work=work)


def settle(owner: Optional[str], entry_id: str, at: str) -> None:
    """A thing drawn in a zone has another address now. In that zone's range, it has
    arrived. Called by the map after a change."""
    if not at:
        return
    nets = N.declared_networks(owner=owner)
    zone = next((n for n in nets if entry_id in n.things), None)
    now = next((n for n in nets if n.contains(at)), None)
    if zone is None or (zone.cidrs and now is not zone) or (now is not None and now is not zone):
        return

    def work(stored):
        net = _find(stored, zone.name)
        net["things"] = [t for t in net.get("things") or [] if t != entry_id]
        if now is None:
            net["hosts"] = [*(net.get("hosts") or []), at.lower()]
    try:
        _change(owner, admin=not zone.person, work=work)
    except ZoneRefused as e:
        logger.warning("a thing drawn in %s could not be kept there by its address: %s", zone.name, e.sentence)


# ── what is drawn, and what is so ────────────────────────────────────────────

def _state_key(owner: Optional[str], *, admin: bool) -> str:
    from src.person_networks import account
    return "" if admin else account(owner)


def _state(db, key: str) -> Dict[str, Any]:
    from core.database import InfraZones
    row = db.query(InfraZones).filter(InfraZones.account == key).first()

    def read(text: Any) -> Any:
        try:
            got = json.loads(text or "{}")
        except ValueError:
            got = {}
        return got if isinstance(got, dict) else {}
    return {"done": read(row.done), "found": read(row.found), "by_hand": read(row.by_hand)} if row else {
        "done": {}, "found": {}, "by_hand": {}}


def _keep_state(db, key: str, **fields: Any) -> None:
    from core.database import InfraZones
    row = db.query(InfraZones).filter(InfraZones.account == key).first()
    if row is None:
        row = InfraZones(account=key)
        db.add(row)
    for name, value in fields.items():
        setattr(row, name, json.dumps(value))
    db.commit()


def renamed(db, old: str, new: str) -> None:
    """A person who checked zones, their own or the install's, has another name:
    they are still who `watch` tries them again as. In the caller's transaction."""
    from core.database import InfraZones
    for row in db.query(InfraZones).all():
        found = _state(db, row.account)["found"]
        if str(found.get("by") or "").lower() == old:
            row.found = json.dumps({**found, "by": new})


def _policy(n: N.Network, nets: List[N.Network]) -> Dict[str, Any]:
    """What a zone asks of the network it is drawn on."""
    ends = [o for o in nets if o.name != n.name] + [None]
    return {"kept": "out-of-band" if n.trust == N.OOB else "apart", "range": sorted(map(str, n.cidrs)), "hosts": sorted(n.hosts),
            "to": sorted(o.name if o else INTERNET for o in ends if _line(n, o)),
            "from": sorted(o.name if o else INTERNET for o in ends if _line(o, n))}


def drawn(owner: Optional[str], *, admin: bool) -> Dict[str, Dict[str, Any]]:
    """`{zone: what it asks for}` for the zones this person draws."""
    nets = N.declared_networks(owner=owner)
    return {n.name: _policy(n, nets) for n in kept_apart(nets) if n.person == (not admin)}


def _ends_said(names: List[str]) -> str:
    return ", ".join("the internet" if x == INTERNET else f"“{x}”" for x in names) or "nothing"


def difference(db, owner: Optional[str], whole: List[Dict[str, Any]], *, admin: bool) -> List[Dict[str, Any]]:
    """What is drawn and not known to be so, `{zone, kind, text, id?}` each: a zone
    nobody put in place yet, one that changed or went since, a thing drawn where it
    is not, and what the last check saw get through. Empty when the network is, as
    far as Pantheon knows, what is drawn."""
    if not drawer(owner, admin=admin):
        return []
    want, state = drawn(owner, admin=admin), _state(db, _state_key(owner, admin=admin))
    have, out = state["done"], []
    for name, w in want.items():
        was = have.get(name)
        if not w["range"] and not w["hosts"]:
            out.append({"zone": name, "kind": "range", "text": f"“{name}” has no addresses of its own yet."})
        if was is None:
            out.append({"zone": name, "kind": "new", "text": f"“{name}” is new. " + (
                "Nothing goes in or out of it but its consoles." if w["kept"] == "out-of-band" else
                f"It may be reached from {_ends_said(w['from'])}, and may reach {_ends_said(w['to'])}.")})
            continue
        for key, said in (("from", "It may be reached from {}"), ("to", "It may reach {}")):
            if was.get(key) != w[key]:
                out.append({"zone": name, "kind": "lines", "text": f"“{name}” changed. {said.format(_ends_said(w[key]))}, where it was "
                                                                   f"{_ends_said(was.get(key) or [])}."})
        if was.get("range") != w["range"] or was.get("hosts") != w["hosts"]:
            out.append({"zone": name, "kind": "range", "text": f"“{name}” is {', '.join(w['range'] + w['hosts']) or 'without addresses'} "
                                                               f"now, and was {', '.join((was.get('range') or []) + (was.get('hosts') or [])) or 'without any'}."})
        if was.get("kept") != w["kept"]:
            out.append({"zone": name, "kind": "kept", "text": f"“{name}” is kept {w['kept']} now."})
    out += [{"zone": name, "kind": "gone", "text": f"“{name}” was put in place and is not drawn any more, so what was made for it "
                                                   "goes."} for name in have if name not in want]
    for e in whole:
        if e.get("drawn"):
            now = f"still in “{e['network']['name']}”" if e["network"] else "not there yet"
            out.append({"zone": e["drawn"], "kind": "move", "id": e["id"],
                        "text": f"“{e['name']}” is drawn in “{e['drawn']}” and is {now}" + (f", at {e['at']}." if e["at"] else ": it has no address.")})
    for r in (state["found"].get("tried") or []):
        if r["state"] == "through" and (r["a"] in want or r["b"] in want) and not _drawn_way(owner, r["a"], r["b"]):
            out.append({"zone": r["b"] if r["b"] in want else r["a"], "kind": "through",
                        "text": f"“{r['from']}” in “{r['a']}” got through to “{r['to']}” in “{r['b']}”, port {r['port']}, when it was last tried."})
    return out


def _drawn_way(owner: Optional[str], a: str, b: str) -> bool:
    nets = {n.name: n for n in N.declared_networks(owner=owner)}
    return a not in nets or b not in nets or may(nets[a], nets[b])


def digest(diff: List[Dict[str, Any]], owner: Optional[str], *, admin: bool) -> str:
    """The drawing a plan was made for: another one needs another plan."""
    import hashlib
    said = json.dumps([[d for d in diff if d["kind"] != "through"], drawn(owner, admin=admin)], sort_keys=True)
    return hashlib.sha256(said.encode()).hexdigest()[:24]


def standing(db, owner: Optional[str], diff: List[Dict[str, Any]], *, admin: bool) -> Dict[str, Dict[str, Any]]:
    """`{zone: {state, at?, by_hand?}}`: `not_yet` where the drawing asks for more
    than is known to be so, `leaks` where something got through, `holds` where every
    try was held, `partly` where some were and the rest could not tell, `unchecked`
    where none could."""
    state = _state(db, _state_key(owner, admin=admin))
    tried, at = state["found"].get("tried") or [], state["found"].get("at")
    out = {}
    for name in {**drawn(owner, admin=admin), **{d["zone"]: 0 for d in diff}}:
        mine = [d for d in diff if d["zone"] == name]
        rows = [r["state"] for r in tried if name in (r["a"], r["b"])]
        out[name] = {"state": "leaks" if any(d["kind"] == "through" for d in mine) else "not_yet" if mine else
                     "holds" if rows and set(rows) == {"held"} else "partly" if "held" in rows else "unchecked", "at": at if rows else None,
                     "by_hand": state["by_hand"].get(name) or []}
    return out


def forget_done(db, owner: Optional[str], names: Iterable[str], *, admin: bool) -> None:
    """What was put in place for these zones was put back."""
    key, names = _state_key(owner, admin=admin), set(names)
    state = _state(db, key)
    _keep_state(db, key, done={k: v for k, v in state["done"].items() if k not in names},
                by_hand={k: v for k, v in state["by_hand"].items() if k not in names})


def accept(db, owner: Optional[str], names: Optional[Iterable[str]], *, admin: bool, by_hand: Optional[Dict[str, List[str]]] = None) -> None:
    """The network is what is drawn, for these zones (all with None): a plan put it
    in place, or the person says that it is so already. Where a thing is stays what
    its address says. `by_hand`: what is still theirs to do there."""
    key = _state_key(owner, admin=admin)
    want, state = drawn(owner, admin=admin), _state(db, key)
    names = set(want) | set(state["done"]) if names is None else set(names)
    done = {k: v for k, v in state["done"].items() if k not in names or k in want}
    left = {k: v for k, v in state["by_hand"].items() if k not in names}
    left.update({k: v for k, v in (by_hand or {}).items() if v})
    done.update({k: want[k] for k in names if k in want and k not in left})
    _keep_state(db, key, done=done, by_hand=left)


# ── the real network, against the drawing ────────────────────────────────────

TRIES_MAX = 40
TRIES_PER_PAIR = 6
AT_ONCE = 6


def _tries(whole: List[Dict[str, Any]], nets: List[N.Network]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """What to try, and what can't be: from every machine Apollo is let into, to a
    few things in each zone the drawing does not join it to."""
    inside: Dict[str, List[Dict[str, Any]]] = {}
    for e in whole:
        if e.get("network"):
            inside.setdefault(e["network"]["name"], []).append(e)
    out, not_tried = [], []
    for a in nets:
        machines = [e for e in inside.get(a.name, []) if e.get("host")]
        for b in nets:
            if may(a, b):
                continue
            doors = {}
            for e in inside.get(b.name, []):
                port = e["port"] or (22 if e.get("host") or e.get("console") else None)
                try:
                    ipaddress.ip_address(e["at"])
                except ValueError:
                    continue
                if port and e["scheme"] != "udp":
                    doors.setdefault((e["at"], port), e)
            if not machines or not doors:
                not_tried.append(f"{_called(a)} to {_called(b)}: " + (
                    f"Apollo is let into no machine in {_called(a)}." if not machines else
                    f"nothing in {_called(b)} has an address and a port on the map."))
                continue
            pairs = [(m, e, at, port) for (at, port), e in doors.items() for m in machines[:2]][:TRIES_PER_PAIR]
            out += [{"a": a.name, "b": b.name, "machine": m, "thing": e, "at": at, "port": port} for m, e, at, port in pairs]
    return out, not_tried


async def check(owner: Optional[str], *, admin: bool) -> Dict[str, Any]:
    """`B2786`. Try, from the machines Apollo is let into, what the drawing says
    can't be reached. One connection each, closed as it opens; nothing is sent and
    nothing changed. A person's press only: no tool calls it."""
    import asyncio

    from src import hosts as H
    from src import infra as I
    from src.infra_plan import _db
    nets = await asyncio.to_thread(N.declared_networks, owner=owner)
    whole = await asyncio.to_thread(_db, lambda db: I.entries(db, owner, admin=admin))
    tries, not_tried = _tries(whole, nets)
    left, tries = tries[TRIES_MAX:], tries[:TRIES_MAX]
    turn = asyncio.Semaphore(AT_ONCE)

    async def one(t: Dict[str, Any]) -> Dict[str, Any]:
        async with turn:
            host = await asyncio.to_thread(H.pick, t["machine"]["host"], owner, admin=admin)
            at = f"[{t['at']}]" if ":" in t["at"] else t["at"]
            got = await H.diagnose(host, "open", f"{at}:{t['port']}", person=True)
        said = str(got.get("output") or "").strip()
        row = {"a": t["a"], "b": t["b"], "from": t["machine"]["name"], "to": t["thing"]["name"], "port": t["port"]}
        if got.get("error") or said not in ("open", "refused", "silent", "no route"):
            old = "not a diagnose verb" in str(got.get("error") or "")
            return {**row, "state": "unknown", "says": ("That machine's Pantheon helper is older than this check. Set it up again from its "
                                                        "details." if old else "That machine could not try it.")}
        if said == "open":
            return {**row, "state": "through", "says": "It got through."}
        if said == "refused":
            return {**row, "state": "through", "says": "It reached the machine, which turned that port away. Nothing in between "
                                                      "stopped it."}
        up = (t["thing"].get("seen") or {}).get("state") in ("up", "error")
        return {**row, "state": "held" if up else "unknown",
                "says": "It did not get through." if up else "Nothing answered. Check that it is up, then try again."}
    rows = [r if isinstance(r, dict) else {"a": t["a"], "b": t["b"], "from": t["machine"]["name"], "to": t["thing"]["name"],
                                          "port": t["port"], "state": "unknown", "says": "That machine could not try it."}
            for t, r in zip(tries, await asyncio.gather(*map(one, tries), return_exceptions=True))]
    from datetime import datetime, timezone
    found = {"by": owner, "tried": rows, "at": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"}
    if drawer(owner, admin=admin):
        await asyncio.to_thread(_db, lambda db: _keep_state(db, _state_key(owner, admin=admin), found=found))
    return {**found, "not_tried": not_tried, "left": len(left), "words": WALLS}


#: How old what a check found may be before it is tried again.
RECHECK_HOURS = 6
WATCH_SECONDS = 900


async def watch() -> int:
    """`B2788`. Try again, for whoever checked their zones once, and tell them when
    something gets through that did not: a drawing that was true may stop being so.
    How many were tried."""
    import asyncio
    from datetime import datetime, timedelta, timezone

    from src.infra_plan import _db
    old = (datetime.now(timezone.utc) - timedelta(hours=RECHECK_HOURS)).replace(tzinfo=None).isoformat() + "Z"

    def due(db):
        from core.database import InfraZones
        keys = [r.account for r in db.query(InfraZones).all()]
        found = [(k, _state(db, k)["found"]) for k in keys]
        return [(k, f) for k, f in found if f.get("by") and str(f.get("at") or "") < old]
    n = 0
    for key, before in await asyncio.to_thread(_db, due):
        from src.agent_tools.hosts_tools import _admin
        owner, admin = before["by"], key == ""
        if admin and not await asyncio.to_thread(_admin, owner):
            continue
        n += 1
        ways = {(r["a"], r["b"], r["from"], r["to"], r["port"]) for r in before.get("tried") or [] if r["state"] == "through"}
        got = await check(owner, admin=admin)
        new = [r for r in got["tried"] if r["state"] == "through" and (r["a"], r["b"], r["from"], r["to"], r["port"]) not in ways]
        if new:
            await asyncio.to_thread(_tell, owner, new)
    return n


def _tell(owner: str, rows: List[Dict[str, Any]]) -> None:
    from src import notifications
    from src.owner_ids import account_id_of
    who = account_id_of(owner)
    if who:
        r = rows[0]
        notifications.file([who], kind="infra", actor_id=None, title=f"“{r['b']}” is not kept the way you drew it",
                           body=f"“{r['from']}” in “{r['a']}” got through to “{r['to']}”, port {r['port']}"
                                + (f", and {len(rows) - 1} more." if len(rows) > 1 else ".") + " Your firewall or router is what closes it.",
                           link="#/network", subject=f"zone:{r['b']}")


async def watch_loop() -> None:
    from src.jitter import sleep_jittered
    while True:
        await sleep_jittered(WATCH_SECONDS)
        try:
            await watch()
        except Exception:  # noqa: BLE001 — tried again at the next turn
            logger.warning("the zones could not be tried again", exc_info=True)


def tidy(nets: Any, known: Iterable[str] = ()) -> Any:
    """A list saved whole from Settings, where a network may have been renamed or
    taken off: a line follows the new name (`was`), and goes with one that is gone,
    so a later network of the same name does not find itself let in."""
    if not isinstance(nets, list) or not all(isinstance(n, dict) for n in nets):
        return nets
    called = {str(n.pop("was")): str(n.get("name") or "").strip() for n in nets if n.get("was")}
    names = {str(n.get("name") or "").strip() for n in nets} | set(known) | {INTERNET}
    for n in nets:
        for key in ("to", "from"):
            if isinstance(n.get(key), list):
                n[key] = [x for x in dict.fromkeys(called.get(str(x), str(x)) for x in n[key]) if x in names]
    return nets
