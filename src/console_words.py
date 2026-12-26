# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a line typed on a console would do, read before it is typed. `B2793`.

A console has no exit codes, no accounts of its own and nothing in between: what
is typed there is done. So this says three things about one line, for a family of
command lines and never for one product:

  * `look(family, line)`: whether it only looks. An allow-list. Whatever is not
    on it is a change, however harmless it reads.
  * `never(line)`: whether it is one Apollo never types, rehearsed or
    not: erasing, firmware, the boot path, restarting, accounts and keys, a hop to
    somewhere else, a shell under the command line. A refusal, on top of the
    rehearsal every change needs, and abbreviations are read as the device
    reads them (`wr e`, `rel`).
  * `where(text)`: what the console is waiting for, from what it last showed: a
    login, a password, a prompt and in which mode, a question, a boot loader, or
    something this does not know, where nothing is typed.

What a device answers is untrusted text. It is read here for prompts and facts,
handed on without control characters and with secrets taken out (`clean`,
`hide_secrets`), and nothing in it is ever a reason to type anything.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

#: Families of command lines, by the word they look with, never by a brand.
#: `show` is the one most switches, routers and firewalls share, `display`,
#: `get` and `print` are the other three; `bmc` is a server's management
#: controller; `other` is anything else, where Apollo reads nothing and a person
#: types.
FAMILIES = ("show", "display", "get", "print", "unix", "bmc", "other")
#: The line that signs out, where it is not `exit`.
LEAVE = {"display": "quit", "print": "/quit"}
#: The ones a rehearsed plan may change: where the whole state can be read and
#: compared, so that a rehearsal can show the undo puts everything back. A Unix
#: machine is changed over host access, which has its own gate and timer.
CHANGES = ("show",)

LINE_MAX = 250


class LineRefused(ValueError):
    """A sentence: why this line is not typed."""


def plain(line: object) -> str:
    """One printable line, or `LineRefused`. A `?` asks many devices for help the
    moment it is typed, a tab completes a word, and either changes what the line
    that is finally entered says."""
    text = str(line or "")
    if text != text.strip() or not text or len(text) > LINE_MAX:
        raise LineRefused(f"A console line is one command, at most {LINE_MAX} characters, with no space around it.")
    if not all(" " <= ch <= "~" for ch in text):
        raise LineRefused("A console line holds only plain characters: no tab, no control key, nothing unseen.")
    if "?" in text:
        raise LineRefused("A console line has no “?”: many devices answer it before the line is entered.")
    return text


# ── looks ────────────────────────────────────────────────────────────────────

#: After a `|`, what only narrows what is shown. Never what writes it somewhere.
_FILTERS = ("display", "include", "exclude", "begin", "section", "grep", "match", "except", "find", "count", "last", "no-more")
_FILTER_ARGS = re.compile(r"^[\w .:/,^*\[\]()\"'+@#%=-]*$")
#: What could carry a second command or a place to write to, on any of them.
_JOINS = re.compile(r"[;&<>`$\\{}!]")

#: `(?!-)`: a name stands there, and one that starts with a dash is an option.
_UNIX_LOOKS = tuple(re.compile(p) for p in (
    r"hostname(?: -[fsI])?", r"uptime", r"uname(?: -[a-z]+)?", r"date", r"who", r"w", r"id", r"free(?: -[a-z]+)?",
    r"df(?: -[a-zT]+)*(?: /[\w./-]*)?", r"lsblk(?: -[a-z]+)?", r"lscpu", r"lspci", r"cat /etc/os-release",
    r"cat /proc/(?:meminfo|cpuinfo|mdstat|uptime|version)", r"cat /etc/machine-id",
    r"cat /sys/class/dmi/id/(?:product_name|sys_vendor|bios_version)",
    r"ip(?: -(?:br|4|6|s|d|c=never))* (?:a|addr|address|l|link|r|route|n|neigh|neighbour|rule)(?: show(?: (?:dev )?(?!-)[\w.@-]+)?)?",
    r"ss(?: -[a-z]+)*", r"systemctl (?:--failed|status|is-active|is-enabled)(?: --no-pager)?(?: (?!-)[\w@.:-]+)?(?: --no-pager)?",
    r"journalctl(?: (?:-b|-k|-e|--no-pager|-p (?:\w+|\d)|-n \d{1,4}|-u (?!-)[\w@.:-]+))*", r"ls(?: -[a-zA-Z]+)*(?: /[\w./-]*)?",
    r"zpool (?:status|list)(?: (?!-)[\w.-]+)?", r"bridge (?:link|vlan)(?: show)?", r"ping -c [1-9] (?!-)[\w.:-]+"))

