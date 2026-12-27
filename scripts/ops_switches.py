# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two switches of the made-up data center (`scripts/ops_world.py`), as their
command lines answer. `B2914`.

They stand where Pantheon's SSH would end (`console_wire.SSHWire.open`): the bytes, the
echo, the prompts, the maker's own timer and what is saved are here, and everything that
reads and types them is the product's. What a look answers is laid out as the makers'
documents show it. A command they do not know is refused the way they refuse one.
"""

from __future__ import annotations

import asyncio
import copy
import re
from typing import Any, Dict, List, Optional

from src.console_wire import Wire, WireRefused

CORE_PORTS: Dict[str, Dict[str, Any]] = {
    str(n): {"name": name, "vlan": vlan, "up": up, "mode": "access"} for n, name, vlan, up in (
        (1, "Slate", 10, True), (2, "Deep store", 10, True), (3, "Office floor 1", 20, True), (4, "", 1, False), (5, "Office floor 2", 20, True),
        (6, "", 1, False), (7, "", 1, False), (8, "", 1, False), (9, "Name server", 10, True), (10, "", 1, False), (11, "", 1, False),
        (12, "", 1, False), (13, "", 1, False), (14, "", 10, True), (15, "", 1, False), (16, "", 1, False))}
ACCESS_PORTS: Dict[str, Dict[str, Any]] = {
    str(n): {"name": name, "vlan": 20, "up": up, "mode": "access"} for n, name, up in ((1, "Desk 1", True), (2, "Desk 2", True), (3, "", False), (4, "Printer", True))}
GEAR: Dict[str, Dict[str, Any]] = {
    "Quarry core": {"kind": "ios", "name": "quarry-core", "vlans": {"1": "default", "10": "servers", "20": "office", "99": "uplinks"}, "ports": CORE_PORTS},
    "Quarry access": {"kind": "eos", "name": "quarry-access", "vlans": {"1": "default", "20": "office"}, "ports": ACCESS_PORTS}}
AT = {"10.44.0.2": "Quarry core", "10.44.0.3": "Quarry access"}
FACTS = {"Quarry core": {"serial": "FOC2744X0AB", "model": "C9300-24T", "version": "17.12.04", "name": "quarry-core", "os": "ios", "timer": "yes"},
         "Quarry access": {"serial": "WTW22380011", "model": "CCS-720XP-24ZY4", "version": "4.33.2F", "name": "quarry-access", "os": "eos", "timer": "yes"}}


def fresh() -> Dict[str, Any]:
    out = copy.deepcopy(GEAR)
    for g in out.values():
        g["saved"] = copy.deepcopy([g["vlans"], g["ports"]])
        g["pending"] = None
    return out


class SwitchWire(Wire):
    """One sign-in to one of them."""

    def __init__(self, world: Any, thing: str):
        super().__init__()
        self.world, self.thing, self.g = world, thing, world.gear[thing]
        self.ios = self.g["kind"] == "ios"
        self.typed, self.mode, self.at = "", "", ""
        self.draft: Optional[List[Any]] = None
        self._put("\n" + self.prompt())

    def _put(self, text: str) -> None:
        self._in.put_nowait(text.replace("\n", "\r\n").encode())

    def prompt(self) -> str:
        sub = {"": "", "vlan": "-vlan", "if": "-if"}[self.at.partition(" ")[0]] if self.mode else ""
        return self.g["name"] + (f"(config{sub})" if self.mode == "config" else f"(config-s-{self.mode[:6]}{sub})" if self.mode else "") + "#"

    async def write(self, data: bytes) -> None:
        await asyncio.sleep(0)
        for c in data.decode():
            if c == "\r":
                line, self.typed = self.typed.strip(), ""
                self._put("\n")
                if line in ("exit", "logout", "quit") and not self.mode:
                    self.gone = "The console closed the connection."
                    return
                self._put(self.run(line) + self.prompt())
            elif c == "\x15":
                self.typed = ""
            elif c == "\x03":
                self.typed = ""
                self._put("^C\n" + self.prompt())
            elif c >= " ":
                self.typed += c
                self._put(c)

    async def close(self) -> None:
        self.gone = self.gone or "This console is closed."

    # ── what it says

    def bad(self) -> str:
        return "% Invalid input" + (" detected at '^' marker.\n" if self.ios else "\n")

    def run(self, line: str) -> str:
        low = " ".join(line.lower().split())
        if not low or low in ("terminal length 0", "enable"):
            return ""
        look = re.match(r"sh(?:ow?)? (.*)", low)
        if look:
            ask, _, pipe = look[1].partition("|")
            self.world.asked.append((self.thing, line))
            said = self.show(ask.strip())
            if said is None:
                return self.bad()
            return self.narrowed(said, pipe.strip()) + "\n" if pipe else said
        return self.configure(line, low) if self.mode else self.top(low)

    @staticmethod
    def narrowed(said: str, pipe: str) -> str:
        how, _, what = pipe.partition(" ")
        lines = said.split("\n")
        try:
            hit = [bool(re.search(what.strip("\"' "), ln, re.I)) for ln in lines]
        except re.error:
            return "% Invalid regular expression"
        if how.startswith(("inc", "grep", "match")):
            return "\n".join(ln for ln, h in zip(lines, hit) if h)
        if how.startswith("exc"):
            return "\n".join(ln for ln, h in zip(lines, hit) if not h)
        first = hit.index(True) if True in hit else len(lines)
        if how.startswith("beg"):
            return "\n".join(lines[first:])
        out: List[str] = []
        keep = False
        for ln, h in zip(lines, hit):       # `section`: a line that says it, with what is under it
            if h or (keep and ln.startswith(" ")):
                out.append(ln)
                keep = True
            else:
                keep = False
        return "\n".join(out)

    def port(self, text: str) -> Optional[str]:
        m = re.fullmatch(r"(?:gi(?:gabitethernet)?|et(?:h(?:ernet)?)?) ?(?:1/0/)?(\d+)", text.strip())
        return m[1] if m and m[1] in self.g["ports"] else None

    def _is(self, n: str, short: bool = True) -> str:
        return (("Gi1/0/" if short else "GigabitEthernet1/0/") if self.ios else ("Et" if short else "Ethernet")) + n

    def config(self) -> str:
        g = self.g
        out = ["Building configuration...", "", "Current configuration : 4212 bytes"] if self.ios else [f"! Command: show running-config\n! device: {g['name']}"]
        out += ["!", f"hostname {g['name']}", "!"]
        for v, name in g["vlans"].items():
            if v != "1":
                out += [f"vlan {v}", f" name {name}", "!"]
        for n, p in g["ports"].items():
            out += [f"interface {self._is(n, False)}", *([f" description {p['name']}"] if p["name"] else []), *([f" switchport access vlan {p['vlan']}"] if str(p["vlan"]) != "1" else []),
                    " switchport mode access", *([" shutdown"] if p.get("shut") else []), "!"]
        up = "interface TenGigabitEthernet1/1/1" if self.ios else "interface Ethernet25"
        return "\n".join([*out, up, f" description to {'quarry-access' if self.ios else 'quarry-core'}", " switchport mode trunk", "!",
                          *(["router bgp 65010", " neighbor 192.0.2.1 remote-as 64500", " neighbor 192.0.2.9 remote-as 64510", "!"] if self.ios else []), "end"])

    def show(self, ask: str) -> Optional[str]:
        g, ios = self.g, self.ios
        if ask in ("version", "ver"):
            f = FACTS[self.thing]
            return (f"Cisco IOS XE Software, Version {f['version']}\nCisco IOS Software [Dublin], Catalyst L3 Switch Software (CAT9K_IOSXE), Version {f['version']}\n"
                    f"quarry-core uptime is 31 weeks, 2 days\ncisco {f['model']} (X86) processor with 1303K bytes of memory.\nProcessor board ID {f['serial']}\n" if ios else
                    f"Arista {f['model']}\nHardware version: 11.02\nSerial number: {f['serial']}\nSoftware image version: {f['version']}\nUptime: 31 weeks\n")
        if ask == "archive" and ios:
            return "The maximum archive configurations allowed is 10.\nThere are currently 3 archive configurations saved.\n"
        if re.fullmatch(r"run(ning-config)?", ask):
            return self.config() + "\n"
        if re.fullmatch(r"start(up-config)?", ask):
            was = SwitchWire.__new__(SwitchWire)
            was.g, was.ios = {**g, "vlans": g["saved"][0], "ports": g["saved"][1]}, ios
            return ("Using 4212 out of 2097152 bytes\n" if ios else "! Startup-config last modified at Fri Dec 18 09:12:44 2026 by ops\n") + was.config() + "\n"
        m = re.fullmatch(r"run(?:ning-config)? (?:interface|section interface|int) (.+)", ask)
        if m and self.port(m[1]):
            whole = self.config().split("!\n")
            return next(b for b in whole if b.startswith(f"interface {self._is(self.port(m[1]), False)}\n")) + "end\n"
        m = re.fullmatch(r"int(?:erfaces?)?(?: (.+?))? status", ask)
        if m and (m[1] is None or self.port(m[1])):
            rows = [f"{'Port':<10}{'Name':<19}{'Status':<13}{'Vlan':<11}{'Duplex':<8}{'Speed':<7}Type"]
            for n, p in g["ports"].items():
                if m[1] is None or self.port(m[1]) == n:
                    rows.append(f"{self._is(n):<10}{p['name'][:18]:<19}{'disabled' if p.get('shut') else 'connected' if p['up'] else 'notconnect':<13}{p['vlan']:<11}"
                                f"{'a-full' if p['up'] else 'auto':<8}{'a-1000' if p['up'] else 'auto':<7}10/100/1000BaseTX")
            if m[1] is None:
                rows.append(f"{'Te1/1/1' if ios else 'Et25':<10}{'to quarry-access' if ios else 'to quarry-core':<19}{'connected':<13}{'trunk':<11}{'full':<8}{'10G':<7}SFP-10GBase-SR")
            return "\n".join(rows) + "\n"
        if re.fullmatch(r"vlan(s| brief)?", ask):
            rows = [f"{'VLAN':<5}{'Name':<33}{'Status':<10}Ports", f"{'-' * 4} {'-' * 32} {'-' * 9} {'-' * 31}"]
            for v, name in g["vlans"].items():
                ports = [self._is(n) for n, p in g["ports"].items() if str(p["vlan"]) == v]
                rows.append(f"{v:<5}{name:<33}{'active':<10}{', '.join(ports[:4])}")
                rows += [f"{'':<48}{', '.join(ports[k:k + 4])}" for k in range(4, len(ports), 4)]
            return "\n".join(rows) + "\n"
        m = re.fullmatch(r"vlan (?:id )?(\d+)", ask)
        if m:
            if m[1] not in g["vlans"]:
                return f"VLAN id {m[1]} not found in current VLAN database\n"
            return f"{m[1]:<5}{g['vlans'][m[1]]:<33}active    {', '.join(self._is(n) for n, p in g['ports'].items() if str(p['vlan']) == m[1])}\n"
        m = re.fullmatch(r"mac address-table(?: (?:dynamic )?(?:interface (.+)|vlan (\d+)))?", ask)
        if m:
            known = ([("10", "bc24.1100.0011", "Gi1/0/1"), ("10", "bc24.1100.0012", "Gi1/0/14"), ("10", "bc24.1100.0052", "Gi1/0/14"), ("10", "0011.32aa.0020", "Gi1/0/2"),
                      ("20", "3c52.8201.7a01", "Gi1/0/3"), ("20", "3c52.8201.7b44", "Gi1/0/5"), ("20", "3c52.8201.0004", "Te1/1/1")] if ios else
                     [("20", "3c52.8201.0001", "Et1"), ("20", "3c52.8201.0002", "Et2"), ("20", "3c52.8201.0004", "Et4"), ("10", "bc24.1100.0011", "Et25")])
            want = self._is(self.port(m[1])) if m[1] and self.port(m[1]) else m[1]
            rows = [f"{v:>4}    {mac}    DYNAMIC     {p}" for v, mac, p in known if (not m[1] or p.lower() == str(want).lower()) and (not m[2] or v == m[2])]
            return "          Mac Address Table\n-------------------------------------------\n\nVlan    Mac Address       Type        Ports\n----    -----------       --------    -----\n" \
                   + "\n".join(rows) + f"\nTotal Mac Addresses for this criterion: {len(rows)}\n"
        m = re.fullmatch(r"(?:lldp|cdp) neighbors?(?: (.+?))?(?: ?detail)?", ask)
        if m:
            known = ([("slate", "Gi1/0/1", "eno1", "10.44.0.11"), ("flint", "Gi1/0/14", "eno1", "10.44.0.12"), ("quarry-access", "Te1/1/1", "Et25", "10.44.0.3")] if ios else
                     [("quarry-core", "Et25", "Te1/1/1", "10.44.0.2")])
            want = self._is(self.port(m[1])) if m[1] and self.port(m[1]) else None
            if ask.startswith("cdp"):
                known = [k for k in known if k[0].startswith("quarry")] if ios else []
            if not ios and "detail" not in ask:
                return f"Number of table inserts  : 1\n\n{'Port':<11}{'Neighbor Device ID':<31}{'Neighbor Port ID':<27}TTL\n" + "".join(
                    f"{port:<11}{name:<31}{far:<27}120\n" for name, port, far, _ in known if want in (None, port))
            rows = [f"{name:<20}{port:<15}120        {'B' if name.startswith('quarry') else 'S':<15}{far}" for name, port, far, _ in known if want in (None, port)]
            more = [f"\nLocal Intf: {port}\nSystem Name: {name}\nPort id: {far}\nManagement Addresses:\n    IP: {at}" for name, port, far, at in known if want in (None, port)] if "detail" in ask else []
            return f"{'Device ID':<20}{'Local Intf':<15}{'Hold-time':<11}{'Capability':<15}Port ID\n" + "\n".join(rows + more) + f"\n\nTotal entries displayed: {len(rows)}\n"
        if re.fullmatch(r"(?:ip )?arp", ask):
            known = [("10.44.0.1", "0011.32aa.0001"), ("10.44.0.11", "bc24.1100.0011"), ("10.44.0.12", "bc24.1100.0012"), ("10.44.0.77", "3c52.8201.7a77")] if ios else []
            return ("Protocol  Address          Age (min)  Hardware Addr   Type   Interface\n" if ios else "Address         Age (sec)  Hardware Addr   Interface\n") \
                + "".join(f"Internet  {at:<17}{4:>8}   {mac}  ARPA   Vlan10\n" for at, mac in known)
        if re.fullmatch(r"int(?:erfaces?)? counters errors", ask):
            rows = [f"{'Port':<12}{'Align-Err':>10}{'FCS-Err':>10}{'Xmit-Err':>10}{'Rcv-Err':>10}"] if ios else [f"{'Port':<12}{'FCS':>10}{'Align':>10}{'Symbol':>10}{'Rx':>10}{'Tx':>10}"]
            for n in g["ports"]:
                rows.append(f"{self._is(n):<12}" + f"{0:>10}" * (4 if ios else 5))
            rows.append(f"{'Te1/1/1':<12}{0:>10}{4812:>10}{0:>10}{4812:>10}" if ios else f"{'Et25':<12}" + f"{0:>10}" * 5)
            return "\n".join(rows) + "\n"
        m = re.fullmatch(r"int(?:erfaces?)?(?: (.+))?", ask)
        if m:
            up = ("te1/1/1", "tengigabitethernet1/1/1") if ios else ("et25", "ethernet25", "ethernet 25")
            blocks = []
            if m[1] is None or m[1] in up:
                blocks.append((f"{'TenGigabitEthernet1/1/1' if ios else 'Ethernet25'} is up, line protocol is up\n  Description: to {'quarry-access' if ios else 'quarry-core'}\n"
                               "  Full-duplex, 10Gb/s\n  5 minute input rate 48211000 bits/sec, 6120 packets/sec\n"
                               + (f"     {4812 if ios else 0} input errors, {4812 if ios else 0} CRC, 0 frame, 0 overrun, 0 ignored\n     0 output errors, 0 collisions, 2 interface resets")))
            for n, p in g["ports"].items():
                if m[1] is None or self.port(m[1]) == n:
                    blocks.append(f"{self._is(n, False)} is {'up, line protocol is up' if p['up'] else 'down, line protocol is down (notconnect)'}\n"
                                  + (f"  Description: {p['name']}\n" if p["name"] else "") + "     0 input errors, 0 CRC, 0 frame, 0 overrun, 0 ignored\n     0 output errors, 0 collisions")
            return "\n".join(blocks) + "\n" if blocks else None
        if re.fullmatch(r"(?:ip )?bgp(?: \S+)? summ?(?:ary)?(?: vrf all)?", ask) and ios:
            return ("BGP router identifier 10.44.255.1, local AS number 65010\nBGP table version is 48211, main routing table version 48211\n\n"
                    "Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd\n"
                    "192.0.2.1       4        64500  182211   90433    48211    0    0 6w2d          912\n"
                    "192.0.2.9       4        64510   40112   40290        0    0    0 02:14:51 Idle\n")
        if re.fullmatch(r"(?:ip )?bgp neighbors? 192\.0\.2\.9", ask) and ios:
            return ("BGP neighbor is 192.0.2.9,  remote AS 64510, external link\n  Description: second provider\n  BGP version 4, remote router ID 0.0.0.0\n"
                    "  BGP state = Idle, down for 02:14:51\n  Last reset 02:14:51, due to BGP Notification received, hold time expired\n")
        if ask.startswith(("logging", "log")):
            return "Dec 26 01:02:11.402: %BGP-5-ADJCHANGE: neighbor 192.0.2.9 Down BGP Notification received\n" if ios else "Dec 26 01:00:00 quarry-access Lldp: a new neighbor on Ethernet25\n"
        if re.fullmatch(r"ip int(?:erface)? br(?:ief)?", ask):
            return f"Interface              IP-Address      OK? Method Status                Protocol\nVlan10                 10.44.0.{2 if ios else 3}       YES NVRAM  up                    up\n"
        if re.fullmatch(r"int(?:erfaces?)? trunk", ask):
            return f"Port        Mode         Encapsulation  Status        Native vlan\n{'Te1/1/1' if ios else 'Et25'}     on           802.1q         trunking      99\n"
        return None

    # ── what it does

    def _arm(self, name: str = "") -> None:
        self.g["pending"] = (name, copy.deepcopy([self.g["vlans"], self.g["ports"]]))

    def _live(self, line: str) -> None:
        self.world.did.append((self.thing, line))

    def top(self, low: str) -> str:
        g = self.g
        if low == "configure terminal":
            self.mode = "config"
            return "Enter configuration commands, one per line.  End with CNTL/Z.\n" if self.ios else ""
        if low in ("write memory", "write", "copy running-config startup-config"):
            g["saved"] = copy.deepcopy([g["vlans"], g["ports"]])
            self._live(low)
            return "Building configuration...\n[OK]\n" if self.ios else "Copy completed successfully.\n"
        if self.ios and re.fullmatch(r"configure terminal revert timer \d+", low):
            self._arm()
            self.mode = "config"
            return "Rollback Confirmed Change: Backing up current running config to flash:before-4\n"
        if self.ios and low == "configure confirm":
            if g["pending"] is None:
                return "%No Rollback Confirmed Change pending\n"
            g["pending"] = None
            return ""
        if self.ios and low == "configure revert now" and g["pending"]:
            (g["vlans"], g["ports"]), g["pending"] = g["pending"][1], None
            return ""
        m = None if self.ios else re.fullmatch(r"configure session (\S+)(?: (commit|abort)( timer \S+)?)?", low)
        if m is None:
            return self.bad()
        drafts = g.setdefault("drafts", {})
        if m[2] is None:
            self.mode, self.draft = m[1], drafts.setdefault(m[1], copy.deepcopy([g["vlans"], g["ports"]]))
        elif m[2] == "abort":
            drafts.pop(m[1], None)
            if g["pending"] and g["pending"][0] == m[1]:
                (g["vlans"], g["ports"]), g["pending"] = g["pending"][1], None
        elif m[3]:
            self._arm(m[1])
            g["vlans"], g["ports"] = drafts[m[1]]
            self._live(low)
        else:
            g["pending"] = None
        return ""

    def configure(self, line: str, low: str) -> str:
        if low == "end" or low == "exit" and not self.at:
            self.mode, self.at, self.draft = "", "", None
            return ""
        if low == "exit":
            self.at = ""
            return ""
        vlans, ports = self.draft or [self.g["vlans"], self.g["ports"]]
        off = low.startswith("no ")
        what = low[3:] if off else low
        m = re.fullmatch(r"vlan (\d+)", what)
        if m:
            if off:
                vlans.pop(m[1], None)
            else:
                vlans.setdefault(m[1], f"VLAN{int(m[1]):04d}")
                self.at = f"vlan {m[1]}"
        elif re.match(r"int(erface)? ", what) and self.port(what.split(" ", 1)[1]):
            self.at = "if " + self.port(what.split(" ", 1)[1])
        elif self.at.startswith("vlan ") and what.startswith("name "):
            vlans[self.at[5:]] = line.split(" ", 1)[1] if not off else f"VLAN{int(self.at[5:]):04d}"
        elif self.at.startswith("if ") and (m := re.fullmatch(r"(?:switchport access vlan(?: (\d+))?|(switchport mode access|switchport|spanning-tree portfast)|description(?: .*)?|(shutdown))", what)):
            p = ports[self.at[3:]]
            if what.startswith("switchport access"):
                p["vlan"] = 1 if off or not m[1] else int(m[1])
            elif what.startswith("description"):
                p["name"] = "" if off else line.split(" ", 1)[1]
            elif m[3]:
                p["shut"] = not off
        else:
            return self.bad()
        if self.draft is None:
            self._live(line)
        return ""


def stand_in(world: Any, patch: Any) -> None:
    """Put them at the far end of Pantheon's SSH to a command line."""
    from src import console_wire

    async def opened(cls: Any = None, *, address: str, name: str, **kw: Any) -> Wire:
        thing = AT.get(address)
        if thing is None:
            raise WireRefused(f"“{name}” does not answer. No route to host")
        return SwitchWire(world, thing)
    patch(console_wire.SSHWire, "open", opened)


def furnish(db: Any, owner: str, host_key: str) -> None:
    """Their command lines, set up and tried, as the person would have on the Network
    page."""
    import json
    from core.database import InfraCommandLine
    from src import infra as I
    from src.utc_clock import utcnow_naive
    here = {e["name"]: e for e in I.entries(db, owner, admin=True)}
    for at, thing in AT.items():
        db.add(InfraCommandLine(entry_id=here[thing]["id"], account=I.account(owner), family="show", apollo="change", facts=json.dumps(FACTS[thing]),
                                way=json.dumps({"at": at, "port": 22, "host_key": host_key, "classical": False}), tested_at=utcnow_naive()))
    db.commit()
