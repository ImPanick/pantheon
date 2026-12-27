# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hosts Apollo may reach, and who may reach each. `B2660`, phase H1 of
the host-access plan (`pantheon/host-access/plan.md`).

The owner, 2026-12-19: *"Is there a way to link shell access securely for a
users infrastructure? So that way Apollo can read the telemetry, diagnose any
potential issues flagged, and then triage as needed"*, and *"Why not options
for all 3? Depending on what the user, or teams wants to do?"*; his go,
2026-12-22: *"Knock them out"*.

WHAT A HOST IS. A row in `managed_hosts`: a name the model uses, an owner (a
person, or a group whose members share it), a backend that says how it is
reached, and the telemetry `instance` names it answers to, so an alert about
`10.0.0.5:9100` finds the machine to look at. A host's address and credential
are the owner's, typed into Settings; the model names a host and never an
address (`P17-02`'s argument, again: refused because it was never named).

THE BACKENDS. `netagent` (H1): the network agent on that machine
(`netagent/`), reached at the address and with the token its owner pasted, and
answering the diagnose tier from its own compiled table (`netagent/diag.py`).
`ssh` (H2, `B2663`): the machine's own sshd, reached with a certificate the
install's CA signs for one call and one host (`src/host_ssh.py`); the same
table answers, as the certificate's forced command. Its pinned host key and
port are `options`; it has no secret of its own.
The machine Pantheon's own network agent runs on (Settings → Networks) is
listed as `this-host` for admins, from those settings, so it is not a second
copy of them (`Law 7`). Later phases add SSH certificates, the outbound runner,
Tailscale and Teleport, each one more value of `backend`.

WHO. Reaching a host at all needs `can_use_hosts` (every admin holds it; off
for everyone else until granted). An admin reaches every host; anyone else the
hosts they own and their groups' hosts. Whether the asker is an admin is never
decided here: a route asks `require_admin` and the tool path asks the agent's
own mirror of it (`tool_execution._owner_is_admin`), and each passes `admin`
in, so this module adds no way of its own to ask the question
(`.pantheon/P11-AUTH-MAP.md` rule C).
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import secrets
import time
import uuid
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

BACKENDS = ("netagent", "ssh", "runner", "tailscale")
BACKEND_WORDS = {"netagent": "the network agent on that machine",
                 "ssh": "SSH, with a five-minute certificate",
                 "runner": "its runner, which dials Pantheon",
                 "tailscale": "Tailscale SSH, under the tailnet's policy"}
PRIVILEGE = "can_use_hosts"
CHANGE_PRIVILEGE = "can_change_hosts"
LOCAL_ID = "this-host"
LOCAL_NAME = "this-host"
MAX_NAME_CHARS = 48
MAX_INSTANCES = 16
_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,47}$")


class HostError(Exception):
    """A sentence for the person or the model: what went wrong, in words."""


# ── the store ────────────────────────────────────────────────────────────────

def _session():
    from core.database import SessionLocal
    return SessionLocal()


