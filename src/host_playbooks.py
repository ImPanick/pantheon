# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2678`–`B2680`. Playbooks: a host's named fixes, with fixed command
templates, parameters from a fixed set, and the check that proves each worked
(phase H7 of the host-access plan).

The plan the owner approved, 2026-12-22 (*"Knock them out"*): *"Each host has
named actions with fixed command templates, parameters from a fixed set, and a
verify check. For example, "restart service" (name must be one of this host's
registered services), "vacuum journal to N days", "prune stopped containers",
"fail over the VIP to the standby". Under Autopilot, Apollo can only pick a
playbook and fill its parameters."*

Three rules make a playbook something a person can approve once and trust:

  * **Every command it can run is known in advance.** A parameter is a choice
    from a fixed list: the playbook's own (`days`: 1, 3, 7, 14 or 30) or one
    the host's owner keeps (`services`, `containers`, `vms`, `cts`). So the
    set of command lines a host's playbooks can produce is finite, and the
    ones that need root are exactly the lines its setup script writes into
    `/etc/sudoers.d/pantheon-change` (`root_lines`), not a wildcard.
  * **A sealed call renders the same commands every time.** A starter
    playbook's template is code; a host's own playbook is named by its id,
    which carries a digest of its definition, so editing it makes a new id
    and an old card naming the old one is refused rather than run as the new.
    A value no longer on the host's list is refused too.
  * **It says how it is checked.** Every playbook names a diagnose question;
    the fix runs it after the steps.

Stdlib only, no I/O: `src/hosts.py` keeps the host's choices in its options.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

LISTS = ("services", "containers", "vms", "cts")
LIST_WORDS = {"services": "services", "containers": "Docker containers",
              "vms": "Proxmox VM ids", "cts": "Proxmox container ids"}
MAX_LIST = 64
MAX_CUSTOM = 16
MAX_CUSTOM_STEPS = 4
MAX_TEMPLATE_CHARS = 300
MAX_ROOT_LINES = 200
_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:+-]{0,63}$")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
_PLACEHOLDER = re.compile(r"\{([a-z_]{1,20})\}")
SUDO = "sudo -n "


class PlaybookError(ValueError):
    """A sentence for the person or the lead: why this playbook or call is refused."""


# The starter set. `family` is what it is for, shown to the owner; `params`
# names each parameter's choices, a list of the host's or the playbook's own.
# `destructive` playbooks remove something and are never run by Autopilot.
STARTERS: Dict[str, Dict[str, Any]] = {
    # Linux (systemd)
    "restart_service": {
        "family": "linux", "title": "Restart a service",
        "params": {"service": {"list": "services"}},
        "steps": [SUDO + "/usr/bin/systemctl restart {service}"],
        "check": {"verb": "service", "arg": "{service}"}, "destructive": False},
    "vacuum_journal": {
        "family": "linux", "title": "Keep only the last days of the journal",
        "params": {"days": {"choices": ["1", "3", "7", "14", "30"]}},
        "steps": [SUDO + "/usr/bin/journalctl --vacuum-time={days}d"],
        "check": {"verb": "disk", "arg": ""}, "destructive": False},
    "clean_apt_cache": {
        "family": "linux", "title": "Empty apt's downloaded packages",
        "params": {},
        "steps": [SUDO + "/usr/bin/apt-get clean"],
        "check": {"verb": "disk", "arg": ""}, "destructive": False},
    # Proxmox
    "start_vm": {
        "family": "proxmox", "title": "Start a stopped VM",
        "params": {"vmid": {"list": "vms"}},
        "steps": [SUDO + "/usr/sbin/qm start {vmid}"],
        "check": {"verb": "proxmox", "arg": ""}, "destructive": False},
    "start_ct": {
        "family": "proxmox", "title": "Start a stopped container (LXC)",
        "params": {"ctid": {"list": "cts"}},
        "steps": [SUDO + "/usr/sbin/pct start {ctid}"],
        "check": {"verb": "proxmox", "arg": ""}, "destructive": False},
    "restart_pveproxy": {
        "family": "proxmox", "title": "Restart the Proxmox web proxy",
        "params": {},
        "steps": [SUDO + "/usr/bin/systemctl restart pveproxy"],
        "check": {"verb": "service", "arg": "pveproxy"}, "destructive": False},
    # Docker
    "restart_container": {
        "family": "docker", "title": "Restart a container",
        "params": {"container": {"list": "containers"}},
        "steps": [SUDO + "/usr/bin/docker restart {container}"],
        "check": {"verb": "container", "arg": "{container}"}, "destructive": False},
    "prune_stopped_containers": {
        "family": "docker", "title": "Remove stopped containers",
        "params": {},
        "steps": [SUDO + "/usr/bin/docker container prune --force"],
        "check": {"verb": "containers", "arg": ""}, "destructive": True},
    "prune_dangling_images": {
        "family": "docker", "title": "Remove untagged images",
        "params": {},
        "steps": [SUDO + "/usr/bin/docker image prune --force"],
        "check": {"verb": "disk", "arg": ""}, "destructive": True},
    # Windows (the runner runs PowerShell as its service account)
    "windows_restart_service": {
        "family": "windows", "title": "Restart a Windows service",
        "params": {"service": {"list": "services"}},
        "steps": ["Restart-Service -Name {service} -Force"],
        "check": {"verb": "service", "arg": "{service}"}, "destructive": False},
    "windows_flush_dns": {
        "family": "windows", "title": "Flush the DNS client cache",
        "params": {},
        "steps": ["Clear-DnsClientCache"],
        "check": {"verb": "os", "arg": ""}, "destructive": False},
}
FAMILIES = ("linux", "proxmox", "docker", "windows")


