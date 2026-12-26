# SPDX-License-Identifier: AGPL-3.0-or-later
"""Switches with only a command line, for the tests, behind a real `sshd`: each of the
ways `src/cli_dialects.py` knows, with the maker's own timer, a saved and a running
configuration, and a way to cut off whoever came in by the port they change. They stand
in for hardware nobody here can reach, and follow the makers' documents, not a device.

`python switch_standin.py STATE.json` talks on its own terminal. What was entered is
appended to STATE.log, one line each.
"""
import json
import os
import re
import sys
import time

START = {"Ethernet1": ["description uplink"], "Ethernet5": ["description old"], "Ethernet6": ["shutdown"]}
VERSION = {
    "eos": "Arista DCS-7050SX3\nHardware version: 11.00\nSerial number: SN123456\nSoftware image version: 4.36.2F",
    "ios": "Cisco IOS XE Software, Version 17.12.04\nCisco IOS Software [Dublin], Catalyst L3 Switch Software\ncisco C9300-24T (X86) processor\n"
           "Processor board ID FOC12345",
    "nxos": "Cisco Nexus Operating System (NX-OS) Software\n  NXOS: version 10.4(3)\n  cisco Nexus9000 C93180YC-EX Chassis\n  Processor Board ID FDO1234",
    "aoscx": "ArubaOS-CX\nVersion      : FL.10.13.1010\nBuild Date   : 2026-02-02",
    "junos": "Hostname: core\nModel: ex4300-48t\nJunos: 23.4R2.13",
    "comware": "HPE Comware Software, Version 7.1.070, Release 6710\nHPE 5130 48G uptime is 1 week",
    "plain": "Vendor Switch\nSoftware Version 3.1.4\nSerial Number: VS99",
    "dark": "% Invalid input"}
#: What a new state holds beside its kind; `minute` is how long the timers' minutes are.
DEFAULTS = {"kind": "eos", "name": "core", "config": START, "flat": ["hostname core"], "saved": None, "pending": None, "minute": 1.0,
            "archive": True, "refuse": "", "cuts": "", "answers": {}, "enable": "", "level": "#"}


