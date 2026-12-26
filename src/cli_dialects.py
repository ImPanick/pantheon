# SPDX-License-Identifier: AGPL-3.0-or-later
"""How each command line is changed so that a mistake takes itself back. `B2910`.

A switch that is only spoken to over SSH has no API to refuse half a change, and the
line that is wrong is often the one Pantheon came in by. The makers know: most give the
device itself a timer that puts everything back unless somebody signs in again and says
to keep it. This is the list of those, one entry for each command line, and what stands
in for a timer where there is none.

A dialect is picked by what the device says about itself (`of`), never by a person or a
model. A command line this does not know is only looked at, unless it is one of the many
that share `configure terminal`, `end` and `write memory` (`PLAIN`): there the undo is
typed, and nothing is saved until every check passed, so a restart is the last way back.

The model writes only the lines of the change ("vlan 30", "name cameras"). What goes in
front of them and after them is here, so it can't be forgotten or got wrong, and what may
not be typed at all is `never`.

Each entry names the document it was read from and the version that is for. What none of
this has met is real gear: the tests hold it against a stand-in.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from src import console_words as CW

#: Long enough to type a change and sign in again on a slow device, short enough to
#: wait out.
MINUTES = 3


class Timer(NamedTuple):
    """How the device is told to put itself back. `{id}` is this change's own name."""

    enter: Tuple[str, ...]          # instead of the dialect's `enter`
    inside: Tuple[str, ...] = ()    # after the change's lines, before leaving
    start: Tuple[str, ...] = ()     # after leaving
    keep: Tuple[str, ...] = ()      # in a new session: it stays
    drop: Tuple[str, ...] = ()      # it goes back now; without it the timer is waited out
    held: bool = False              # nothing is live until the timer starts
    #: A look, and what its answer says where the timer can't be used.
    needs: Tuple[str, str, str] = ("", "", "")


class Dialect(NamedTuple):
    name: str
    says: str                       # the maker's own name for it, for a person
    tells: str                      # in what it answers when asked what it is
    family: str = "show"
    set_lines: bool = False         # every line is `set …` or `delete …`
    quiet: Tuple[str, ...] = ("terminal length 0",)
    whole: str = CW.STATE
    kept: str = "show startup-config"      # what a restart brings back; "" where a commit is that
    enter: Tuple[str, ...] = ("configure terminal",)
    leave: str = "end"
    abandon: Tuple[str, ...] = ()   # inside, when a line was not taken
    save: str = "write memory"
    timer: Optional[Timer] = None
    source: str = ""


DIALECTS: Tuple[Dialect, ...] = (
    Dialect("eos", "Arista EOS", r"^Arista \S+|\bArista EOS\b",
            timer=Timer(enter=("configure session {id}",), start=(f"configure session {{id}} commit timer 00:{MINUTES:02d}:00",),
                        keep=("configure session {id} commit",), drop=("configure session {id} abort",), held=True),
            source="EOS 4.37 manual, session management commands"),
    Dialect("nxos", "Cisco NX-OS", r"\bNX-?OS\b|Nexus Operating System", save="copy running-config startup-config",
            source="NX-OS 10.6 configuration guides; it has no timed commit"),
    Dialect("ios", "Cisco IOS", r"\bCisco IOS\b|\bIOS[ -]XE\b",
            timer=Timer(enter=(f"configure terminal revert timer {MINUTES}",), keep=("configure confirm",), drop=("configure revert now",),
                        needs=("show archive", r"not enabled|^\s*%", "It can put itself back once its configuration archive is on: "
                               "`archive`, then `path flash:before` under it. The person types that once.")),
            source="IOS XE configuration management guide, configuration rollback confirmed change"),
    Dialect("aoscx", "HPE Aruba AOS-CX", r"\bAOS-?CX\b|\bArubaOS-CX\b", quiet=("no page",),
            timer=Timer(enter=(f"checkpoint auto {MINUTES}", "configure terminal"), keep=("checkpoint auto confirm",)),
            source="AOS-CX 10.16 fundamentals guide, checkpoint commands"),
    Dialect("junos", "Juniper Junos", r"^\s*Junos:|\bJUNOS\b", set_lines=True, quiet=("set cli screen-length 0",),
            whole="show configuration | display set", kept="", enter=("configure exclusive",), leave="exit", abandon=("rollback 0",), save="",
            timer=Timer(enter=("configure exclusive",), inside=(f"commit confirmed {MINUTES}",), keep=("configure exclusive", "commit", "exit"),
                        held=True),
            source="Junos CLI user guide, commit the configuration"),
    Dialect("comware", "H3C or HPE Comware", r"\bComware\b", family="display", quiet=("screen-length disable",),
            whole="display current-configuration", kept="display saved-configuration", enter=("system-view",), leave="return", save="save force",
            timer=Timer(enter=("system-view", f"configuration commit delay {MINUTES}"), keep=("system-view", "configuration commit", "return")),
            source="Comware 7 fundamentals configuration guide, configuration commit delay"),
)
#: The rest that share the same few lines.
PLAIN = Dialect("plain", "", r"(?!)", source="no timer is known for it")
BY_NAME: Dict[str, Dialect] = {d.name: d for d in (*DIALECTS, PLAIN)}