# ── a host's own ─────────────────────────────────────────────────────────────

def _digest(definition: Dict[str, Any]) -> str:
    body = json.dumps({k: definition[k] for k in ("title", "params", "steps", "check", "destructive")},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()[:8]


def clean_custom(raw: Any) -> List[Dict[str, Any]]:
    """A host's own playbooks, as its owner wrote them, cleaned, each with an
    id that carries its definition's digest. `PlaybookError` says why not."""
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise PlaybookError(f"The host's own playbooks are not valid JSON: {exc.msg}.") from None
    if not isinstance(raw, list) or len(raw) > MAX_CUSTOM:
        raise PlaybookError(f"The host's own playbooks are a list of at most {MAX_CUSTOM}.")
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise PlaybookError("Each playbook is an object with a name, a title, steps and a check.")
        name = str(item.get("name") or str(item.get("id") or "").split("#")[0]).strip().lower()
        if not _ID.match(name) or name in STARTERS or name in seen:
            raise PlaybookError(f"“{name or '?'}”: a playbook's name is 2 to 40 lower-case letters, digits, "
                                "dashes or underscores, unique, and not a starter playbook's.")
        seen.add(name)
        title = " ".join(str(item.get("title") or "").split())[:80]
        if not title:
            raise PlaybookError(f"“{name}” needs a title: what it does, in a few words.")
        params = _clean_params(name, item.get("params") or {})
        steps = item.get("steps")
        if isinstance(steps, str):
            steps = [steps]
        if not isinstance(steps, list) or not steps or len(steps) > MAX_CUSTOM_STEPS:
            raise PlaybookError(f"“{name}” needs 1 to {MAX_CUSTOM_STEPS} steps.")
        clean_steps = []
        for step in steps:
            text = str(step or "").strip()
            if not text or "\n" in text or len(text) > MAX_TEMPLATE_CHARS:
                raise PlaybookError(f"“{name}”: each step is one command on one line, at most "
                                    f"{MAX_TEMPLATE_CHARS} characters.")
            for used in _PLACEHOLDER.findall(text):
                if used not in params:
                    raise PlaybookError(f"“{name}”: {{{used}}} is not one of its parameters.")
            if text.startswith(SUDO) and not text[len(SUDO):].startswith("/"):
                raise PlaybookError(f"“{name}”: a step run as root names its program by full path, "
                                    "like sudo -n /usr/bin/systemctl …, so the host's sudoers can list it.")
            clean_steps.append(text)
        check = item.get("check") or {}
        if isinstance(check, str):
            words = check.split()
            check = {"verb": words[0], "arg": " ".join(words[1:])} if words else {}
        verb = str(check.get("verb") or "").strip().lower()
        arg = str(check.get("arg") or "").strip()
        if not re.match(r"^[a-z_]{2,20}$", verb) or any(c.isspace() for c in arg):
            raise PlaybookError(f"“{name}” needs a check: a diagnose question, like "
                                "{\"verb\": \"service\", \"arg\": \"keepalived\"}.")
        for used in _PLACEHOLDER.findall(arg):
            if used not in params:
                raise PlaybookError(f"“{name}”: its check uses {{{used}}}, which is not a parameter.")
        definition = {"title": title, "params": params, "steps": clean_steps,
                      "check": {"verb": verb, "arg": arg}, "destructive": bool(item.get("destructive"))}
        out.append({"id": f"{name}#{_digest(definition)}", "name": name, "family": "own", **definition})
    return out


def _clean_params(name: str, raw: Any) -> Dict[str, Dict[str, Any]]:
    if not isinstance(raw, dict) or len(raw) > 4:
        raise PlaybookError(f"“{name}”: parameters are an object of at most 4.")
    out = {}
    for key, spec in raw.items():
        if not re.match(r"^[a-z_]{1,20}$", str(key)):
            raise PlaybookError(f"“{name}”: a parameter's name is lower-case letters and underscores.")
        if isinstance(spec, str) and spec in LISTS:
            spec = {"list": spec}
        if isinstance(spec, list):
            spec = {"choices": spec}
        if not isinstance(spec, dict):
            raise PlaybookError(f"“{name}”: {key} is a list of choices or one of the host's lists "
                                f"({', '.join(LISTS)}).")
        if spec.get("list") in LISTS:
            out[key] = {"list": spec["list"]}
            continue
        choices = [str(c).strip() for c in (spec.get("choices") or [])]
        if not choices or len(choices) > MAX_LIST or not all(_VALUE.match(c) for c in choices):
            raise PlaybookError(f"“{name}”: {key}'s choices are 1 to {MAX_LIST} plain words, like 7 or "
                                "nginx.service.")
        out[key] = {"choices": choices}
    return out


def clean_lists(raw: Any) -> Dict[str, List[str]]:
    """The host's own lists a parameter can choose from."""
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise PlaybookError("The host's lists are services, containers, vms and cts.")
    out = {}
    for key in LISTS:
        items = raw.get(key) or []
        if isinstance(items, str):
            items = [w for w in re.split(r"[\s,]+", items) if w]
        items = [str(v).strip() for v in items if str(v).strip()]
        if len(items) > MAX_LIST or not all(_VALUE.match(v) for v in items):
            raise PlaybookError(f"The host's {LIST_WORDS[key]} are up to {MAX_LIST} plain names, like "
                                "nginx or 101.")
        if items:
            out[key] = sorted(set(items), key=items.index)
    return out


def clean_enabled(raw: Any) -> List[str]:
    if not raw:
        return []
    if not isinstance(raw, list) or any(str(p) not in STARTERS for p in raw):
        raise PlaybookError(f"Pick starter playbooks from: {', '.join(STARTERS)}.")
    return [p for p in STARTERS if p in raw]


# ── what a host offers ───────────────────────────────────────────────────────

def of_host(host: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Every playbook `host` offers, by id: the starters its owner ticked and
    its own."""
    options = host.get("options") or {}
    out = {pid: dict(STARTERS[pid], id=pid, name=pid) for pid in options.get("playbooks") or []
           if pid in STARTERS}
    for own in options.get("own_playbooks") or []:
        if isinstance(own, dict) and own.get("id"):
            out[own["id"]] = own
    return out


def _choices(host: Dict[str, Any], spec: Dict[str, Any]) -> List[str]:
    if "list" in spec:
        return list(((host.get("options") or {}).get("lists") or {}).get(spec["list"]) or [])
    return list(spec.get("choices") or [])


def find(host: Dict[str, Any], playbook: str) -> Dict[str, Any]:
    """The playbook called `playbook` on `host`. A host's own is found by its
    name alone only while that name means the definition it does now."""
    offered = of_host(host)
    wanted = str(playbook or "").strip()
    if wanted in offered:
        return offered[wanted]
    if "#" not in wanted:
        own = [p for p in offered.values() if p.get("family") == "own" and p["name"] == wanted]
        if len(own) == 1:
            return own[0]
    elif any(p.get("family") == "own" and p["name"] == wanted.split("#")[0] for p in offered.values()):
        raise PlaybookError(f"“{host.get('name')}”'s playbook {wanted.split('#')[0]} has changed since this "
                            "was proposed; propose it again.")
    names = ", ".join(sorted(p["name"] for p in offered.values())) or "none"
    raise PlaybookError(f"“{host.get('name')}” has no playbook {wanted or '?'}. Its playbooks: {names}.")


def render(host: Dict[str, Any], playbook: str, params: Any) -> Tuple[Dict[str, Any], List[str], Dict[str, str]]:
    """The playbook, its commands with these parameters, and the check, or
    `PlaybookError`. Every value must be one of its parameter's choices now."""
    book = find(host, playbook)
    given = params if isinstance(params, dict) else {}
    values: Dict[str, str] = {}
    for key, spec in book["params"].items():
        value = str(given.get(key) if given.get(key) is not None else "").strip()
        choices = _choices(host, spec)
        if not choices:
            raise PlaybookError(f"“{book['name']}” needs {key}, and “{host.get('name')}” lists no "
                                f"{LIST_WORDS.get(spec.get('list'), key)} to choose from.")
        if value not in choices:
            raise PlaybookError(f"“{book['name']}”: {key} is one of {', '.join(choices)}.")
        values[key] = value
    extra = set(given) - set(book["params"])
    if extra:
        raise PlaybookError(f"“{book['name']}” takes no {', '.join(sorted(extra))}.")
    steps = [_fill(t, values) for t in book["steps"]]
    check = {"verb": book["check"]["verb"], "arg": _fill(book["check"].get("arg", ""), values)}
    return book, steps, check


def _fill(template: str, values: Dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)


def root_lines(host: Dict[str, Any]) -> List[str]:
    """Every command, with every value its lists allow now, that a playbook
    of `host` runs as root: the lines its sudoers drop-in lists (`sudo -n`
    taken off). Re-run the setup script when a list changes."""
    out: List[str] = []
    for book in of_host(host).values():
        keys = list(book["params"])
        combos: List[Dict[str, str]] = [{}]
        for key in keys:
            choices = _choices(host, book["params"][key])
            combos = [dict(c, **{key: v}) for c in combos for v in choices]
            if len(combos) > 256:
                break
        for combo in combos[:256]:
            if len(combo) != len(keys):
                continue
            for template in book["steps"]:
                if template.startswith(SUDO):
                    line = _fill(template, combo)[len(SUDO):]
                    if line not in out:
                        out.append(line)
    return out


def catalogue(host: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """The starter set, for the host form: id, title, family, what it runs."""
    enabled = set(((host or {}).get("options") or {}).get("playbooks") or [])
    return [{"id": pid, "title": b["title"], "family": b["family"], "steps": b["steps"],
             "params": b["params"], "check": b["check"], "destructive": b["destructive"],
             "enabled": pid in enabled} for pid, b in STARTERS.items()]


def text_for(host: Dict[str, Any]) -> str:
    """What the lead reads: each playbook, its parameters and their choices."""
    offered = of_host(host)
    if not offered:
        return (f"“{host.get('name')}” has no playbooks. Its owner ticks them in Settings → Host access; "
                "until then propose a fix with exact steps.")
    lines = [f"“{host.get('name')}” playbooks (play one with action play, the playbook and its params):"]
    for book in offered.values():
        params = ", ".join(f"{k} one of {', '.join(_choices(host, s)) or '(none listed)'}"
                           for k, s in book["params"].items())
        lines.append(f"- {book['id'] if book.get('family') == 'own' else book['name']}: {book['title']}"
                     + (f" ({params})" if params else "")
                     + (" — removes things; never under Autopilot" if book["destructive"] else ""))
    return "\n".join(lines)