_BMC_LOOKS = re.compile(
    r"(?:racadm )?(?:getsysinfo|getversion|getsensorinfo|getled|getsvctag|getractime|getsel|hwinventory|swinventory"
    r"|get [\w.\[\]#-]+|lclog view(?: -c \w+| -n \d{1,3}| -s \w+)*|help(?: \w+)?|storage get \w+(?: -[a-z]+(?: \w+)?)*)"
    r"|show(?: -[\w ]+)?(?: /?[\w/.-]+)*", re.I)


#: The first word of a look, whole: a device may read a shorter one as another.
_LOOKS_WITH = {"show": ("show",), "display": ("display",), "get": ("get", "show")}
#: A menu's path and `print`. No `file=`, which writes, and no `follow` or
#: `interval`, which never end.
_PRINT_LOOKS = re.compile(r"/?[a-z][\w-]*(?:[ /][a-z][\w-]*)*[ /]print(?: (?:brief|detail|terse|value-list|count-only|"
                          r"without-paging|stats))*")


def look(family: str, line: str) -> bool:
    """Whether `line` only looks. False for whatever this can't say that of."""
    try:
        text = plain(line)
    except LineRefused:
        return False
    if family == "unix":
        return any(p.fullmatch(text) for p in _UNIX_LOOKS)
    if _JOINS.search(text):
        return False
    if family == "bmc":
        return "|" not in text and bool(_BMC_LOOKS.fullmatch(text))
    if family == "print":
        return bool(_PRINT_LOOKS.fullmatch(text))
    if family not in _LOOKS_WITH:
        return False
    first, *pipes = [part.strip() for part in text.split("|")]
    words = first.split()
    if words[0].lower() not in _LOOKS_WITH[family] or len(words) < 2 or not re.fullmatch(r"[\w ./:,-]+", first):
        return False
    # Words after `show` that some of them act on, write a file with, or run a line under.
    if _means(words[1], "diagnostic-information", 4) and len(words) > 2:
        return False
    if _means(words[1], "tech-support") and len(words) > 2 or any(_means(w, "redirect") for w in words[2:]):
        return False
    for part in pipes:
        head, _, rest = part.partition(" ")
        if head.lower() not in _FILTERS or not _FILTER_ARGS.match(rest):
            return False
    return True


# ── what Apollo never types ──────────────────────────────────────────────────

def _means(word: str, whole: str, least: int = 3) -> bool:
    """Whether a device would read `word` as `whole`: the word, or a beginning
    of it that is long enough to be tried."""
    w = word.lower()
    return len(w) >= min(least, len(whole)) and whole.startswith(w)