def of(family: str, answers: Dict[str, str]) -> Optional[Dialect]:
    """The dialect of what answered this, or None for one that is only looked at."""
    text = "\n".join(answers.values())
    for d in DIALECTS:
        if d.family == family and re.search(d.tells, text, re.M):
            return d
    return PLAIN if family == "show" else None


#: Which family's prompt this is, where nobody said: the ones that can't be mistaken
#: first. Asking what it is settles the rest.
def families(text: str) -> List[str]:
    last = next((ln.strip() for ln in reversed(text.split("\n")) if ln.strip()), "")
    if CW._PRINT_PROMPT.match(last):
        return ["print"]
    if CW._DISPLAY_PROMPT.match(last):
        return ["display"]
    if re.search(r":[~/]\S*\s*[#$]$|[$%]$", last):
        return ["unix"]
    if re.search(r"\S [#$]$", last):
        return ["get", "show"]
    return ["show"] if CW.where(text, "show")["at"] == "prompt" else []


# ── the lines of a change ────────────────────────────────────────────────────

_FIRST = re.compile(r"(?:enable|en|conf(?:ig(?:ure)?)?(?: (?:t(?:erminal)?|exclusive|private|session\b.*))?|system-view|sys|edit)", re.I)
_LAST = re.compile(r"(?:end|exit|return|quit|commit\b.*|wr(?:ite)?(?: mem(?:ory)?)?|copy run\S* start\S*|save(?: force)?)", re.I)
_OUT = re.compile(r"(?:end|return|commit\b.*|top|up)", re.I)
#: `set system …` that is not a way in.
_SYSTEM_FINE = ("ntp", "syslog", "host-name", "name-server", "time-zone", "domain-name", "domain-search")
_SET_NEVER = {
    "chassis": "it changes how the hardware starts", "groups": "it changes many things at once that can't be read here",
    "apply-groups": "it changes many things at once that can't be read here", "access": "it changes who may sign in",
    "event-options": "it runs something that can't be read here", "logical-systems": "it is a device inside the device",
    "tenants": "it is a device inside the device"}
_DISPLAY_NEVER = {
    **dict.fromkeys(("startup", "boot-loader", "restore", "configuration", "undelete", "bootrom"), "it changes what the device starts from"),
    **dict.fromkeys(("local-user", "super", "user-interface", "user-group", "domain", "hwtacacs", "radius", "public-key", "pki", "stelnet",
                     "password-control"), "it changes who may sign in, or how"),
    "irf": "it splits or joins the devices of a stack", "irf-port": "it splits or joins the devices of a stack"}