def _json_list(raw: Any) -> List[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _json_dict(raw: Any) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _row_dict(row) -> Dict[str, Any]:
    """Everything but the secret; only that one is set."""
    return {
        "id": row.id,
        "name": row.name,
        "owner": row.owner or "",
        "group_id": row.group_id or "",
        "backend": row.backend,
        "address": row.address,
        "has_secret": bool(row.secret),
        "options": _json_dict(row.options),
        "instances": _json_list(row.instances),
        "enabled": bool(row.enabled),
        "local": False,
    }


def local_host() -> Optional[Dict[str, Any]]:
    """The machine Pantheon's own network agent runs on, when one is set up
    in Settings → Networks; read from those settings, never copied."""
    from src import netagent_client as N
    if not N.configured():
        return None
    return {"id": LOCAL_ID, "name": LOCAL_NAME, "owner": "", "group_id": "",
            "backend": "netagent", "address": N.agent_base() or "", "has_secret": True,
            "options": {}, "instances": [], "enabled": True, "local": True}


def _all_rows(include_disabled: bool) -> List[Dict[str, Any]]:
    from core.database import ManagedHost
    db = _session()
    try:
        q = db.query(ManagedHost)
        if not include_disabled:
            q = q.filter(ManagedHost.enabled.is_(True))
        return [_row_dict(r) for r in q.order_by(ManagedHost.name).all()]
    finally:
        db.close()


# ── who ──────────────────────────────────────────────────────────────────────

def _auth():
    from src.auth_manager_access import shared_auth_manager
    return shared_auth_manager()


def may_use(user: Optional[str], privilege: str = PRIVILEGE) -> bool:
    """`user` holds `can_use_hosts` (every admin does), or the `privilege`
    named, resolved the one way every privilege is. An unanswerable question
    is a no."""
    if not user:
        return False
    try:
        from src.auth_helpers import resolve_privilege
        auth = _auth()
        if not getattr(auth, "is_configured", False):
            return False
        privs = auth.get_privileges(user) or {}
        return resolve_privilege(privs if isinstance(privs, dict) else {}, privilege) is True
    except Exception as exc:  # noqa: BLE001 — a no, said in the log
        logger.warning("could not resolve %s for %r: %s", privilege, user, exc)
        return False


def _groups_of(user: Optional[str]) -> List[str]:
    if not user:
        return []
    try:
        from src import groups
        return groups.groups_of(_auth().account_id(user))
    except Exception:  # noqa: BLE001 — no groups readable is no group's hosts
        logger.debug("groups of %r unreadable", user, exc_info=True)
        return []


def reaches(host: Dict[str, Any], user: Optional[str], *, admin: bool,
            groups: Optional[Iterable[str]] = None) -> bool:
    """Whether `user` may reach `host` at all: an admin any; otherwise their
    own and their groups'. The local host is an admin's only."""
    if admin:
        return True
    if host.get("local"):
        return False
    if host.get("owner") and user and host["owner"].lower() == str(user).lower():
        return True
    gid = host.get("group_id")
    return bool(gid) and gid in set(groups if groups is not None else _groups_of(user))


RIGHTS = ("change", "diag")
RIGHT_WORDS = {"change": "may approve fixes", "diag": "may only diagnose"}


def _role_right(role: Optional[str]) -> Optional[str]:
    """`B2675`. What a group role gives on the group's hosts by default."""
    if role in ("owner", "manager"):
        return "change"
    return "diag" if role == "member" else None


def right_on(host: Dict[str, Any], account_id: Optional[str],
             role: Optional[str] = None) -> Optional[str]:
    """`B2675`. On a group's host: `change`, `diag`, or `None` for someone not
    in the group. The group owner's per-member pick (`options.rights`) wins
    over the role's default."""
    gid = host.get("group_id")
    if not gid or not account_id:
        return None
    if role is None:
        from src import groups
        role = groups.role_of(account_id, gid)
    if role is None:
        return None
    picked = ((host.get("options") or {}).get("rights") or {}).get(account_id)
    return picked if picked in RIGHTS else _role_right(role)


def _account(user: Optional[str]) -> Optional[str]:
    try:
        return _auth().account_id(user) if user else None
    except Exception:  # noqa: BLE001 — no account readable is no right
        logger.debug("account of %r unreadable", user, exc_info=True)
        return None


def may_change(host: Dict[str, Any], user: Optional[str], *, admin: bool) -> bool:
    """`B2672`. Whether `user` may approve and run a change on `host`: an
    admin on any; otherwise someone holding `can_change_hosts` who owns it,
    or (`B2675`) who has the change right on their group's host."""
    if admin:
        return True
    if host.get("local") or not user:
        return False
    if host.get("owner"):
        if host["owner"].lower() != str(user).lower():
            return False
    elif right_on(host, _account(user)) != "change":
        return False
    return may_use(user, CHANGE_PRIVILEGE)


def runs_group(group_id: Optional[str], user: Optional[str], *, admin: bool,
               roles: Iterable[str] = ("owner",)) -> bool:
    """`B2675`. Whether `user` runs `group_id` in one of `roles` (an admin
    always does)."""
    if admin:
        return True
    if not group_id or not user:
        return False
    from src import groups
    return groups.role_of(_account(user), group_id) in set(roles)


def changers(host: Dict[str, Any]) -> List[str]:
    """`B2675`. The people a fix on `host` can be put to, in the order its
    goal is given: its owner; or, on a group's host, everyone with the change
    right, owners first. Admins are not listed: they reach every host, and an
    alert on a host nobody owns already goes to the first of them."""
    if host.get("local"):
        return []
    if host.get("owner"):
        return [host["owner"]] if may_use(host["owner"], CHANGE_PRIVILEGE) else []
    gid = host.get("group_id")
    if not gid:
        return []
    from src import groups
    auth = _auth()
    out = []
    for account_id, role in groups.members_by_rank(gid):
        if right_on(host, account_id, role) != "change":
            continue
        name = auth.username_for_id(account_id)
        if name and may_use(name, CHANGE_PRIVILEGE):
            out.append(name)
    return out


def set_right(host_id: str, username: str, right: str, *, actor: str, admin: bool) -> Dict[str, Any]:
    """`B2675`. A group's owner (or an admin) raises a member to the change
    right, lowers someone to diagnose, or (`right="default"`) puts them back
    to what their role gives. Recorded in the access audit."""
    host = load(host_id)
    if host is None or host.get("local"):
        raise HostError("That host is not here any more.")
    gid = host.get("group_id")
    if not gid:
        raise HostError("Rights are set on a group's host; this one belongs to a person.")
    if not runs_group(gid, actor, admin=admin):
        raise HostError("Only the group's owner or an admin sets who may fix its hosts.")
    right = str(right or "").strip().lower()
    if right not in RIGHTS + ("default",):
        raise HostError("The right is change, diag or default.")
    from src import groups
    auth = _auth()
    account_id = auth.account_id(str(username or "").strip())
    if not account_id or groups.role_of(account_id, gid) is None:
        raise HostError("That person is not in the host's group.")
    rights = dict((host.get("options") or {}).get("rights") or {})
    if right == "default":
        rights.pop(account_id, None)
    else:
        rights[account_id] = right
    set_options(host_id, {"rights": rights})
    _audit("host_right_set", actor, host, subject=str(username), subject_id=account_id,
           detail={"right": right})
    return load(host_id) or host


def rights_view(host: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`B2675`. Everyone in a group's host's group: name, role, their right on
    the host, and whether the group owner picked it (rather than the role)."""
    gid = host.get("group_id")
    if not gid:
        return []
    from src import groups
    auth = _auth()
    picked = (host.get("options") or {}).get("rights") or {}
    out = []
    for account_id, role in groups.members_by_rank(gid):
        name = auth.username_for_id(account_id)
        if not name:
            continue
        out.append({"username": name, "role": role, "right": right_on(host, account_id, role),
                    "picked": account_id in picked,
                    "may_fix": may_use(name, CHANGE_PRIVILEGE)})
    return out


def groups_for_setup(user: Optional[str], *, admin: bool) -> List[Dict[str, Any]]:
    """`B2675`. The groups `user` may set up a host for: every open group for
    an admin, else those they own or manage, with each one's ways in."""
    from core.database import Group, GroupMember
    account_id = _account(user)
    db = _session()
    try:
        q = db.query(Group).filter(Group.archived_at.is_(None))
        if not admin:
            q = (q.join(GroupMember, GroupMember.group_id == Group.id)
                 .filter(GroupMember.account_id == account_id, GroupMember.left_at.is_(None),
                         GroupMember.role.in_(("owner", "manager"))))
        rows = [(g.id, g.name) for g in q.order_by(Group.name).all()] if (admin or account_id) else []
    finally:
        db.close()
    return [{"id": gid, "name": name, "allowed_backends": allowed_backends(gid),
             "narrowed": isinstance((_setting(GROUP_BACKENDS_SETTING, {}) or {}).get(gid), list),
             "runs": runs_group(gid, user, admin=admin)} for gid, name in rows]


def _audit(action: str, actor: Optional[str], host: Dict[str, Any], *,
           subject: Optional[str] = None, subject_id: Optional[str] = None,
           detail: Optional[Dict[str, Any]] = None) -> None:
    """`B2675`. One hash-chained access audit row about a host."""
    try:
        from src.events import record_access_audit
        group_name = None
        if host.get("group_id"):
            from core.database import Group
            db = _session()
            try:
                g = db.query(Group).filter(Group.id == host["group_id"]).first()
                group_name = g.name if g else None
            finally:
                db.close()
        record_access_audit(action, actor=actor or "", actor_id=_account(actor),
                            subject=subject or host.get("name"), subject_id=subject_id or host.get("id"),
                            group_id=host.get("group_id") or None, group=group_name,
                            detail={"host": host.get("name"), **(detail or {})})
    except Exception:  # noqa: BLE001 — the change stands; the gap is logged
        logger.exception("access audit for host %s not recorded", host.get("name"))


def audit_root(actor: Optional[str], host: Dict[str, Any], before: Optional[Dict[str, Any]]) -> None:
    """`B2731`. A row of its own when a host starts or stops letting approved
    plans run anything as root."""
    from src.host_ssh import any_root
    if any_root(host) != bool(before and any_root(before)):
        _audit("host_root_on" if any_root(host) else "host_root_off", actor, host)


# ── which ways in ────────────────────────────────────────────────────────────

BACKENDS_SETTING = "hosts_backends"
GROUP_BACKENDS_SETTING = "hosts_group_backends"


def _setting(key: str, default: Any = None) -> Any:
    from src.settings import get_setting
    return get_setting(key, default)


def allowed_backends(group_id: Optional[str] = None) -> List[str]:
    """`B2675`. The ways in a host may use: the admin's list (every backend
    when unset), narrowed by its group's own list when it has one."""
    listed = _setting(BACKENDS_SETTING, None)
    allowed = [b for b in BACKENDS if not isinstance(listed, list) or b in listed]
    if group_id:
        narrowed = (_setting(GROUP_BACKENDS_SETTING, {}) or {}).get(group_id)
        if isinstance(narrowed, list):
            allowed = [b for b in allowed if b in narrowed]
    return allowed


def backend_refusal(backend: Optional[str], group_id: Optional[str] = None) -> Optional[str]:
    """`B2675`. The sentence when `backend` is not allowed here, else `None`."""
    if backend in allowed_backends(group_id):
        return None
    if backend not in allowed_backends(None):
        return (f"An admin has turned {backend} off as a way in to hosts (Settings → Hosts). "
                f"Allowed: {', '.join(allowed_backends(None)) or 'none'}.")
    return (f"This group's owner has turned {backend} off for its hosts. "
            f"Allowed: {', '.join(allowed_backends(group_id)) or 'none'}.")


def set_backends(backends: Any, *, actor: str, group_id: Optional[str] = None,
                 admin: bool) -> List[str]:
    """`B2675`. An admin sets the install's ways in, or a group's owner (or an
    admin) narrows them for the group's hosts. `None` for a group clears its
    narrowing. Recorded in the access audit."""
    from src.settings import load_settings, save_settings
    if backends is not None and (not isinstance(backends, list)
                                 or any(b not in BACKENDS for b in backends)):
        raise HostError(f"List the ways in from {', '.join(BACKENDS)}.")
    settings = load_settings()
    if group_id:
        if not runs_group(group_id, actor, admin=admin):
            raise HostError("Only the group's owner or an admin narrows its ways in.")
        narrowed = dict(settings.get(GROUP_BACKENDS_SETTING) or {})
        if backends is None:
            narrowed.pop(group_id, None)
        else:
            narrowed[group_id] = [b for b in BACKENDS if b in backends]
        settings[GROUP_BACKENDS_SETTING] = narrowed
    else:
        if not admin:
            raise HostError("Only an admin sets which ways in hosts may use.")
        settings[BACKENDS_SETTING] = None if backends is None else [b for b in BACKENDS if b in backends]
    save_settings(settings)
    _audit("host_backends_set", actor, {"group_id": group_id, "name": "hosts", "id": group_id or "install"},
           detail={"backends": backends})
    return allowed_backends(group_id)


def list_hosts(user: Optional[str] = None, *, admin: bool = False,
               include_disabled: bool = True, everyone: bool = False) -> List[Dict[str, Any]]:
    """The hosts `user` may reach (every host when `everyone`), the local
    host first when there is one and they may reach it."""
    rows = _all_rows(include_disabled)
    local = local_host()
    if local:
        rows = [local] + rows
    if everyone:
        return rows
    groups = [] if admin else _groups_of(user)
    return [h for h in rows if reaches(h, user, admin=admin, groups=groups)]


def any_for(user: Optional[str], *, admin: bool) -> bool:
    try:
        return bool(list_hosts(user, admin=admin, include_disabled=False))
    except Exception:  # noqa: BLE001 — no table yet is no host
        logger.debug("hosts unreadable", exc_info=True)
        return False


def load(host_id: str) -> Optional[Dict[str, Any]]:
    """The host with its credential, for reaching it. Detached."""
    if host_id == LOCAL_ID:
        local = local_host()
        if local is None:
            return None
        from src import netagent_client as N
        return dict(local, secret=N.agent_token())
    from core.database import ManagedHost
    db = _session()
    try:
        row = db.query(ManagedHost).filter(ManagedHost.id == host_id).first()
        if row is None:
            return None
        data = _row_dict(row)
        data["secret"] = row.secret or ""
        return data
    finally:
        db.close()


def load_by_name(name: Optional[str]) -> Optional[Dict[str, Any]]:
    """`B2678`. The host called `name`, whoever's, without its credential:
    what a card shows a playbook's commands from. Reaching it is `pick`'s."""
    from core.database import ManagedHost
    wanted = str(name or "").strip().lower()
    if not wanted:
        return None
    db = _session()
    try:
        row = db.query(ManagedHost).filter(ManagedHost.name == wanted).first()
        return _row_dict(row) if row is not None else None
    finally:
        db.close()


def pick(name: Optional[str], user: Optional[str], *, admin: bool, look: bool = False) -> Dict[str, Any]:
    """The enabled host called `name` that `user` may reach, with its
    credential, or `HostError` naming the ones they may. `look`: for a question,
    the name it has on the person's map does too; a change names the host itself,
    as its card did."""
    hosts = list_hosts(user, admin=admin, include_disabled=False)
    if not hosts:
        entry = _on_map(name, user, admin=admin) if name and user else None
        if entry and (entry.get("cli") or entry.get("url") and entry.get("login")):
            raise HostError(_other_way(entry))
        raise HostError("No host is set up for you. An admin, or a host's owner, adds one in "
                        "Settings → Host access.")
    wanted = str(name or "").strip().lower()
    if not wanted:
        if len(hosts) == 1:
            return load(hosts[0]["id"])
        raise HostError("Say which host: " + ", ".join(f"“{h['name']}”" for h in hosts) + ".")
    for h in hosts:
        if h["name"].lower() == wanted:
            return load(h["id"])
    entry = _on_map(name, user, admin=admin)
    on_map = next((h for h in hosts if entry and h["name"] == entry.get("host")), None)
    if on_map is not None and look:
        return load(on_map["id"])
    if entry and not entry.get("host"):
        raise HostError(_other_way(entry))
    raise HostError(f"No host you may reach is called “{name}”. "
                    + (f"On the map that is the machine whose host name is “{on_map['name']}”: use that name." if on_map is not None
                       else "Yours are " + ", ".join(f"“{h['name']}”" for h in hosts) + "."))


def _on_map(name: Any, user: Optional[str], *, admin: bool) -> Optional[Dict[str, Any]]:
    """`B2902`. The thing a name on the person's map stands for, whose `host` is the
    machine it is or the one it runs in. A person has one name for a machine, whichever
    tool asks."""
    from src import infra as I
    if not user:
        return None
    try:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            return I.pick(I.entries(db, user, admin=admin), name)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — no map to read is no name found on it
        logger.debug("the map was not read for a host's name", exc_info=True)
        return None


def _other_way(entry: Dict[str, Any]) -> str:
    """`B2915`. A switch asked for as a machine: what it is asked with instead."""
    from src.infra_plan import way_in
    asked = {"type": "“say”: a line that looks", "request": "“request”: like GET /api/status"}.get(way_in(entry))
    return f"“{entry['name']}” is not a machine these questions reach. " + (
        f"Ask it with `infra` read, its name and {asked}." if asked else
        "Nothing is set up to sign in to it yet: the person does that on it, on the Network page.")


def fix_host(summary: Optional[Dict[str, Any]], owner: Optional[str]) -> Optional[Dict[str, Any]]:
    """`B2675`. The host a waiting fix card would run on: the one its run's
    owner reaches by that name, as the fix itself resolves it. `None` when
    the card is not a fix or the host is gone."""
    name = (summary or {}).get("host") if (summary or {}).get("kind") == "host_fix" else None
    if not name or not owner:
        return None
    from src.tool_execution import _owner_is_admin
    try:
        return pick(name, owner, admin=bool(_owner_is_admin(owner)))
    except HostError:
        return None


def may_answer_fix(summary: Optional[Dict[str, Any]], owner: Optional[str], user: Optional[str],
                   *, admin: bool) -> bool:
    """`B2675`. Whether `user`, who is not the run's owner, may answer its
    fix card: they may change the host it would run on. The first answer
    wins, because the sealed approval is single use."""
    host = fix_host(summary, owner)
    return bool(host) and not host.get("local") and bool(host.get("group_id")) \
        and may_change(host, user, admin=admin)


HISTORY_ACTIONS = {
    "host_change": "ran", "host_fix_answered": "answered a fix", "host_registered": "set it up",
    "host_changed": "edited it", "host_root_on": "let approved plans run any command as root",
    "host_root_off": "took back any command as root", "host_root_once": "let one plan run its commands as root",
    "host_root_once_over": "that plan's root ended", "host_removed": "removed it", "host_right_set": "set who may fix it",
    "autopilot_on": "turned Autopilot on", "autopilot_off": "turned Autopilot off",
    "autopilot_host_on": "turned Autopilot back on here", "autopilot_host_off": "stopped Autopilot here",
}


def history(host: Dict[str, Any], *, limit: int = 100) -> List[Dict[str, Any]]:
    """`B2685`. What was done to `host`, newest first, from the hash-chained
    access audit: each command run on it (the exact text, its exit code, who
    or what approved it, the playbook), each answer to a fix on it, its
    set-up, edits and rights, and Autopilot turned on or off for it. Rows
    are read as written; nothing here can change one."""
    from src.events import access_audit_rows
    name, hid = host.get("name"), host.get("id")
    out = []
    for row in access_audit_rows(limit=5000):
        action = row.get("action")
        if action not in HISTORY_ACTIONS:
            continue
        detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
        hosts = detail.get("hosts") if isinstance(detail.get("hosts"), list) else []
        if not (detail.get("host") == name or row.get("subject_id") == hid or name in hosts):
            continue
        out.append({"at": row.get("ts"), "action": action, "words": HISTORY_ACTIONS[action],
                    "actor": row.get("actor") or "", "command": detail.get("command") or "",
                    "exit_code": detail.get("exit"), "approved_by": detail.get("approved_by") or "",
                    "playbook": detail.get("playbook") or "", "plan": detail.get("plan") or "", "refused": bool(detail.get("refused")),
                    "error": detail.get("error") or "", "decision": detail.get("decision") or "",
                    "right": detail.get("right") or "", "subject": row.get("subject") or ""})
        if len(out) >= limit:
            break
    return out


# ── telemetry's alerts ───────────────────────────────────────────────────────

def _instance_names(instance: str) -> List[str]:
    """`10.0.0.5:9100` answers to itself and to `10.0.0.5`; `[::1]:9100` to
    `::1`; `nas.lan:9100` to `nas.lan` and `nas`."""
    raw = str(instance or "").strip().lower()
    if not raw:
        return []
    names = {raw}
    host = raw
    if raw.startswith("["):
        host = raw[1:].split("]", 1)[0]
    elif raw.count(":") == 1:
        host = raw.rsplit(":", 1)[0]
    names.add(host)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        names.add(host.split(".", 1)[0])
    return sorted(n for n in names if n)


def for_instance(instance: str, *, user: Optional[str] = None, admin: bool = False,
                 everyone: bool = False) -> List[Dict[str, Any]]:
    """The enabled hosts an alert's `instance` label names: by a name in a
    host's own list, or by its own name. `user` narrows to what they reach."""
    wanted = set(_instance_names(instance))
    if not wanted:
        return []
    out = []
    for h in list_hosts(user, admin=admin, include_disabled=False, everyone=everyone):
        theirs = {h["name"].lower()} | {n for i in h.get("instances") or [] for n in _instance_names(i)}
        if wanted & theirs:
            out.append(h)
    return out


# ── saving ───────────────────────────────────────────────────────────────────

def _clean_instances(raw: Any) -> List[str]:
    if raw in (None, ""):
        return []
    items = raw if isinstance(raw, list) else re.split(r"[,\s]+", str(raw))
    out: List[str] = []
    for item in items:
        value = str(item or "").strip()
        if not value:
            continue
        if len(value) > 255 or any(c.isspace() for c in value):
            raise HostError(f"“{value}” is not a telemetry instance name, like 10.0.0.5:9100 or nas.lan.")
        if value not in out:
            out.append(value)
    if len(out) > MAX_INSTANCES:
        raise HostError(f"A host answers to at most {MAX_INSTANCES} telemetry instance names.")
    return out


def validate(data: Dict[str, Any], *, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A cleaned host, or `HostError` with the sentence that says why not.
    `existing` is the row being edited: a blank secret keeps its own."""
    from src import netagent_client as N
    ex = existing or {}
    name = str(data.get("name") or ex.get("name") or "").strip().lower()
    if not _NAME.match(name):
        raise HostError(f"Give the host a name of 1 to {MAX_NAME_CHARS} lower-case letters, digits, "
                        "dots, dashes or underscores, like r430 or nas.")
    if name == LOCAL_NAME:
        raise HostError(f"“{LOCAL_NAME}” is the machine Pantheon's own network agent runs on; pick another.")
    backend = str(data.get("backend") or ex.get("backend") or "netagent").strip().lower()
    if backend not in BACKENDS:
        raise HostError(f"The way in is one of {', '.join(BACKENDS)}.")
    address = data.get("address") if "address" in data else ex.get("address")
    options = dict(ex.get("options") or {}) if ex.get("backend") == backend else {}
    secret = data.get("secret")
    secret = "" if secret is None else str(secret).strip()
    keeps_secret = existing is not None and not secret and bool(ex.get("has_secret")) \
        and ex.get("backend") == backend
    if backend == "netagent":
        base = N.parse_agent_base(str(address or ""))
        if not base:
            raise HostError("Give the network agent's address, like http://10.0.0.5:7010, with no "
                            "user name or path in it.")
        if not secret and not keeps_secret:
            raise HostError("Paste the token the network agent printed when it first started.")
    elif backend in ("ssh", "tailscale"):
        base, fields, secret, keeps_secret = _ssh_fields(data, address, options)
        if backend == "tailscale":
            # `B2669`. The account the tailnet policy lets tag:pantheon in as.
            from src import host_ssh as S
            who = str(data.get("login") if "login" in data else options.get("login") or "").strip()
            who = who or S.DIAG_USER
            if not S._ACCOUNT.match(who) or who in ("root", S.ROOT_USER, S.ONCE_USER):
                raise HostError("The login is the unprivileged account the tailnet policy lets Pantheon "
                                "in as, like pantheon-diag; never root.")
            fields["login"] = who
            change_who = str(data.get("change_login") if "change_login" in data
                             else options.get("change_login") or "").strip() or S.CHANGE_USER
            if not S._ACCOUNT.match(change_who) or change_who in ("root", S.ROOT_USER, S.ONCE_USER):
                raise HostError("The change login is an unprivileged account too, like pantheon-change; "
                                "never root.")
            fields["change_login"] = change_who
        # `B2672`. What the change account may run as root (its sudoers drop-in).
        from src import host_ssh as S
        try:
            elevate = S.clean_elevate(data["elevate"] if "elevate" in data
                                      else options.get("elevate") or [])
        except S.SSHError as no:
            raise HostError(str(no))
        if elevate:
            fields["elevate"] = elevate
        # `B2731`. Whether a plan a person approved may run anything as root.
        if (data["any_root"] if "any_root" in data else options.get("any_root")) is True:
            fields["any_root"] = True
        # `B2902`. Whether its questions may read what only root can.
        if (data["root_reads"] if "root_reads" in data else options.get("root_reads")) is True:
            fields["root_reads"] = True
        options = fields
    else:
        # `B2666`. A runner dials in, so there is no address to keep and no
        # secret: its certificate's serial (`options`) is set by enrolling.
        base, secret, keeps_secret = "", "", False
        options = {"serial": options["serial"]} if options.get("serial") else {}
    instances = _clean_instances(data["instances"] if "instances" in data else ex.get("instances"))
    owner = str(data.get("owner") if "owner" in data else ex.get("owner") or "").strip()
    group_id = str(data.get("group_id") if "group_id" in data else ex.get("group_id") or "").strip()
    if owner and group_id:
        raise HostError("A host belongs to a person or to a group, not both.")
    enabled = data.get("enabled", ex.get("enabled", True))
    refused = backend_refusal(backend, group_id or None)
    if refused and backend != ex.get("backend"):
        raise HostError(refused)
    # `B2678`. Its playbooks: the starters ticked, its own, and the lists
    # their parameters choose from. Kept whatever way in it uses.
    from src import host_playbooks as P
    was = ex.get("options") or {}
    try:
        picked = P.clean_enabled(data["playbooks"] if "playbooks" in data else was.get("playbooks"))
        lists = P.clean_lists(data["lists"] if "lists" in data else was.get("lists"))
        own = P.clean_custom(data["own_playbooks"] if "own_playbooks" in data else was.get("own_playbooks"))
    except P.PlaybookError as no:
        raise HostError(str(no))
    options = {k: v for k, v in options.items() if k not in ("playbooks", "lists", "own_playbooks")}
    options.update({k: v for k, v in (("playbooks", picked), ("lists", lists), ("own_playbooks", own)) if v})
    from src import host_ssh as S
    root = P.root_lines({"options": options})
    if len(root) > P.MAX_ROOT_LINES:
        raise HostError(f"Its playbooks would let the change account run {len(root)} commands as root; "
                        f"at most {P.MAX_ROOT_LINES}. List fewer services or containers.")
    try:
        for line in root:
            S.root_line_refusal(line)
    except S.SSHError as no:
        raise HostError(str(no))
    # `B2675`. A group's per-member rights stay with the host while it stays
    # that group's, whatever else the edit changes.
    if (owner.lower(), group_id) != ((ex.get("owner") or "").lower(), ex.get("group_id") or ""):
        # `B2731`. Whoever it belongs to now has not said that plans may be root on
        # it, nor that its questions may be.
        options = {k: v for k, v in options.items() if k not in ("any_root", "root_reads") or k in data}
    rights = (ex.get("options") or {}).get("rights")
    if rights and group_id and group_id == (ex.get("group_id") or ""):
        options = dict(options, rights=rights)
    return {"name": name, "backend": backend, "address": base, "secret": secret or None,
            "keeps_secret": keeps_secret, "instances": instances, "owner": owner or None,
            "group_id": group_id or None, "options": options,
            "enabled": bool(enabled)}


def ssh_target(address: Any, port: Any = 22):
    """An SSH host's address and port as typed, checked: a name or an
    address with no user, port or path in it, and a port from 1 to 65535.
    The host form and the key fetch both ask this."""
    from routes._validators import validate_remote_host
    raw = str(address or "").strip()
    try:
        host = validate_remote_host(raw) if raw else None
    except Exception:  # noqa: BLE001 — a refusal, in this module's words
        host = None
    if not host or "@" in raw or "/" in raw:
        raise HostError("Give the host's name or address, like 10.0.0.5 or r430.lan, with no user "
                        "name, port or path in it.")
    try:
        number = int(port or 22)
    except (TypeError, ValueError):
        number = 0
    if not 1 <= number <= 65535:
        raise HostError("The SSH port is a number from 1 to 65535.")
    return host, number


def _ssh_fields(data: Dict[str, Any], address: Any, options: Dict[str, Any]):
    """`B2663`. An SSH host's address, port and pinned host key; it keeps no
    secret, because every call's key is made and dropped with the call."""
    from src import host_ssh as S
    host, port = ssh_target(address, data.get("port", options.get("port", 22)))
    key = data.get("host_key") if "host_key" in data else options.get("host_key")
    try:
        key = S.clean_host_key(key)
    except S.SSHError as no:
        raise HostError(str(no))
    return host, {"port": port, "host_key": key}, "", False


def save_host(data: Dict[str, Any], host_id: Optional[str] = None) -> Dict[str, Any]:
    if host_id == LOCAL_ID:
        raise HostError("This host is the network agent in Settings → Networks; change it there.")
    from core.database import ManagedHost
    db = _session()
    try:
        row = None
        if host_id:
            row = db.query(ManagedHost).filter(ManagedHost.id == host_id).first()
            if row is None:
                raise HostError("That host is not here any more.")
        clean = validate(data, existing=_row_dict(row) if row is not None else None)
        clash = db.query(ManagedHost).filter(ManagedHost.name == clean["name"]).first()
        if clash is not None and (row is None or clash.id != row.id):
            raise HostError(f"A host is already called “{clean['name']}”.")
        if row is None:
            row = ManagedHost(id=uuid.uuid4().hex)
            db.add(row)
        row.name = clean["name"]
        row.backend = clean["backend"]
        row.address = clean["address"]
        row.owner = clean["owner"]
        row.group_id = clean["group_id"]
        row.instances = json.dumps(clean["instances"])
        row.options = json.dumps(clean["options"], sort_keys=True)
        if not clean["keeps_secret"]:
            row.secret = clean["secret"]
        row.enabled = clean["enabled"]
        db.commit()
        db.refresh(row)
        return _row_dict(row)
    finally:
        db.close()


def set_options(host_id: str, changes: Dict[str, Any]) -> None:
    """Merge `changes` into a host's options: what a backend records about
    itself, such as the runner certificate enrolling issued (`B2666`)."""
    from core.database import ManagedHost
    db = _session()
    try:
        row = db.query(ManagedHost).filter(ManagedHost.id == host_id).first()
        if row is None:
            raise HostError("That host is not here any more.")
        options = _json_dict(row.options)
        options.update(changes)
        row.options = json.dumps(options, sort_keys=True)
        db.commit()
    finally:
        db.close()


def delete_host(host_id: str) -> bool:
    if host_id == LOCAL_ID:
        raise HostError("This host is the network agent in Settings → Networks; remove it there.")
    from core.database import ManagedHost
    db = _session()
    try:
        row = db.query(ManagedHost).filter(ManagedHost.id == host_id).first()
        if row is None:
            return False
        if row.backend == "ssh":
            # `B2663`. Its certificates are refused from the next time the
            # host fetches the list, not only once they run out.
            from src import host_ssh as S
            S.revoke({"id": row.id})
        db.delete(row)
        db.commit()
        return True
    finally:
        db.close()


# ── asking ───────────────────────────────────────────────────────────────────

async def diagnose(host: Dict[str, Any], verb: str, arg: str = "", *, person: bool = False) -> Dict[str, Any]:
    """Ask `host` one diagnose question through its backend. Never raises.
    `person`: their own press asked, which the verbs that connect onward need."""
    from netagent.diag import PERSONS, Refusal, question
    try:
        # Held to the table here too: what follows judges the question by its name,
        # and only a name and an argument the table takes are ever sent.
        verb, arg = question(verb, arg) if verb or arg else ("", "")      # no question: which ones it answers
    except Refusal as no:
        return {"error": str(no), "refused": True, "exit_code": 1}
    if verb in PERSONS and not person:
        return {"error": f"“{verb}” is asked by a person, with “Check it” on the Network page.", "exit_code": 1}
    from src import oob
    refused = None if host.get("local") else (backend_refusal(host.get("backend"), host.get("group_id"))
                                              or await asyncio.to_thread(oob.look_refusal, host))        # `B2790`
    if refused:
        return {"error": refused, "exit_code": 1}
    refused, arg = await _elsewhere(host, verb, arg) if verb else (None, "")
    if refused:
        return {"error": refused, "exit_code": 1}
    return _said_plainly(host, verb, await _asked(host, verb, arg))


async def _elsewhere(host: Dict[str, Any], verb: str, arg: str) -> Tuple[Optional[str], str]:
    """`B2902`. Some questions have a machine look somewhere else (`ping`,
    `connects`, `certificate`, `trace`, `lookup`). Where it looks is held to what
    holds for Pantheon itself: never into a network marked untrusted, and never out
    of the networks this run may reach. A name is resolved there first, so that a
    name for such an address is refused as the address is, and it is asked by the
    address that was judged, so the name can't come to mean another in between.
    `(a sentence or None, what to ask)`."""
    from netagent import diag as D
    asked = D.VERBS[verb]
    if asked.arg not in ("target", "address:port"):
        return None, arg
    at = D._place_of(arg)[0] if asked.arg == "address:port" else arg
    places, ask = [at], arg
    try:
        ipaddress.ip_address(at)
    except ValueError:
        if asked.name != "lookup":
            found = await _asked(host, "lookup", at)
            places += _addresses(found.get("output"))[:16]
            if len(places) == 1:
                return (f"“{host.get('name')}” finds no address for {at}: " + " ".join(str(found.get("error") or found.get("output") or found.get("stderr")
                                                                                          or "nothing answered").split())[:200]), arg
            to = f"[{places[1]}]" if ":" in places[1] else places[1]
            ask = places[1] if asked.arg == "target" else (f"{at}@" if asked.name == "certificate" else "") + f"{to}:{arg.rsplit(':', 1)[1]}"
    return await asyncio.to_thread(_no_look_there, host, places), ask


def _no_look_there(host: Dict[str, Any], places: List[str]) -> Optional[str]:
    from src import networks as N
    for place in places:
        if not N.host_allowed(place):
            return f"{place} is not in the networks this run may reach, so “{host.get('name')}” was not asked to look there."
        no = N.untrusted_refusal(place)
        if no:
            return no
    return None


def _addresses(said: Any) -> List[str]:
    """The addresses that begin the lines of a lookup's answer, each once."""
    out: Dict[str, None] = {}
    for line in str(said or "").splitlines():
        word = line.split(None, 1)[:1]
        try:
            if word and "%" not in word[0] and len(line.split(None, 1)) > 1:
                ipaddress.ip_address(word[0])
                out[word[0]] = None
        except ValueError:
            continue
    return list(out)


#: As much of an answer as is read on: the table there cuts its own at 12,000.
ANSWER_CHARS = 13_000
VERBS_MOST = 200


def _shaped(got: Any) -> Dict[str, Any]:
    """What a machine answered, held to what an answer is: a machine somebody else
    got into sends what it likes, of any size and shape. A log or a service's own
    command line may hold a password, which goes no further than here."""
    from src.device_secrets import said
    if not isinstance(got, dict):
        return {"error": "it answered with something that is not an answer", "exit_code": 1}
    out: Dict[str, Any] = {k: got[k] for k in ("allowed", "refused", "timed_out", "needs_root") if isinstance(got.get(k), bool)}
    for k in ("verb", "output", "stderr", "error"):
        if got.get(k) is not None:
            text = got[k] if isinstance(got[k], str) else json.dumps(got[k])[:ANSWER_CHARS]
            out[k] = said(text if len(text) <= ANSWER_CHARS else text[:ANSWER_CHARS] + "\n… [cut here]")
    if "exit_code" in got:
        out["exit_code"] = got["exit_code"] if isinstance(got["exit_code"], int) else 1
    if isinstance(got.get("verbs"), list):
        out["verbs"] = [{k: v[:300] if isinstance(v, str) else bool(v) if v is not None else None for k, v in row.items() if k in ("verb", "says", "arg", "arg_words", "required", "area")}
                        for row in got["verbs"][:VERBS_MOST] if isinstance(row, dict)]
    return out


def _said_plainly(host: Dict[str, Any], verb: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """An answer a person can do something about: a table from before this
    question, and a question only root can answer there (`B2902`)."""
    from netagent import diag as D
    error = str(result.get("error") or "")
    if D.named(verb) in D.VERBS and "is not a diagnose verb" in error:
        return {**result, "error": f"“{host.get('name')}” was set up before Pantheon had this question. Its setup script, run "
                                   "there once more, brings the new ones (Settings → Host access)."}
    if result.get("needs_root"):
        said = "Only root can answer this in full there. Its owner can allow that in Settings → Host access (“Questions may read what only root can”)."
        return {**result, "stderr": "\n".join(t for t in (str(result.get("stderr") or "").rstrip(), said) if t)}
    return result


async def _asked(host: Dict[str, Any], verb: str, arg: str = "") -> Dict[str, Any]:
    """The question, put to the host the way it is reached, and its answer."""
    return _shaped(await _put(host, verb, arg))


async def _put(host: Dict[str, Any], verb: str, arg: str) -> Dict[str, Any]:
    if host.get("backend") == "netagent":
        from src import netagent_client as N
        return await N.diag(host, verb, arg)
    if host.get("backend") in ("ssh", "tailscale"):
        from src import host_ssh as S
        return await S.run(host, "diag", f"{verb} {arg}".strip())
    if host.get("backend") == "runner":
        from src import host_runner as R
        return await R.run(host, verb, arg)
    return {"error": f"“{host.get('name')}” is reached by {host.get('backend')}, which this "
                     "Pantheon cannot ask yet.", "exit_code": 1}


def warnings(host: Dict[str, Any]) -> List[str]:
    """What the owner should know about how a host is set up (`B2672`)."""
    from src import host_ssh as S
    out = []
    if S.same_login(host):
        out.append("The diagnose and change logins are the same account, so the tailnet policy, not "
                   "Pantheon, is all that keeps a diagnose call from changing this host. Give the change "
                   "tier its own account.")
    return out


#: `B2917`. What only root can do on any Unix machine, by the program and what it is asked.
_NEEDS_ROOT = re.compile(
    r"(?:systemctl\s+(?:start|stop|restart|reload|try-restart|reload-or-restart|enable|disable|mask|unmask|daemon-reload|reset-failed)\b"
    r"|service\s+\S+\s+(?:start|stop|restart|reload)\b"
    r"|(?:apt|apt-get|dnf|yum|zypper|apk|pkg|freebsd-update)\s+(?:update|upgrade|dist-upgrade|full-upgrade|install|remove|purge|autoremove|"
    r"reinstall|clean|autoclean|add|del|patch|refresh)\b|pacman\s+-[SRU]"
    r"|timedatectl\s+set-|hostnamectl\s+(?:set-|hostname\s+\S)|localectl\s+set-"
    r"|qm\s|pct\s|pvesh\s+(?:create|set|delete)\b|pvesm\s|pvecm\s|vzdump\s|qmrestore\s|ha-manager\s"
    r"|zpool\s+(?!status|list|get|history|iostat)\w|zfs\s+(?!list|get|diff)\w|mdadm\s|(?:lv|vg|pv)(?:create|extend|resize|remove|reduce|change|move)\s"
    r"|resize2fs\s|xfs_growfs\s|(?:u?mount)\s+\S|swapo(?:n|ff)\s|fstrim\s|mkfs\S*\s"
    r"|ufw\s+(?!status)\w|nft\s+(?!list)\w|ip6?tables(?:-restore)?\s+(?!-L|-S|--list)\S"
    r"|netplan\s+apply|ifreload\s|ifup\s|ifdown\s|ip\s+(?:addr|address|link|route|rule|neigh)\s+(?:add|del|set|change|replace|flush)\b"
    r"|sysctl\s+(?:-w|-p|--system)|modprobe\s|(?:user|group)(?:add|del|mod)\s|certbot\s+(?:renew|certonly|delete)|update-ca-certificates\b)")
#: Those whose verb may stand after options, and those where an option is the verb.
_OPTIONS_FIRST = frozenset(("systemctl", "apt", "apt-get", "dnf", "yum", "zypper", "apk", "pkg", "freebsd-update", "ip"))
_ROOT_OPTIONS = {"journalctl": ("--vacuum-", "--rotate", "--flush"),
                 "firewall-cmd": ("--add", "--remove", "--reload", "--set", "--permanent", "--runtime-to-permanent")}


def _needs_root(command: str) -> bool:
    program, *words = command.split() or [""]
    if program in _ROOT_OPTIONS:
        return any(w.startswith(_ROOT_OPTIONS[program]) for w in words)
    while words and program in _OPTIONS_FIRST and words[0].startswith("-"):
        words.pop(0)
    return bool(_NEEDS_ROOT.match(" ".join([program, *words]) + " "))


def as_root(command: str) -> str:
    """`command` with `sudo -n` before each part that only root can do, where nothing in
    it says how it becomes root. What stood in the way of half the right plans two local
    models wrote was that one word, and a person had said yes to them by then."""
    if re.search(r"\b(?:sudo|doas|su|pkexec)\b", command):
        return command
    parts, part, quote = [], "", ""
    for i, ch in enumerate(command):
        quote = "" if ch == quote else ch if not quote and ch in "'\"`" else quote
        if not quote and ch in ";&|" and part[-1:] not in (">", "\\"):
            parts += [part, ch]
            part = ""
        else:
            part += ch
    parts.append(part)
    if quote:       # it does not end as a shell would read it: left as it is
        return command
    out = []
    for p in parts:
        lead = re.match(r"\s*", p).group(0)
        named = re.match(r"(?:[A-Z_][A-Z0-9_]*=\S*\s+)*", p[len(lead):]).group(0)
        needs = _needs_root(re.sub(r"^/(?:usr/)?(?:local/)?s?bin/", "", p[len(lead) + len(named):]))
        out.append(f"{lead}sudo -n {p[len(lead):]}" if needs else p)
    return "".join(out)


#: `B2920`. What takes longer than a change may, and must not be stopped in the middle: an
#: update cut off leaves a machine half installed.
_LONG = re.compile(
    r"\b(?:apt|apt-get|dnf|yum|zypper|pacman|apk|pkg|brew|snap|flatpak|winget|choco|freebsd-update|do-release-upgrade|pveupgrade)\b"
    r"[^|;&]*\b(?:upgrade|dist-upgrade|full-upgrade|install|update|up|patch|refresh|add|-Syu\w*)\b|-Syu"
    r"|\bsoftwareupdate\b[^|;&]*\s-\w*i|\b(?:vzdump|qmrestore|pct\s+restore|qm\s+(?:move[-_]disk|importdisk|clone)|pct\s+clone|zfs\s+(?:send|receive|recv)|rsync|restic|borg|"
    r"proxmox-backup-client|pg_dump(?:all)?|pg_restore|mysqldump|docker\s+(?:compose\s+)?(?:pull|build)|podman\s+pull)\b", re.I)
LONG_MINUTES = 120
LONG_ASK_SECONDS = 5.0
#: How long nothing is said to have been run, since a slow host may only be about to
#: start it, and how long one is asked that never said it had.
LONG_START_SECONDS, LONG_SILENT_SECONDS = 20.0, 60.0


def takes_long(command: str) -> bool:
    return bool(_LONG.search(command))


async def job(host: Dict[str, Any], key: str, *, root: bool) -> Dict[str, Any]:
    """`B2920`. How a long job stands, asked once: `state` is `running`, `ended` (with
    `ok` and `said`), `lost` where the host does not know how it ended, or `silent`."""
    got = await _sent(host, f"@ended {key}", root=root)
    if root and got.get("long") == "unknown":       # it ran on what was lent once, whose jobs the change account may ask after
        got = await _sent(host, f"@ended {key}", root=False)
    if got.get("long") == "ended":
        said = "\n".join(t for t in ((got.get("output") or "").rstrip(), (got.get("stderr") or "").rstrip()) if t)
        return {"state": "ended", "ok": not got.get("error") and got.get("exit_code") == 0, "said": str(got.get("error") or said)}
    return {"state": "running" if got.get("long") == "running" else "silent" if _lost(got) or got.get("held") else "lost", "ok": False, "said": ""}


async def _to_its_end(host: Dict[str, Any], command: str, *, root: bool, minutes: int, key: str = "") -> Optional[Dict[str, Any]]:
    """`B2920`. Run it on the host as a job of its own and wait for how it ended: a
    connection that breaks, or a Pantheon that restarts, does not stop it. None where the
    host's change gate is from before it could, so nothing was started."""
    key = key or secrets.token_hex(16)
    got = first = await _sent(host, "@long " + json.dumps({"id": key, "do": command, "minutes": minutes}), root=root)
    if got.get("long") != "running" and not _lost(got):
        old = got.get("exit_code") == 127 or "not a guarded change" in str(got.get("error") or "")
        return None if old else got
    began, pause, heard = time.monotonic(), 1.0, got.get("long") == "running"
    while time.monotonic() < began + minutes * 60 + 120:
        await asyncio.sleep(pause)
        pause = min(pause * 1.6, LONG_ASK_SECONDS)
        got = await _sent(host, f"@ended {key}", root=root)
        if got.get("long") == "ended":
            return {k: v for k, v in got.items() if k != "long"}
        if got.get("long") == "lost":
            return {"error": str(got.get("output") or "It was cut off."), "exit_code": 1, "unknown": True}
        if got.get("held"):
            return {"error": f"{got.get('error')} The job goes on there by itself, and how it ends is not known here.", "exit_code": 1, "unknown": True}
        if got.get("long") == "unknown" and not heard and time.monotonic() < began + LONG_START_SECONDS:
            continue
        if got.get("long") == "unknown":
            return {"error": "The connection broke before it started, so nothing was run.", "exit_code": 1} if not heard else {
                "error": "The host does not know that job any more, so how it ended is not known.", "exit_code": 1, "unknown": True}
        heard = heard or got.get("long") == "running"
        if not heard and time.monotonic() > began + LONG_SILENT_SECONDS:
            return {"error": f"{first.get('error')} Whether it started there is not known.", "exit_code": 1, "unknown": True}
    return {"error": f"It was still running after {minutes} minutes, or “{host.get('name')}” stopped answering. How it ended is not known.",
            "exit_code": 124, "timed_out": True, "unknown": True}


async def change(host: Dict[str, Any], command: str, *, root: bool = False, planned: str = "", job: str = "") -> Dict[str, Any]:
    """`B2672`. One change a person approved, run on `host` through its
    backend's change gate. `root` (`B2731`): a step of an approved plan, on a
    host that lets those run anything as root. `planned` (`B2798`): a plan's own
    step, or its way back, which its card held to the drawing already. Never
    raises."""
    command = str(command or "").strip()
    if not command:
        return {"error": "An empty command is not a change.", "exit_code": 1}
    backend = host.get("backend")
    refused = None if host.get("local") else backend_refusal(backend, host.get("group_id"))
    if refused:
        return {"error": refused, "exit_code": 1}
    from src import oob, zones
    refused = await asyncio.to_thread(oob.host_refusal, host, command, planned=planned)      # `B2790`
    if not refused and not planned:
        refused = await asyncio.to_thread(zones.host_refusal, host, command)        # `B2798`
    if refused:
        return {"error": refused, "exit_code": 1, "refused": True}
    if takes_long(command) and not command.startswith("@"):
        got = await _to_its_end(host, command, root=root, minutes=LONG_MINUTES, key=job)
        if got is not None:
            return got
    return await _sent(host, command, root=root)


async def _sent(host: Dict[str, Any], command: str, *, root: bool) -> Dict[str, Any]:
    """One line to the host's change gate, the way it is reached. Never raises."""
    backend = host.get("backend")
    if backend in ("ssh", "tailscale"):
        from src import host_ssh as S
        return await S.run(host, ("once" if host.get("lent") else "root") if root else "change", command, timeout=S.CHANGE_SECONDS)
    if backend == "runner":
        from src import host_runner as R
        return await R.run_change(host, command)
    if backend == "netagent":
        from src import netagent_client as N
        if host.get("local"):
            return await N.exec_on_host(command)
        return await N.exec_on(host, command)
    return {"error": f"“{host.get('name')}” is reached by {backend}, which cannot make changes.",
            "exit_code": 1}


#: `B2728`. How long a change with a timer waits on its host to be kept, and how
#: often Pantheon tries to get back in meanwhile.
GUARD_SECONDS = 120
MOVE_SECONDS = 15
GUARD_RETRY_SECONDS = 3.0
GUARD_RETRY_MOST = 15.0
GUARD_GRACE_SECONDS = 45.0


def moved_to(host: Dict[str, Any], address: str) -> Dict[str, Any]:
    """`host` as it is reached once the machine has another address: the way in,
    its port and its pinned key are the same."""
    was = str(host.get("address") or "")
    from src.infra import _host_address
    old = _host_address(host)
    now = f"[{address}]" if ":" in address and "://" in was else address
    return {**host, "address": was.replace(f"[{old}]", now).replace(old, now, 1) if old else address}


def set_address(host_id: str, address: str) -> None:
    """The machine answers at another address now (`B2788`, a plan moved it)."""
    from core.database import ManagedHost
    db = _session()
    try:
        row = db.query(ManagedHost).filter(ManagedHost.id == host_id).first()
        if row is not None:
            row.address = moved_to(_row_dict(row), address)["address"]
            db.commit()
    finally:
        db.close()


async def change_guarded(host: Dict[str, Any], command: str, undo: str, *, root: bool = False,
                         seconds: Optional[int] = None, planned: str = "", then: str = "") -> Dict[str, Any]:
    """`B2728`. A change that could cut the way in: the host arms `undo` first,
    runs `command`, and puts it back by itself unless Pantheon reaches it again
    over a new connection and says to keep it (`netagent/change.py`). `change`'s
    answer, with `kept` when it stands, or `put_back` when the host undid it.
    `then` (`B2788`): it moves the machine, so it is kept when Pantheon gets in at
    that address, with the key it had."""
    problem = await guard_problem(host, root=root)
    if problem:
        return {"error": f"{problem} Nothing was changed.", "exit_code": 1, "refused": True}
    key = secrets.token_hex(16)
    seconds = seconds or GUARD_SECONDS
    ends = time.monotonic() + seconds
    line = "@guarded " + json.dumps({"id": key, "do": command, "undo": undo, "seconds": int(seconds)})
    going = asyncio.ensure_future(change(host, line, root=root, planned=planned))
    if then:
        # The connection it was sent over goes with the old address, and may only hang.
        await asyncio.wait({going}, timeout=min(MOVE_SECONDS, seconds / 3))
        if not going.done():
            going.cancel()
            await asyncio.gather(going, return_exceptions=True)
    else:
        await going
    result = going.result() if going.done() and not going.cancelled() else {"error": "The connection was lost.", "exit_code": 1, "lost": True}
    there = moved_to(host, then) if then else host
    waiting = result.pop("guard", None) == key
    if not waiting and not result.pop("lost", False) and not _lost(result):
        return result           # refused: it never ran
    if then:
        result = {k: v for k, v in result.items() if k != "error"} | {"exit_code": 0}
    for pause in _pauses() if waiting or then else ():
        if time.monotonic() >= ends - GUARD_RETRY_SECONDS:
            break
        kept = await change(there, f"@keep {key}", root=root)
        if kept.get("guard") == "kept":
            return {**result, "kept": True}     # and as it ended: a failed one failed, with the way in still open
        if kept.get("guard"):
            break
        await asyncio.sleep(max(0.0, min(pause, ends - time.monotonic())))
    # Pantheon could not get back in, or never heard how it ended: the host puts
    # it back, and is asked what it did once it answers.
    await asyncio.sleep(max(0.0, ends - time.monotonic()))
    give_up = time.monotonic() + GUARD_GRACE_SECONDS
    state: Dict[str, Any] = {}
    for pause in _pauses():
        if time.monotonic() >= give_up:
            break
        state = await change(host, f"@state {key}", root=root)
        if state.get("guard") not in (None, "armed", "undoing"):
            break
        await asyncio.sleep(pause)
    if waiting and state.get("guard") == "kept":
        return {**result, "kept": True}         # it was kept, and only the word that it was got lost
    said = {"undone": "After it, Pantheon could not reach the host, so the host put it back by itself.",
            "undo_failed": "After it, Pantheon could not reach the host. The host tried to put it back and that "
                           "failed, so look at it there.",
            "failed": "The host refused it, so nothing was changed.",
            }.get(str(state.get("guard")))
    return {**{k: v for k, v in result.items() if k in ("output", "stderr")},
            "error": said or f"After it, Pantheon could not reach “{host.get('name')}”. The host puts it back by "
                             "itself, and has not answered yet.",
            "exit_code": 1, "put_back": state.get("guard") == "undone", "unknown": said is None}


def _pauses() -> Iterator[float]:
    """How long to wait between tries to get back in, longer each time: `sshd`
    since 9.8 stops answering an address that keeps failing to sign in
    (`PerSourcePenalties`: 5 seconds a failure, refused from 15), and that would
    shut Pantheon out after the host had put the way in back."""
    pause = GUARD_RETRY_SECONDS
    while True:
        yield pause
        pause = min(pause * 2, GUARD_RETRY_MOST)


async def guard_problem(host: Dict[str, Any], *, root: bool = False) -> Optional[str]:
    """Why `host` can't keep a timer now, or None: it does not answer, or its
    change gate is from before it had one. Changes nothing."""
    answer = await change(host, f"@state {'0' * 32}", root=root)
    if answer.get("guard"):
        return None
    if answer.get("error") and answer.get("exit_code") != 127 and not str(answer.get("rule") or ""):
        return str(answer["error"])
    return (f"“{host.get('name')}” has an older change gate, which can't put a change back by itself. Run its "
            "setup script there again (Settings → Host access).")


def _lost(result: Dict[str, Any]) -> bool:
    """Whether an answer says the way there broke rather than that the change
    did: it may have run, and its timer may be going."""
    return bool(result.get("error")) and not (result.get("refused") or result.get("held")
                                              or result.get("allowed") is False
                                              or result.get("refused_by") or result.get("rule"))


async def verbs(host: Dict[str, Any]) -> Dict[str, Any]:
    """The questions `host` answers, from the host itself."""
    return await diagnose(host, "", "")