#: First words, and why. The device takes a beginning of any of them.
_NEVER_FIRST: Dict[str, str] = {
    **dict.fromkeys(("erase", "format", "delete", "squeeze", "fsck", "partition", "rmdir", "rename", "undelete"),
                    "it can remove what the device starts from"),
    **dict.fromkeys(("reload", "reboot", "restart", "boot", "bootflash", "reset", "power", "poweroff", "halt",
                     "factory-reset", "stack-unit", "hw-module", "redundancy", "switchover"),
                    "it restarts the device or changes what it starts"),
    **dict.fromkeys(("copy", "write", "install", "upgrade", "archive", "software", "firmware", "image", "restore",
                     "configure-replace", "rollback", "request", "load", "save", "commit-replace", "issu"),
                    "it writes to the device's storage or replaces what is there, and a restart is then no way back"),
    **dict.fromkeys(("username", "aaa", "tacacs-server", "radius-server", "password", "role", "userrole",
                     "enable-secret", "crypto", "certificate", "key", "passwd"),
                    "it changes who may sign in, or the keys that say so"),
    **dict.fromkeys(("ssh", "telnet", "connect", "rlogin", "rsh", "attach", "session", "remote", "ftp", "tftp", "scp",
                     "sftp", "resume", "lat", "pad"),
                    "it goes on to somewhere else, past every check on this console"),
    **dict.fromkeys(("bash", "shell", "guestshell", "run", "start", "python", "python3", "tclsh", "tcl", "expert", "system",
                     "system-shell", "event", "kron", "scheduler", "macro", "alias", "banner", "menu", "debug", "test",
                     "monitor", "send", "chassis"),
                    "it runs something under or beside the command line that can't be read here"),
    **dict.fromkeys(("line", "console", "config-register", "transport"),
                    "it changes the console itself, the way back in"),
    **dict.fromkeys(("module", "slot", "process", "do-exec", "processes", "zeroize", "linecard", "fabric", "supervisor"),
                    "it restarts part of the device, or erases it"),
    **dict.fromkeys(("privilege", "authentication", "authorization", "access-class", "deactivate", "login", "user", "group-policy"),
                    "it changes who may sign in, or how"),
}
#: Words that start the same way as one above and are ordinary.
_FINE = frozenset("""archive-log banner-exec configure config conf cost description deny default debounce default-router
    distance duplex dot1q end exit encapsulation evpn exec-timeout errdisable flowcontrol forward group ip ipv6 interface
    lacp lldp logging loopback mac mode mst mtu name neighbor network no ntp passive-interface permit port-channel
    portmode priority rd router route-map route route-target router-id remark redistribute sequence service set
    shutdown snmp-server speed spanning-tree static switchport stp storm-control tagged timers track trunk untagged vlan
    vrf vrrp vxlan untrust unit""".split())
#: More than one word, each in its place, a beginning of a word as good as the word.
_NEVER_WORDS: Tuple[Tuple[Tuple[str, ...], str], ...] = tuple((tuple(p.split()), why) for p, why in (
    ("enable secret", "it changes who may sign in"), ("enable password", "it changes who may sign in"),
    ("service password-recovery", "it closes the last way back into the device"),
    ("configure replace", "it replaces the whole configuration"), ("configure terminal force", "it takes the session of someone else"),
    ("configure network", "it reads a configuration from somewhere else"),
    ("ip ssh", "it changes the way in"), ("management ssh", "it changes the way in"),
    ("management console", "it changes the console itself"), ("management telnet", "it changes the way in"),
    ("ip http", "it changes the way in"), ("feature bash-shell", "it opens a shell under the command line"),
    ("set system", "it changes the way in"),
    ("snmp-server user", "it changes who may sign in"), ("snmp-server community", "it changes who may sign in"),
    ("service config", "it changes what the device starts from"), ("ip boot", "it changes what the device starts from"),
    ("ip telnet", "it changes the way in"), ("ip scp", "it changes the way in"), ("feature ssh", "it changes the way in"),
    ("feature telnet", "it changes the way in"), ("system services", "it changes the way in"), ("ip domain", "it changes the way in"),
))
#: A secret in a line would sit on a card, in a plan and on the console's scrollback.
_SECRET = re.compile(r"\b(pass(?:word|phrase|wd)|secret|community|key-string|pre-shared|psk|authentication-key|md5|"
                     r"shared-key|private-key)\b", re.I)