def never(d: Dialect, line: str) -> Optional[str]:
    """Why Apollo never types `line` in this dialect, whoever says yes, or None."""
    if d.set_lines:
        return _never_set(line)
    text = re.sub(r"^undo\s+", "", line.strip(), flags=re.I) if d.family == "display" else line
    if d.family == "display":
        word = text.split()[0].lower() if text.split() else ""
        why = next((w for k, w in _DISPLAY_NEVER.items() if len(word) >= 3 and k.startswith(word)), None)
        if why:
            return f"“{line}” is left to a person: {why}."
    return CW.never(text)


def _never_set(line: str) -> Optional[str]:
    try:
        text = CW.plain(line)
    except CW.LineRefused as e:
        return str(e)
    if CW._SECRET.search(text):
        return f"“{text}” holds or sets a secret. The person types that one themselves."
    if CW._JOINS.search(text):
        return f"“{text}” joins or redirects something. A line is one command."
    verb, *words = text.lower().split()
    if verb not in ("set", "delete", "activate", "deactivate"):
        return f"“{text}” is not a line of a change here: each one starts with `set` or `delete`, whole, from the top."
    if len(words) < 2:
        return f"“{text}” is left to a person: it takes in everything under “{' '.join(words) or 'the top'}”."
    why = next((w for k, w in _SET_NEVER.items() if len(words[0]) >= 3 and k.startswith(words[0])), None)
    if "system".startswith(words[0]) and len(words[0]) >= 3 and words[1] not in _SYSTEM_FINE:
        why = "it changes the way in, or who may sign in"
    if any(CW._MGMT.match(w) for w in words[:4]):
        why = "it is the port the device is managed by"
    return f"“{text}” is left to a person: {why}." if why else None


def clean_lines(d: Dialect, raw: Any, what: str, most: int = 40) -> List[str]:
    """The lines of one step, or `LineRefused`. Going in, committing and saving are
    Pantheon's, so what a model wrote of them around its lines is taken off."""
    lines = [raw] if isinstance(raw, str) else raw
    if not isinstance(lines, list) or not lines or len(lines) > most:
        raise CW.LineRefused(f"{what} types a list of lines, at most {most}.")
    out = [CW.plain(" ".join(str(ln).split())) for ln in lines if str(ln).strip() not in ("", "!", "#")]
    while out and _FIRST.fullmatch(out[0]):
        out.pop(0)
    while out and _LAST.fullmatch(out[-1]):
        out.pop()
    if not out:
        raise CW.LineRefused(f"{what} holds no line that changes anything. Write the lines themselves, such as "
                             + ("`set vlans cameras vlan-id 30`." if d.set_lines else "`vlan 30`. Going in and saving is done for you."))
    for line in out:
        if _OUT.fullmatch(line):
            raise CW.LineRefused(f"{what}: “{line}” in the middle leaves the configuration. Leave it out, or make two steps.")
        if CW.look(d.family, line):
            raise CW.LineRefused(f"{what}: “{line}” only looks. Use `infra read` with “say” for that, or a check.")
        why = never(d, line)
        if why:
            raise CW.LineRefused(f"{what}: {why}")
    return out


# ── two looks at a configuration ─────────────────────────────────────────────

#: What a saved configuration writes another way than the running one: how much room
#: it takes, and a certificate as a file instead of its bytes.
_ONLY_SAVED = re.compile(r"^\s*(?:using \d+ out of \d+ bytes.*|startup.config .*|quit|(?:[0-9A-F]{8} ?)+(?:[0-9A-F]{2,6})?|#|return)\s*$", re.I)


def as_saved(lines: List[str]) -> List[str]:
    return [re.sub(r"\s+nvram:\S+$", "", ln) for ln in lines if not _ONLY_SAVED.match(ln)]


__all__ = ["BY_NAME", "DIALECTS", "Dialect", "MINUTES", "PLAIN", "Timer", "as_saved", "clean_lines", "families", "never", "of"]
