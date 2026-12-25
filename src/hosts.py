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

import ipaddress
import json
import logging
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional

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


def may_change(host: Dict[str, Any], user: Optional[str], *, admin: bool) -> bool:
    """`B2672`. Whether `user` may approve and run a change on `host`: an
    admin on any; otherwise the person who owns it, holding
    `can_change_hosts`. A group's host is changed by an admin until group
    change rights land (phase H6)."""
    if admin:
        return True
    if host.get("local") or not user:
        return False
    if not (host.get("owner") and host["owner"].lower() == str(user).lower()):
        return False
    return may_use(user, CHANGE_PRIVILEGE)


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


def pick(name: Optional[str], user: Optional[str], *, admin: bool) -> Dict[str, Any]:
    """The enabled host called `name` that `user` may reach, with its
    credential, or `HostError` naming the ones they may."""
    hosts = list_hosts(user, admin=admin, include_disabled=False)
    if not hosts:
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
    raise HostError(f"No host you may reach is called “{name}”. Yours are "
                    + ", ".join(f"“{h['name']}”" for h in hosts) + ".")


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
            if not S._ACCOUNT.match(who) or who == "root":
                raise HostError("The login is the unprivileged account the tailnet policy lets Pantheon "
                                "in as, like pantheon-diag; never root.")
            fields["login"] = who
            change_who = str(data.get("change_login") if "change_login" in data
                             else options.get("change_login") or "").strip() or S.CHANGE_USER
            if not S._ACCOUNT.match(change_who) or change_who == "root":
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

async def diagnose(host: Dict[str, Any], verb: str, arg: str = "") -> Dict[str, Any]:
    """Ask `host` one diagnose question through its backend. Never raises."""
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


async def change(host: Dict[str, Any], command: str) -> Dict[str, Any]:
    """`B2672`. One change a person approved, run on `host` through its
    backend's change gate. Never raises."""
    command = str(command or "").strip()
    if not command:
        return {"error": "An empty command is not a change.", "exit_code": 1}
    backend = host.get("backend")
    if backend in ("ssh", "tailscale"):
        from src import host_ssh as S
        return await S.run(host, "change", command, timeout=S.CHANGE_SECONDS)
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


async def verbs(host: Dict[str, Any]) -> Dict[str, Any]:
    """The questions `host` answers, from the host itself."""
    return await diagnose(host, "", "")