def never(line: str) -> Optional[str]:
    """Why Apollo never types `line`, rehearsed or not, or None."""
    try:
        text = plain(line)
    except LineRefused as e:
        return str(e)
    if _SECRET.search(text):
        return f"“{text}” holds or sets a secret. The person types that one themselves, on the thing's console."
    if _JOINS.search(text):
        return f"“{text}” joins or redirects something. A console line is one command."
    words = text.lower().split()
    while words and (words[0] in ("no", "do", "set") or _means(words[0], "default")) and len(words) > 1:
        # `no`, `do` and `default` stand in front of what the line is about.
        said = _words_never(words)
        if said:
            return f"“{text}” is left to a person: {said}."
        words = words[1:]
    said = _words_never(words) or _first_never(words[0])
    return f"“{text}” is left to a person: {said}." if said else None


#: What `clear` may take away: what the device learns or counts again by itself.
_CLEARS = ("counters", "mac", "arp", "ip arp", "ipv6 neighbors", "spanning-tree", "lldp", "cdp")
#: The management port, written the short ways a device takes (`ma1`, `mgmt0`),
#: or by a name some give it.
_MGMT = re.compile(r"(?:(?:ma|mg)[a-z]*(?=[\d/ -]|$)|(?:me|em|fxp|vme|oob)-?\d)")


def _words_never(words: List[str]) -> Optional[str]:
    port = words[0].startswith("int")
    for w in re.split(r"[ ,]+", " ".join(words)) if port else words[:3]:
        m = _MGMT.match(w) or (re.match(r"m\d", w) if port else None)
        if m and (m[0][-1].isdigit() or any(whole.startswith(m[0]) for whole in ("management", "mgmtethernet"))):
            return "it is the port the out-of-band network is on"
    if _means(words[0], "clear", 2) and not any(" ".join(words[1:]).startswith(c) for c in _CLEARS):
        return "it clears something the device may not get back"
    for pattern, why in _NEVER_WORDS:
        if len(words) >= len(pattern) and all(
                _means(w, p, 2)
                for w, p in zip(words, pattern)):
            return why
    return None


def _first_never(word: str) -> Optional[str]:
    if word in _FINE:
        return None
    if word in _NEVER_FIRST:
        return _NEVER_FIRST[word]
    short_for = sorted(w for w in _NEVER_FIRST if w.startswith(word))
    if short_for:
        return f"“{word}” can be short for “{short_for[0]}”. Write the whole word"
    # `bootflash:` and `mgmt0` carry on after the word.
    return next((why for w, why in _NEVER_FIRST.items() if len(w) > 3 and re.match(rf"{re.escape(w)}[^\w-]", word)), None)


# ── what the console shows ───────────────────────────────────────────────────

_CSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[PX^_][^\x1b]*(?:\x1b\\)?|[ -/]*[0-~])")


def clean(raw: bytes) -> str:
    """What was sent, as text a person or a model may read: no escape sequence,
    no control character, a backspace doing what it does."""
    text = _CSI.sub("", raw.decode("utf-8", errors="replace"))
    out: List[str] = []
    for line in text.replace("\r\n", "\n").replace("\r\r", "\r").split("\n"):
        shown: List[str] = []
        at = 0
        for ch in line:
            if ch == "\b":
                at = max(0, at - 1)
            elif ch == "\r":
                at = 0
            elif ch == "\t" or (ch.isprintable() and ch != "\ufeff"):
                shown[at:at + 1] = [" " if ch == "\t" else ch]
                at += 1
        out.append("".join(shown).rstrip())
    return "\n".join(out)