class Switch:
    def __init__(self, path):
        self.path, self.draft, self.at, self.mode = path, None, "", ""
        self.load()
        if self.s["saved"] is None:
            self.s["saved"] = [self.s["config"], self.s["flat"]]
            self.store()
        self.level = self.s["level"]
        self.set = self.s["kind"] == "junos"

    def load(self):
        with open(self.path) as f:
            self.s = {**DEFAULTS, **json.load(f)}
        p = self.s["pending"]
        if p and time.time() >= p["ends"]:
            self.s["config"], self.s["flat"], self.s["pending"] = *p["before"], None
            self.store()

    def store(self):
        with open(self.path + ".new", "w") as f:
            json.dump(self.s, f)
        os.replace(self.path + ".new", self.path)

    def arm(self, minutes):
        self.s["pending"] = {"ends": time.time() + minutes * self.s["minute"], "before": json.loads(json.dumps([self.s["config"], self.s["flat"]]))}

    def cut(self):
        return bool(self.s["cuts"] and re.search(self.s["cuts"], self.text(self.s["config"], self.s["flat"])))

    # ── its terminal

    def out(self, text):
        os.write(1, text.replace("\n", "\r\n").encode())

    def prompt(self):
        n, k = self.s["name"], self.s["kind"]
        if k == "junos":
            return f"\n[edit]\nops@{n}# " if self.mode else f"\nops@{n}> "
        if k == "comware":
            return f"[{n}{'-' + self.at.replace(' ', '') if self.at else ''}]" if self.mode else f"<{n}>"
        return n + (f"({'config-s-' + self.mode[:6] if self.mode not in ('config',) else 'config'}{'-if' if self.at else ''})#" if self.mode else self.level)

    def read(self, echo=True):
        line = ""
        while True:
            c = os.read(0, 1)
            if not c:
                sys.exit(0)
            if c in b"\r\n":
                self.out("\n")
                return line
            if c == b"\x15":
                line = ""
            elif c == b"\x03":
                self.out("^C\n")
                return ""
            elif b" " <= c <= b"~":
                line += c.decode()
                if echo:
                    self.out(c.decode())

    def run(self):
        if self.cut():
            sys.exit(0)         # nobody gets in by the port that was changed
        self.out("\n" + self.prompt())
        while True:
            line = self.read().strip()
            self.load()
            if self.cut():
                sys.exit(0)
            with open(self.path + ".log", "a") as f:
                f.write(json.dumps(line) + "\n")
            if line:
                self.do(line, line.lower())
            self.out(self.prompt())

    # ── what it does

    def text(self, config, flat):
        k = self.s["kind"]
        if k == "junos":
            return "\n".join(["set version 23.4R2.13", *flat, *(f"set interfaces {i} {ln}" for i, lines in config.items() for ln in lines)])
        gap, end = ("#", "return") if k == "comware" else ("!", "end")
        out = [gap]
        for ln in flat:
            out += [ln]
        for name, lines in config.items():
            out += [gap, f"interface {name}" if not re.match(r"vlan \d", name) else name, *(f"   {ln}" for ln in lines)]
        return "\n".join([*out, gap, end])

    def bad(self):
        self.out({"junos": "           ^\nunknown command.\n", "comware": "       ^\n % Unrecognized command found at '^' position.\n"}
                 .get(self.s["kind"], "% Invalid input detected at '^' marker.\n"))

    def do(self, line, low):
        s, k = self.s, self.s["kind"]
        look = "display" if k == "comware" else "show"
        if k == "dark":
            return self.bad()
        if s["refuse"] and re.search(s["refuse"], low):
            return self.bad()
        if low.startswith(look + " "):
            return self.show(low[len(look) + 1:])
        if self.mode:
            return self.configure(line, low)
        if low in ("terminal length 0", "no page", "set cli screen-length 0", "screen-length disable"):
            return None
        if low == "enable" and self.level == ">":
            self.out("Password: ")
            self.level = "#" if self.read(echo=False) == s["enable"] else ">"
            return None if self.level == "#" else self.out("% Access denied\n")
        if low in ("exit", "quit", "logout"):
            sys.exit(0)
        if self.level == ">" and k != "junos":
            return self.bad()
        if low in ("write memory", "copy running-config startup-config", "save force") and k != "junos":
            s["saved"] = json.loads(json.dumps([s["config"], s["flat"]]))
            self.store()
            return self.out("Building configuration...\n[OK]\n")
        return getattr(self, "_" + k, self._plain)(low)

    def _plain(self, low):
        if low != "configure terminal":
            return self.bad()
        self.mode = "config"

    _nxos = _plain

    def _eos(self, low):
        m = re.fullmatch(r"configure session (\S+)(?: (commit|abort)(?: timer 00:(\d\d):00)?)?", low)
        if not m:
            return self._plain(low)
        name, act, timer = m.groups()
        drafts = self.s.setdefault("drafts", {})
        if act is None:
            self.mode, self.draft = name, json.loads(json.dumps(drafts.get(name) or [self.s["config"], self.s["flat"]]))
            return None
        if act == "abort":
            drafts.pop(name, None)
            if (self.s["pending"] or {}).get("name") == name:
                self.s["config"], self.s["flat"] = self.s["pending"]["before"]
                self.s["pending"] = None
        elif timer:
            self.arm(int(timer))
            self.s["pending"]["name"] = name
            self.s["config"], self.s["flat"] = drafts[name]
        else:
            self.s["pending"] = None
            drafts.pop(name, None)
        self.store()

    def _ios(self, low):
        s = self.s
        m = re.fullmatch(r"configure terminal revert timer (\d+)", low)
        if m and not s["archive"]:
            return self.out("%Turn config archive on before using Rollback Confirmed Change\n")
        if m:
            self.arm(int(m[1]))
            self.store()
            self.out("Rollback Confirmed Change: Backing up current running config to flash:before-1\n"
                     "%ARCHIVE_DIFF-5-ROLLBK_CNFMD_CHG_START_ABSTIMER: User: ops: Scheduled to rollback to config flash:before-1 in 2 minutes\n")
            self.mode = "config"
        elif low == "configure confirm":
            if not s["pending"]:
                return self.out("%No Rollback Confirmed Change pending\n")
            s["pending"] = None
            self.store()
        elif low == "configure revert now" and s["pending"]:
            s["config"], s["flat"], s["pending"] = *s["pending"]["before"], None
            self.store()
        else:
            return self._plain(low)

    def _aoscx(self, low):
        m = re.fullmatch(r"checkpoint auto (\d+)", low)
        if m:
            if self.s["pending"]:
                return self.out("Error: Checkpoint auto timer is already ON\n")
            self.arm(int(m[1]))
            self.store()
            return self.out(f"Auto checkpoint mode expires in {m[1]} minute(s)\n")
        if low == "checkpoint auto confirm":
            self.s["pending"] = None
            return self.store()
        return self._plain(low)

    def _junos(self, low):
        if low != "configure exclusive":
            return self.bad()
        if self.s.get("busy"):
            return self.out("error: configuration database modified\n")
        self.mode, self.draft = "config", json.loads(json.dumps([self.s["config"], self.s["flat"]]))
        self.out("warning: uncommitted changes will be discarded on exit\nEntering configuration mode\n")

    def _comware(self, low):
        if low != "system-view":
            return self.bad()
        self.mode = "config"
        self.out("System View: return to User View with Ctrl+Z.\n")

    def show(self, what):
        s, k = self.s, self.s["kind"]
        for ask, said in s["answers"].items():
            if re.fullmatch(ask, what):
                return self.out(said + "\n")
        if what in ("version", "device manuinfo"):
            return self.out(VERSION[k] + "\n")
        if what == "archive":
            return self.out("There are currently 1 archive configurations saved.\n" if s["archive"] else "Archive feature not enabled\n")
        whole = {"junos": "configuration | display set", "comware": "current-configuration"}.get(k, "running-config")
        if what == whole and (self.level == "#" or k == "junos"):
            return self.out(self.text(s["config"], s["flat"]) + "\n")
        if what in ("startup-config", "saved-configuration") and self.level == "#":
            return self.out(f"Using 900 out of 33554432 bytes\n! Last configuration change at {time.time():.0f}\n" + self.text(*s["saved"]) + "\n")
        if what.startswith("vlan"):
            return self.out("\n".join(f"{n.split()[1]:<5}{(' '.join(ln for ln in lines if ln.startswith('name')) or 'name VLAN')[5:]}"
                                      for n, lines in s["config"].items() if n.startswith("vlan ")) + "\n1    default\n")
        self.bad()

    def configure(self, line, low):
        s, k = self.s, self.s["kind"]
        held = k in ("junos", "eos") and self.draft is not None
        config, flat = self.draft if held else (s["config"], s["flat"])
        if low in ("end", "return") or (low in ("exit", "quit") and not self.at):
            if held and k == "eos":
                s.setdefault("drafts", {})[self.mode] = self.draft
                self.store()
            self.mode, self.at, self.draft = "", "", None
            return None
        if low in ("exit", "quit"):
            self.at = ""
            return None
        if k == "junos":
            return self.set_line(line, low)
        if k == "comware" and low.startswith("configuration commit"):
            if low.endswith("commit"):
                s["pending"] = None
            else:
                self.arm(int(low.split()[-1]))
            return self.store()
        off = re.match(r"(?:no|undo) (.*)", line)
        what = off[1] if off else line
        top = re.fullmatch(r"interface (\S+)|(vlan \d+)", what)
        if top:
            name = top[1] or top[2]
            if off:
                config.pop(name, None)
            else:
                config.setdefault(name, [])
                self.at = name
        elif self.at:
            word = what.split()[0]
            config[self.at] = [ln for ln in config[self.at] if ln.split()[0] != word] + ([] if off else [what])
        elif re.match(r"hostname|ip route|ntp|logging|lldp|spanning-tree", what):
            flat[:] = [ln for ln in flat if ln != what] + ([] if off else [what])
        else:
            return self.bad()
        return None if held else self.store()

    def set_line(self, line, low):
        s = self.s
        config, flat = self.draft
        m = re.fullmatch(r"(set|delete) (.+)", line)
        if m:
            whole = f"set {m[2]}"
            at = re.fullmatch(r"interfaces (\S+)(?: (.+))?", m[2])
            if at and m[1] == "set" and at[2]:
                config[at[1]] = [ln for ln in config.get(at[1], []) if ln.split()[0] != at[2].split()[0]] + [at[2]]
            elif at:
                config[at[1]] = [ln for ln in config.get(at[1], []) if at[2] and not ln.startswith(at[2])]
            elif m[1] == "set":
                flat.append(whole)
            else:
                flat[:] = [ln for ln in flat if not ln.startswith(whole)]
        elif low == "rollback 0":
            self.draft = json.loads(json.dumps([s["config"], s["flat"]]))
        elif (c := re.fullmatch(r"commit(?: confirmed (\d+))?", low)):
            if c[1]:
                self.arm(int(c[1]))
                self.out(f"commit confirmed will be automatically rolled back in {c[1]} minutes unless confirmed\n")
            else:
                s["pending"] = None
            s["config"], s["flat"] = json.loads(json.dumps(self.draft))
            self.store()
            self.out("commit complete\n")
        else:
            self.bad()


if __name__ == "__main__":
    import tty
    tty.setraw(0)
    Switch(sys.argv[1]).run()