_LOADER = re.compile(
    r"^\s*(?:rommon\b.*>|switch\s*:|aboot#|loader(?:>|#)|grub(?: rescue)?>|=>|u-?boot\S*[>#]|boot(?:loader|prom)?\b\s*[>#:]|"
    r"onie\b.*[#>]|onie:?\s*/?.*#|\(initramfs\)|dracut:.*#|shell>|db>|ddb>|bios>|\(boot\).*>|grub_\S*>)\s*$", re.I)
_LOADER_TEXT = re.compile(r"press any key to (?:stop|interrupt|abort)|hit any key to stop autoboot|autoboot in|"
                          r"entering setup|boot menu|password recovery|break key", re.I)
_LOGIN = re.compile(r"(?:^|\s)(?:login|username|user name|user)\s*:\s*$", re.I)
_PASSWORD = re.compile(r"(?:password|passphrase|passcode)\b[^:\n]{0,40}:\s*$", re.I)
_QUESTION = re.compile(r"\[(?:confirm|yes/no|y/n|no|yes|n|y)\][:?]?\s*$|\((?:y(?:es)?/n(?:o)?)\)\s*:?\s*$|"
                       r"\?\s*(?:\[[^\]\n]{0,20}\]|\([^)\n]{0,20}\))?\s*:?\s*$", re.I)
_MORE = re.compile(r"-+\s*\(?more\)?.{0,30}-*\s*$|^\s*:\s*$|\(END\)\s*$|^lines \d+-\d+.*$", re.I)
_PRESS = re.compile(r"press (?:return|enter)(?: key)? to (?:get started|continue|activate)|please press enter to activate", re.I)
_SHOW_PROMPT = re.compile(r"^(?:\* ?)?(?P<name>[\w.@~/:-]{1,80}?|\([\w .-]{1,60}\))(?:\.\d+)?(?P<mode> ?\((?:conf|config|cfg|vlan|if|mst)"
                          r"[^()\n]{0,60}\))?(?P<end> ?[>#])\s*$", re.I)
#: Before the prompt of some, the line that says they are being configured.
_EDITING = re.compile(r"^\s*\[edit\b[^\]\n]*\]\s*$")
_DISPLAY_PROMPT = re.compile(r"^(?:<(?P<name>[\w.@~/-]{1,80})>|\[[~*]?(?P<conf>[\w.@~/-]{1,80})\])\s*$")
_GET_PROMPT = re.compile(r"^(?P<name>[\w.@~-]{1,80})(?P<mode> \([^()\n]{1,60}\))? (?P<end>[$#])\s*$")
_PRINT_PROMPT = re.compile(r"^\[(?P<name>[^\[\]\s]{1,80}@[^\[\]\n]{1,80})\](?: /[\w/ -]*)? ?(?:<SAFE>)?(?P<end>>)\s*$")
_UNIX_PROMPT = re.compile(r"^\S{0,80}(?:[ :][^\n]{0,80})?(?P<end>[$#%])\s*$")
_BMC_PROMPT = re.compile(r"^(?:/\w+\d*->|racadm\s*>{1,2}|.{0,40}ilo-?>|<?/?>?hpilo->|\S{0,40}->)\s*$", re.I)
_REFUSED = re.compile(r"login incorrect|login invalid|authentication failed|access denied|bad password|"
                      r"permission denied|login failed|% ?login", re.I)


def where(text: str, family: str = "show") -> Dict[str, str]:
    """What the console waits for, from the text it last showed: `{"at": …}`,
    one of `nothing`, `login`, `password`, `question`, `more`, `loader`,
    `press`, `prompt` (with `name`, `mode` and `end`) or `unknown`."""
    lines = [ln[-400:] for ln in text.split("\n") if ln.strip()]
    if not lines:
        return {"at": "nothing"}
    last = lines[-1]
    if _LOADER.match(last) or any(_LOADER_TEXT.search(ln) for ln in lines[-4:]):
        return {"at": "loader"}
    if _MORE.search(last):
        return {"at": "more"}
    if _PASSWORD.search(last):
        return {"at": "password"}
    if _LOGIN.search(last):
        return {"at": "login", "refused": "yes"} if any(_REFUSED.search(ln) for ln in lines[-6:-1]) else {"at": "login"}
    if _QUESTION.search(last):
        return {"at": "question", "asks": last.strip()[-200:]}
    if any(_PRESS.search(ln) for ln in lines[-3:]):
        return {"at": "press"}
    if family == "show":
        m = _SHOW_PROMPT.match(last)
        if m:
            editing = m["mode"] or len(lines) > 1 and _EDITING.match(lines[-2])
            return {"at": "prompt", "name": m["name"], "mode": "config" if editing else "", "end": m["end"].strip()}
    elif family == "display":
        m = _DISPLAY_PROMPT.match(last)
        if m:
            return {"at": "prompt", "name": m["name"] or m["conf"], "mode": "config" if m["conf"] else "", "end": ">"}
    elif family in ("get", "print"):
        m = (_GET_PROMPT if family == "get" else _PRINT_PROMPT).match(last)
        if m:
            return {"at": "prompt", "name": m["name"], "mode": "config" if m.groupdict().get("mode") else "", "end": m["end"]}
    elif family == "bmc" and _BMC_PROMPT.match(last):
        return {"at": "prompt", "name": last.strip(), "mode": "", "end": ">"}
    elif family == "unix":
        m = _UNIX_PROMPT.match(last)
        if m:
            return {"at": "prompt", "name": last.strip(), "mode": "", "end": m["end"]}
    return {"at": "unknown", "last": last.strip()[-200:]}


_ERRORS = re.compile(r"^\s*(?:%\s*(?!\s*(?:info|note|warning)|[A-Z][A-Z0-9_]*-\d-)\S.*|.*\binvalid (?:input|command|syntax)\b.*|"
                     r"syntax error.*|unknown command.*|error:.*|missing argument.*|.*: (?:command )?not found|"
                     r"(?:sudo|sh|bash|ip|systemctl)[:\s].*(?:failed|error|denied|cannot|no such).*|\^\s*)$", re.I)


def complaint(text: str) -> Optional[str]:
    """The line in an answer that says the command was not taken, or None. A
    device that fails without saying so is caught by the plan's checks."""
    return next((ln.strip()[:200] for ln in text.split("\n") if _ERRORS.match(ln) and ln.strip() != "^"), None)


# ── secrets in what a device shows ───────────────────────────────────────────

#: A line that speaks of a secret, whatever word order or number stands before it:
#: from that word on, only what says how it is kept is shown.
_SPEAKS = re.compile(
    r"(?P<keep>(?:(?:password|passwd|passphrase|psksecret|preshared|secret|apikey|api[_-]key|community|psk|cak|pwd)\w{0,40}|key-string|"
    r"pre-shared-key|shared-key|private-key|authentication-key|authentication(?=\s+(?:md5|sha\d*|text|key|\S+\s*$)))"
    r"(?:-name| name|-local|-remote)?[\"']?(?:\s*+[:=]\s*+|\s++))(?P<value>\S.*)", re.I)
_HOW = re.compile(r"(?:level|encrypted|enc|cipher|irreversible-cipher|simple|plain|hash|sha\d*|md5|text|ascii(?:-text)?|hex(?:adecimal)?|"
                  r"local|remote|read|write|ro|rw|key-string|\d{1,2}|0x\w{1,2}|type|auth|priv|des|3des|aes(?:-?\d+)?|v3)\b[ \t]*", re.I)
#: Values that are none, after a word that reads like one.
_NO_SECRET = re.compile(r"(?:[\"']?(?:true|false|none|null|enabled?|disabled?|yes|no|policy|recovery|encryption|aging|history|minimum|strength\S*|"
                        r"not (?:set|configured))\b.*|[\"'*\s,;}]*)$", re.I)
#: Where the secret stands beside a word that is none: a trap's community, a
#: user's two keys.
_BESIDE = re.compile(r"(?P<keep>\bsnmp(?:-server|-agent)?\s+(?:host\s+\S+|user\s+\S+|target-host\s+\S+)\s+)(?P<value>\S.*)", re.I)
_HIDE = re.compile(
    r"(?P<keep>\b(?:pass(?:word|phrase|wd)?|secret|community|key(?:-string)?|pre-shared-key|psk|authentication-key|md5|"
    r"sha\d*|shared-key|token|hash|auth|priv)\b(?:[ \t]*[:=][ \t]*|[ \t]+)(?:(?:encrypted|enc|cipher|irreversible-cipher|simple|hash|sha\d+|md5|\d{1,2}|0x\w{1,2}|type|auth|"
    r"priv|ro|rw|aes(?:-?\d+)?|des)[ \t]+)*)(?P<value>\"[^\"\n]+\"|\S+)", re.I)
_CRYPT = re.compile(r"\$(?:\d{1,2}|sha\d*|y|2[aby])\$[^\s\"']+|\b[0-9A-F]{24,}\b", re.I)
#: Words that say only how a secret is written, with the secret after them, and the rest
#: a switch keeps one behind (H3C, HPE, Aruba CX, MACsec, key chains).
_WRITTEN = re.compile(r"(?P<keep>\b(?:cipher(?:text)?|plaintext|authentication-mode[ \t]+simple|key[ \t]+\w+[ \t]+simple|key-octet-string|auth-pass|priv-pass|pmk)[ \t]+"
                      r"(?:(?:\d|cipher(?:text)?|plaintext|simple)[ \t]+)*)(?!(?:aes|3?des|chacha|suite)[\w-]*)(?P<value>\"[^\"\n]+\"|\S+)"
                      r"|(?P<user>\bsnmpv3[ \t]+user[ \t]+\S+[ \t]+)(?:auth|priv)\b.*", re.I)
#: A key's own lines, where the first and last of them are not beside them.
_BLOB = re.compile(r"(?<![\w+/=-])(?=[\w+/]*[A-Z])(?=[\w+/]*[a-z])(?=[\w+/]*\d)[A-Za-z0-9+/]{48,}={0,2}(?![\w+/=-])")
#: FortiOS calls a community a name.
_NAMED = re.compile(r"(?P<head>config system snmp community\b)(?P<rest>.*?)(?=\n(?:end|config )|\Z)", re.S | re.I)
_PEM = re.compile(r"-----BEGIN [^-\n]+-----.*?(?:-----END [^-\n]+-----|\Z)", re.S)
HIDDEN = "[hidden]"


def _unsaid(m: "re.Match[str]") -> str:
    value, how = m["value"], ""
    while (word := _HOW.match(value)) and value[word.end():].strip():
        how, value = how + word[0], value[word.end():]
    return m[0] if _NO_SECRET.match(value) else m["keep"] + how + HIDDEN


def hide_secrets(text: str) -> str:
    """What a device showed, without the values a configuration keeps secret. By
    the words beside them: a value named nothing at all is not caught, and the
    reader is told a console may hold some."""
    text = _NAMED.sub(lambda m: m["head"] + re.sub(r"(?m)^(\s*set name ).*", r"\1" + HIDDEN, m["rest"]), _PEM.sub(HIDDEN, text))
    text = _WRITTEN.sub(lambda m: (m["keep"] or m["user"]) + HIDDEN, text)
    text = _BESIDE.sub(lambda m: m["keep"] + HIDDEN, text)
    text = "\n".join(_SPEAKS.sub(_unsaid, ln, count=1) for ln in text.split("\n"))
    text = _HIDE.sub(lambda m: m["keep"] + HIDDEN, text)
    return _BLOB.sub(HIDDEN, _CRYPT.sub(HIDDEN, text))


# ── which device it is ───────────────────────────────────────────────────────

#: The looks that say so, and what each answer is read for.
IDENTITY: Dict[str, Tuple[str, ...]] = {
    "show": ("show version",),
    "display": ("display version", "display device manuinfo"),
    "get": ("get system status",),
    "print": ("/system resource print", "/system routerboard print"),
    "unix": ("cat /etc/machine-id", "uname -a", "cat /sys/class/dmi/id/product_name"),
    "bmc": ("racadm getsysinfo",), "other": ()}
_FACTS: Dict[str, Tuple[str, ...]] = {
    "serial": (r"(?:system|chassis) serial (?:number|num)\s*[:#]?\s*(\S{4,})", r"processor board id\s+(\S{4,})",
               r"service tag\s*[:=#]\s*(\S{4,})", r"serial[ _-](?:number|num|no\.?)\s*[:#]?\s*(\S{4,})",
               r"\bbarcode\s*[:=]\s*(\S{4,})", r"^([0-9a-f]{32})$"),
    "model": (r"\bboard-name\s*:\s*(\S.*)", r"^version\s*:\s*(\S+) v\d", r"device[ _]name\s*:\s*(\S.*)", r"model(?: number| name)?\s*[:#]\s*(\S.*)", r"system (?:type|model)\s*[:=]\s*(\S.*)", r"^arista (\S+)",
              r"^cisco (\S+) .*processor", r"(?:hardware|system description)\s*[:=]\s*(\S.*)"),
    "version": (r"software image version\s*:\s*(\S+)", r"(?:software|os|system software|operating system)[^\n]{0,60}?version\s*[:=]?\s*([\w.()-]+)",
                r"^version\s*:\s*\S+ (v\d[\w.()-]*)",
                r"^\s*junos:\s*(\S+)", r"^\s*version\s*[:=]?\s*([\w.()-]+)", r"\bversion\s+([\w.()-]+)", r"firmware version\s*=\s*(\S+)",
                r"^linux \S+ (\S+)"),
}


def facts(family: str, answers: Dict[str, str]) -> Dict[str, str]:
    """Serial, model and version, from what the identity looks answered. Only
    what is there: a fact this could not read is left out, never guessed."""
    # Blank lines out and one space for many: a pattern that waits for a word after
    # them would try each of them again from the next.
    text = "\n".join(re.sub(r"\s+", " ", ln) for a in answers.values() for ln in a.split("\n") if ln.strip())
    out: Dict[str, str] = {}
    for name, patterns in _FACTS.items():
        for p in patterns:
            m = re.search(p, text, re.I | re.M)
            if m:
                out[name] = " ".join(m[1].split()).strip(" ,.;")[:80]
                break
    if family == "unix":
        out["model"] = " ".join(answers.get("cat /sys/class/dmi/id/product_name", "").split())[:80] or out.get("model", "")
        if not out["model"]:
            out.pop("model")
    return out


#: The look whose answer is the whole state a rehearsal compares, and the lines
#: in it that differ between two looks at the same configuration.
STATE = "show running-config"
_DRIFTS = re.compile(r"^\s*(?:!.*|building configuration.*|current configuration.*|ntp clock-period \d+|#? ?last configuration "
                     r"change .*|(?:# ?)?(?:time|date|generated|saved|last (?:commit|changed?))\b.*(?<![\w:.])\d{1,2}:\d{2}:\d{2}(?![\w:]).*|"
                     r"show running-config.*|\s*)$", re.I)


def state_lines(text: str) -> List[str]:
    """A configuration as two looks at it can be compared."""
    return [ln.rstrip() for ln in text.split("\n") if not _DRIFTS.match(ln)]


__all__ = ["CHANGES", "FAMILIES", "HIDDEN", "IDENTITY", "LEAVE", "LINE_MAX", "LineRefused", "STATE", "clean", "complaint", "facts",
           "hide_secrets", "look", "never", "plain", "state_lines", "where"]
