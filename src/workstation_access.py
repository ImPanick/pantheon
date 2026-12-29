# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who may use the workstation, the one call every tool makes to reach it, and
what the Settings panel is told about it — `P20-02`, `D-2026-09-30-03`.

Three conditions, all of them, in this order, and a sentence for each that
fails — because a tool that silently runs somewhere else is the one outcome
this phase exists to prevent (`P20-03`: *a turn is never silently moved*):

  1. it is on (`workstation_enabled`): an admin switched it on, or nobody
     has answered and the stack runs one (`B1720`);
  2. it has an address (the setting, or the overlay's environment);
  3. the person may use it: auth is off (the single-user owner), or their
     privileges resolve `can_use_workstation` true — which every admin's do,
     because `ADMIN_PRIVILEGES` is every declared privilege (`core/auth.py`).
     One resolver for every privilege (`src.auth_helpers.resolve_privilege`,
     `Law 13`), and no fifth way of asking "is this an admin": the question
     `.pantheon/check-auth-map.py` rule C ratchets. The first version of this
     file asked it through `owner_is_admin` and moved that
     ratchet from 43 to 44; `get_privileges` already answers it.

`routes_tools(owner)` is the question `P20-03` asks before a shell or file tool
runs: is this turn's work done in the workstation? It is the three conditions
plus the admin's `workstation_route_tools` switch.

`ensure_ready(owner)` is what a caller does before it works there: it makes the
person's account (the daemon's `ensure`) and pushes the admin's `sudo` setting
through the protocol's `config` route when the daemon's answer differs. The
daemon enforces `sudo`; Pantheon holds the setting — and a daemon that
restarted has forgotten it, so the comparison is made on every call rather than
remembered.

**ONE PERSON, ONE ACCOUNT, WHATEVER SPELLING ARRIVES.** In no-login mode the
owner reaches here as `None`, `""` or the reserved local bucket
(`src.owner_identity.DEFAULT_LOCAL_OWNER`) depending on which route built it —
`routes/chat_routes.py` alone uses both `effective_user` and
`storage_owner_for_request`. Three spellings would be three workstation homes,
and *Reset my workstation* would reset a different one from the home the
agent's tools write to. `workstation_owner` folds them into one.

**THE TOKEN NEVER LEAVES THE SERVER.** Nothing this module returns carries it:
`settings_view` says whether there is one and which layer it came from, and the
client's error sentences name the variable, never the value.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple
from urllib.parse import urlsplit

from src import workstation_client as wc
from src.workstation_client import WorkstationClient, WorkstationError
from workstation import protocol as P

logger = logging.getLogger(__name__)

PRIVILEGE = "can_use_workstation"

#: Every setting the workstation has, in the order the panel shows them. All
#: admin-only to write, all refused to the agent (`_SELF_RESTRAINT_KEYS`, and
#: the token by its suffix).
SETTING_KEYS = (
    "workstation_enabled",
    "workstation_url",
    "workstation_token",
    "workstation_tls_pin",  # `B980`
    "workstation_backend",
    "workstation_sudo",
    "workstation_network",
    "workstation_vm_memory_mib",
    "workstation_vm_cpus_max",
    # Own VM or the shared one (the owner, 2026-11-17): the default for a
    # person who has no workstation yet, and the admin's word for each person.
    "workstation_vm_placement",
    "workstation_vm_placement_people",
    # Images of your own (the owner, 2026-12-10): who runs one, by username.
    # The images themselves are the VM host's (`routes/workstation_routes.py`,
    # `/api/workstation/own-images`); the cap on one is
    # `workstation_own_image_max_gib`, an ordinary whole-number setting.
    "workstation_own_image_people",
    "workstation_route_tools",
)
_BOOL_KEYS = ("workstation_enabled", "workstation_sudo", "workstation_route_tools")
_ENUM_KEYS = {"workstation_backend": P.BACKEND_CHOICES, "workstation_network": P.NETWORK_MODES,
              "workstation_vm_placement": P.PLACEMENTS}
# It goes in an `Authorization` header, so one line of visible ASCII: a newline
# here would be a header of Pantheon's own making. The daemon mints 47
# characters (`TOKEN_PREFIX` + 32 bytes urlsafe); 512 is room for an operator's
# own scheme and no room for a pasted file.
#: The sizes the panel offers, in MiB; any whole number in the protocol's
#: bounds is stored (an operator may set one by the API).
VM_MEMORY_SIZES = (2048, 4096, 6144, 8192, 10240, 12288, 16384, 24576, 32768)
_TOKEN_RE = re.compile(r"^[\x21-\x7e]{1,512}$")

# ── what the panel is told, as words with one reading each (`Law 10`) ────────
#
# `state` is the verdict for the person asking. `probe` says whether Pantheon
# asked the daemon and whether the answer was usable — separate, because an
# admin's *Check now* probes a workstation that is switched off, and "off" and
# "answers" are both true of it.
STATE_OFF = "off"
STATE_UNCONFIGURED = "unconfigured"
STATE_NOT_PERMITTED = "not_permitted"
STATE_DOWN = "down"
STATE_UP = "up"
STATES = (STATE_OFF, STATE_UNCONFIGURED, STATE_NOT_PERMITTED, STATE_DOWN, STATE_UP)

PROBE_OK = "ok"
PROBE_FAILED = "failed"
PROBE_NOT_CHECKED = "not_checked"

# Whether the person's home was there before this look. `made_now` because the
# only way the protocol can answer "does it exist" is `ensure`, which makes it:
# the answer is honest about having been the thing that made it.
HOME_KEPT = "kept"
HOME_MADE_NOW = "made_now"
HOME_UNKNOWN = "unknown"
# `B959` (`P20-07`). Protocol v1 now answers "does it exist" without making it
# (the `account` route), so the status asks that and makes nothing: `kept` when
# the home is there, `none` when it is not yet — it is made the first time the
# person or their agent works there — and `unknown` from a daemon older than
# the route. `made_now` is no longer said by the status; it stays declared
# because a stored answer or a caller may still carry it (`Law 1`).
HOME_NONE = "none"

OFF_SENTENCE = ("The workstation is switched off. An admin turns it on in "
                "Settings → Workstation.")
# The same state, said to the person who can change it. What off costs is said
# once, under the switch on the same screen (`static/index.html`,
# `#ws-enabled-why`) — `B1241` (round 2): this sentence said it as well, 40 px
# above it ("…Nothing calls it, and the agent's shell, Python and file tools run
# inside Pantheon as they always have."; Doc 2 § 5, Workstation row).
ADMIN_OFF_SENTENCE = "The workstation is off."
UNCONFIGURED_SENTENCE = ("The workstation is on but has no address. Start it with the "
                         "workstation overlay, or set its address in Settings → Workstation.")
NOT_PERMITTED_SENTENCE = ("Your account may not use the workstation. An admin can allow it "
                          "in Settings → Users.")
UP_SENTENCE = "The workstation is answering."
# The VM backend answers before its first machine can start: the Ubuntu image
# every machine is made from is made once, the first time it is turned on.
PREPARING_SENTENCE = ("The workstation is answering and is making its machine image — Ubuntu, a "
                      "desktop, the tools and Firefox, once. With KVM that takes minutes; without "
                      "it, much longer. Your machine starts when it is done.")
IMAGE_FAILED_SENTENCE = ("The workstation is answering, but its machine image could not be made. "
                         "Its container log says why; restarting the workstation tries again.")

# `B956`. What undoes root: a new container on the same volumes. Turning `sudo`
# off rewrites the daemon's rule from then on and cannot take back a setuid
# shell, a cron entry or a root process an agent already left outside the
# homes — no daemon can, because the agent had root. Recreating the container
# keeps every home and account, the uid registry and the sudo choice (measured
# in `P20-01`'s end-to-end test). Pantheon holds no Docker socket and cannot
# run it, so the panel shows it to copy. The service name is the protocol's
# (`DEFAULT_HOST`, the compose service the overlay defines), and the overlay is
# switched on through `COMPOSE_FILE`, so the bare command finds it.
RECREATE_COMMAND = f"docker compose up -d --force-recreate {P.DEFAULT_HOST}"

# The status probe is a person waiting on a panel, not a command: a daemon that
# has not answered in this long is down as far as they are concerned. `ensure`
# can make an account and start a display, which is why it is not two seconds.
_STATUS_TIMEOUT_S = 10.0


# ── who ───────────────────────────────────────────────────────────────────────

def workstation_owner(owner: Optional[str]) -> Optional[str]:
    """The owner the workstation knows this person as. `None` is any spelling
    of nobody — the reserved local owner an auth-off install once wrote
    included (`D-2026-10-07-02` §2: there is no such install now)."""
    from src.owner_identity import DEFAULT_LOCAL_OWNER, normalize_owner
    name = normalize_owner(owner)
    if name is None or name.lower() == DEFAULT_LOCAL_OWNER.lower():
        return None
    return name


#: The accounts as a process beside the app last read them, and what the file
#: was then.
_READ_HERE: Dict[Any, Any] = {}


def _accounts() -> Any:
    """The app's accounts, or the ones on disk where this is another process (a
    server's relay, a script), which has to name a person's machine as the app
    does. None before anybody has an account."""
    from core import auth
    shared = getattr(auth, "_SHARED_AUTH_MANAGER", None)
    if shared is not None:
        return shared
    path = getattr(auth, "DEFAULT_AUTH_PATH", None)
    try:
        file = os.stat(path) if path else None
    except FileNotFoundError:
        file = None
    if file is None:
        return None
    was = (auth.AuthManager, path, file.st_mtime_ns, file.st_ino, file.st_size)
    read = _READ_HERE.get(was)
    if read is None:
        read = auth.AuthManager(path)
        _READ_HERE.clear()
        _READ_HERE[was] = read
    return read


def machine_owner(owner: Optional[str]) -> Optional[str]:
    """The word this person's workstation account, machine, phone and folders
    are named from: their username, or the one their account was given because
    the username had named another person's (`core.auth.AuthManager.machine_of`)."""
    name = workstation_owner(owner)
    named = getattr(_accounts(), "machine_of", None) if name else None
    word = named(name) if callable(named) else name
    return name if word is None or word == name.lower() else word


def account_of(owner: Optional[str]) -> str:
    """The Unix account this person works as (`protocol.account_name`)."""
    return wc.account_for(machine_owner(owner))


def admin_accounts(auth_manager: Any = None) -> List[str]:
    """`B1424`. The workstation accounts of every admin, sorted — the list the
    daemon admits to every person's projects folder (`config`'s `admins`)."""
    try:
        if auth_manager is None:
            from src.auth_manager_access import shared_auth_manager
            auth_manager = shared_auth_manager()
        users = getattr(auth_manager, "users", {}) or {}
        return sorted({account_of(name) for name, rec in users.items()
                       if isinstance(rec, dict) and rec.get("is_admin") is True})
    except Exception as e:  # noqa: BLE001 — nobody admitted is the safe answer
        logger.warning("could not list the admins for the workstation: %s", e)
        return []


def may_use(owner: Optional[str], *, auth_manager: Any = None) -> bool:
    """The privilege, resolved the way every privilege is.

    `auth_manager` is the app's own when a route asks (`request.app.state`);
    a tool asks without one and gets the manager over the shipped auth file,
    which is what the first version of this function did."""
    try:
        from src.owner_identity import normalize_owner
        name = normalize_owner(owner)
        if not name:
            return False
        if auth_manager is None:
            from src.auth_manager_access import shared_auth_manager  # `P23-07` (`PERF-M-15`)
            auth_manager = shared_auth_manager()
        if not getattr(auth_manager, "is_configured", False):
            # Auth is on and nobody has set it up: nobody is an admin yet, and
            # the workstation is a shell. The same answer the pre-setup window
            # gets from every other server-execution gate.
            return False
        from src.auth_helpers import resolve_privilege
        privs = auth_manager.get_privileges(name) or {}
        return resolve_privilege(privs if isinstance(privs, dict) else {}, PRIVILEGE) is True
    except Exception as e:  # noqa: BLE001 — an unanswerable question is a no
        logger.warning("could not resolve %s for %r: %s", PRIVILEGE, owner, e)
        return False


# ── which system (`B1747`) ─────────────────────────────────────────────────────

SYSTEM_PREF = "workstation_system"


def system_choice(owner: Optional[str]) -> str:
    """The system this person picked (their preference `SYSTEM_PREF`), or
    Ubuntu when they never did or what is stored is not one."""
    name = workstation_owner(owner)
    if not name:
        return P.DEFAULT_SYSTEM
    try:
        from routes.prefs_routes import _load_for_user
        value = (_load_for_user(name) or {}).get(SYSTEM_PREF)
    except Exception:  # noqa: BLE001 — an unreadable store is the default system
        value = None
    return value if value in P.SYSTEMS else P.DEFAULT_SYSTEM


def system_for(owner: Optional[str]) -> str:
    """The system this person's work runs on: their pick when the stack runs
    it, Ubuntu otherwise (`wc.system_in_use`)."""
    return wc.system_in_use(system_choice(owner))


def checked_system(value: Any) -> str:
    """A pick to store, or `ValueError` with the sentence. Any of the systems
    may be stored — one the stack does not run yet is the person's wish, and
    used the moment an admin starts it; until then they get Ubuntu."""
    if value is None or value == "":
        return P.DEFAULT_SYSTEM
    if value not in P.SYSTEMS:
        raise ValueError(f"“{str(value)[:40]}” is not a workstation system "
                         f"({', '.join(P.SYSTEMS)}).")
    return value


# The profile that starts each system's container (`docker-compose.yml`), as
# the panel tells an admin to switch it on.
SYSTEM_PROFILE_HINT = ("add {system} to COMPOSE_PROFILES in .env (for example "
                       "COMPOSE_PROFILES={system}) and run docker compose up -d --build.")


def systems_view(owner: Optional[str]) -> Dict[str, Any]:
    """What the System picker shows: every system, whether this stack runs
    it, the person's pick and the one they actually get."""
    offered = set(wc.systems_offered())
    chosen = system_choice(owner)
    return {
        "chosen": chosen,
        "in_use": wc.system_in_use(chosen),
        "systems": [{"id": s, "name": P.SYSTEM_NAMES[s], "runs": s in offered,
                     "how": None if s in offered or s == P.DEFAULT_SYSTEM
                     else SYSTEM_PROFILE_HINT.format(system=s)}
                    for s in P.SYSTEMS],
    }


def workstation_for(owner: Optional[str], *, auth_manager: Any = None
                    ) -> Tuple[WorkstationClient, str]:
    """`(client, account)` for this person, or a `WorkstationError` saying which
    condition failed and who can change it.

    **A caller that reads files or runs commands through the client pushes the
    admin's settings first** — `sync_config(client)`, or `ensure_ready`, which
    does it — because the daemon enforces what it was last *told*: the home
    jail follows `sudo`, the network follows the mode, and a daemon that
    restarted has forgotten both. Nothing here does it for the caller, since
    asking is a round trip and not every caller works there (`B987`). Who does:
    the routed tools (`run_in_workstation`, every call), `computer`
    (`ensure_ready`), the panel (`status_for`) and the workspace picker's two
    routes (`routes/workspace_routes.py`, since `B987`). Who does not, and
    why: the screen window's routes (`P20-05`) — a screenshot, a click and who
    holds the mouse are none of them a file or a command, and neither the jail
    nor the network applies to them — and `vet_workspace`/`describe_workspace`,
    which judge a folder by the home whatever the jail (`B968`)."""
    if not wc.enabled():
        raise WorkstationError("off", OFF_SENTENCE)
    # `B1747`: on the system this person picked, when the stack runs it.
    system = system_for(owner)
    client = wc.from_settings(system) if system != P.DEFAULT_SYSTEM else wc.from_settings()
    if client is None:
        raise WorkstationError("unconfigured", UNCONFIGURED_SENTENCE)
    if not may_use(owner, auth_manager=auth_manager):
        raise WorkstationError("not_permitted", NOT_PERMITTED_SENTENCE)
    return client, account_of(owner)


def routes_tools(owner: Optional[str], *, auth_manager: Any = None) -> bool:
    """Does this person's shell and file work run in the workstation?

    True when the workstation is on, has an address, the admin has not
    switched routing off, and the person may use it. When the workstation is
    on but DOWN this is still true — the tool then reports it down rather than
    running in Pantheon's container instead."""
    if not route_tools_wanted():
        return False
    return (wc.enabled() and wc.configured_base() is not None
            and may_use(owner, auth_manager=auth_manager))


# ── the admin's settings, read ────────────────────────────────────────────────

def _setting(key: str) -> Any:
    try:
        from src.settings import DEFAULT_SETTINGS, get_setting
        return get_setting(key, DEFAULT_SETTINGS.get(key))
    except Exception:  # noqa: BLE001 — unreadable settings are the shipped defaults
        return _DEFAULTS.get(key)


# The shipped answers, for the one case the settings module cannot be read.
# `src.settings.DEFAULT_SETTINGS` is the source; this is the fallback's copy
# and `tests/test_the_workstation_is_admin_controlled.py` pins the two equal.
_DEFAULTS = {"workstation_sudo": None, "workstation_route_tools": True,
             "workstation_network": "full", "workstation_backend": "auto",
             "workstation_vm_memory_mib": None, "workstation_vm_cpus_max": None,
             "workstation_vm_placement": P.DEFAULT_PLACEMENT,
             "workstation_vm_placement_people": {},
             "workstation_own_image_people": {}, "workstation_own_image_max_gib": 16}


def _bool(key: str, default: bool = False) -> bool:
    value = _setting(key)
    if isinstance(value, bool):
        return value
    return bool(_DEFAULTS.get(key, default))


def sudo_choice() -> Optional[bool]:
    """The admin's own answer, or None for *by backend* (the shipped default)."""
    value = _setting("workstation_sudo")
    return value if isinstance(value, bool) else None


def sudo_wanted(daemon_backend: Optional[str] = None) -> bool:
    """`B1428`. The admin's answer when they gave one; otherwise ON.

    The owner (2026-10-31): *"Agents get FULL access."* `D-2026-10-25-04` §4
    had it on in a VM and off in the shared container, where root reads
    everyone's work; the owner's word supersedes that, and an admin who shares
    the container with people who should not see each other's homes turns it
    off (the switch beside it says what root there can read). `daemon_backend`
    is kept for callers that pass it."""
    choice = sudo_choice()
    if choice is not None:
        return choice
    return True


def route_tools_wanted() -> bool:
    return _bool("workstation_route_tools")


def network_setting() -> str:
    value = _setting("workstation_network")
    return value if value in P.NETWORK_MODES else _DEFAULTS["workstation_network"]


def vm_memory_choice() -> Optional[int]:
    """The admin's size for each VM machine in MiB, or None for automatic."""
    value = _setting("workstation_vm_memory_mib")
    if isinstance(value, int) and not isinstance(value, bool) \
            and P.VM_MEMORY_MIN_MIB <= value <= P.VM_MEMORY_MAX_MIB:
        return value
    return None


def vm_cpus_max_choice() -> Optional[int]:
    """The admin's pool of processors for each VM machine, or None for every
    one the host has."""
    value = _setting("workstation_vm_cpus_max")
    if isinstance(value, int) and not isinstance(value, bool) \
            and P.VM_CPUS_MIN <= value <= P.VM_CPUS_MAX:
        return value
    return None


def vm_placement_default() -> str:
    """Where a person who has no workstation yet gets one on the VM backend:
    a machine of their own (`own`, shipped) or an account on the machine
    several people share (`shared`)."""
    value = _setting("workstation_vm_placement")
    return value if value in P.PLACEMENTS else P.DEFAULT_PLACEMENT


def vm_placement_people() -> Dict[str, str]:
    """The admin's word for each person, by Pantheon username: `own` or
    `shared`. A person not named is where their workstation was made."""
    value = _setting("workstation_vm_placement_people")
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and v in P.PLACEMENTS}


def vm_placement_wanted() -> Dict[str, Any]:
    """`config`'s `placement`: the default, and each named person by the
    workstation account they work as (`account_of`)."""
    return {"default": vm_placement_default(),
            "people": {account_of(name): where
                       for name, where in sorted(vm_placement_people().items())}}


def own_image_people() -> Dict[str, str]:
    """The admin's word for who runs an image of their own, by Pantheon
    username: `{username: image id}`. Anyone not named runs Pantheon's own
    desktop."""
    value = _setting("workstation_own_image_people")
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items()
            if isinstance(k, str) and isinstance(v, str) and P.OWN_IMAGE_ID_RE.match(v)}


def own_image_wanted() -> Dict[str, Any]:
    """`config`'s `own_images`: each named person by the workstation account
    they work as (`account_of`)."""
    return {"people": {account_of(name): image
                       for name, image in sorted(own_image_people().items())}}


def own_image_max_bytes() -> int:
    """Pantheon's cap on one image, in bytes: the admin's GiB, held to the VM
    host's own ceiling (`P.OWN_IMAGE_MAX_BYTES`) whatever is stored."""
    value = _setting("workstation_own_image_max_gib")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        value = _DEFAULTS["workstation_own_image_max_gib"]
    return min(value * 1024 ** 3, P.OWN_IMAGE_MAX_BYTES)


def backend_setting() -> str:
    """The backend in use (`auto` resolved — `wc.effective_backend`)."""
    return wc.effective_backend()


def settings_view() -> Dict[str, Any]:
    """What an admin's panel is shown. The token is `token_present` and
    `token_source` — never the value, not even to an admin."""
    base, base_source = wc.resolve_base()
    token, token_source = wc.resolve_token()
    stored_url = _setting("workstation_url")
    pin, pin_source, _raw = wc.resolve_pin()
    stored_pin = _setting("workstation_tls_pin")
    stored_pin = stored_pin if isinstance(stored_pin, str) else ""
    return {
        "enabled": wc.enabled(),
        # `B1720`. None while nobody has answered: then `enabled` is whether
        # the stack runs one.
        "enabled_choice": wc.enabled_choice(),
        "url": base or "",
        "url_source": base_source,
        "url_setting": stored_url if isinstance(stored_url, str) else "",
        "token_present": bool(token),
        "token_source": token_source,
        # `B980`. The certificate pinned for an `https://` address: the
        # fingerprint in force as the installer prints it, where it came from,
        # and what is stored here (shown — a certificate's hash is no secret).
        "tls_pin": wc.display_pin(pin),
        "tls_pin_source": pin_source,
        "tls_pin_setting": wc.display_pin(stored_pin) or stored_pin,
        "backend": backend_setting(),
        # `B1478`: the admin's choice (`auto` included), whether both local
        # backends are here, and what Pantheon can do to its containers.
        "backend_choice": wc.backend_choice(),
        "vm_configured": wc.vm_configured(),
        "sudo": sudo_wanted(),
        "sudo_choice": sudo_choice(),
        "network": network_setting(),
        # The VM workstation's memory: the admin's size, or None (automatic);
        # what automatic is on this host is the daemon's to say (`health`).
        "vm_memory_choice": vm_memory_choice(),
        "vm_memory_sizes": list(VM_MEMORY_SIZES),
        # Its pool of processors for each machine: the admin's, or None (all of
        # the host's); what the host has is the daemon's to say (`health`).
        "vm_cpus_max_choice": vm_cpus_max_choice(),
        # Own VM or the shared one: the default for new people, the admin's
        # word for each person by username, and the two words.
        "vm_placement": vm_placement_default(),
        "vm_placement_people": vm_placement_people(),
        "vm_placements": list(P.PLACEMENTS),
        # Images of your own: who runs one, by username, and Pantheon's cap on
        # one image in GiB. The images are listed by their own route.
        "own_image_people": own_image_people(),
        "own_image_max_gib": own_image_max_bytes() // 1024 ** 3,
        "route_tools": route_tools_wanted(),
        # `P16-20`. Reaching the local network, and raw-packet tools.
        "lan_reach": _bool("agent_lan_reach", True),
        # `B2502`. Commands only in a workstation, never on this machine.
        "commands_only": _bool("agent_commands_only_in_workstation", False),
        "backends": list(P.BACKEND_CHOICES),
        "network_modes": list(P.NETWORK_MODES),
        # `B956`. Shown beside `sudo` when the workstation is the container.
        "recreate_command": RECREATE_COMMAND,
    }


def validate_setting(key: str, value: Any) -> Any:
    """The value to store for one workstation key, or `ValueError` with a
    sentence saying what is wrong and what would be right.

    Refused at the door rather than stored and ignored — `P17-09`'s lesson,
    and `netagent_url`'s check applied to this address: a value the client
    would drop leaves an admin with a configured-looking workstation that
    never answers and nothing saying why. The address is stored as the origin
    the client will actually call, so the stored value and the effective one
    are the same string."""
    if key == "workstation_sudo" and value is None:
        return None   # `B1428`: back to *by backend*
    if key == "workstation_enabled" and value is None:
        return None   # `B1720`: back to *on when the stack runs one*
    if key == "workstation_vm_memory_mib":
        return _memory_size(value)
    if key == "workstation_vm_cpus_max":
        return _cpus_count(value)
    if key == "workstation_vm_placement_people":
        return _placement_people(value)
    if key == "workstation_own_image_people":
        return _own_image_people(value)
    if key in _BOOL_KEYS:
        if not isinstance(value, bool):
            raise ValueError(f"{key} is true or false.")
        return value
    if key in _ENUM_KEYS:
        allowed = _ENUM_KEYS[key]
        if not isinstance(value, str) or value.strip().lower() not in allowed:
            raise ValueError(f"{key} is one of: {', '.join(allowed)}.")
        return value.strip().lower()
    if key == "workstation_url":
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("workstation_url is text: an address such as "
                             "http://workstation:7040, or empty.")
        text = value.strip()
        if not text:
            return ""
        origin = wc.parse_base(text)
        try:
            parts = urlsplit(text)
        except ValueError:
            parts = None
        if not origin or parts is None or parts.path not in ("", "/") \
                or parts.query or parts.fragment:
            raise ValueError(
                "workstation_url must be a plain http(s) address such as "
                "http://workstation:7040 — no path, no query string, and no "
                "credentials in it. Leave it empty to use the address the "
                "workstation overlay sets.")
        return origin
    if key == "workstation_token":
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("workstation_token is text, or empty to use the pairing volume.")
        text = value.strip()
        if text and not _TOKEN_RE.match(text):
            raise ValueError("workstation_token is one line of visible characters, at most "
                             "512, with no spaces.")
        return text
    if key == "workstation_tls_pin":
        # `B980`. Stored as the 64 hex digits the client compares, from any
        # spelling `normalise_pin` reads; empty leaves it to the environment.
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("workstation_tls_pin is text: a certificate's SHA-256 "
                             "fingerprint, or empty.")
        text = value.strip()
        if not text:
            return ""
        pin = wc.normalise_pin(text)
        if pin is None:
            raise ValueError(
                "workstation_tls_pin is the SHA-256 fingerprint of the workstation's "
                "certificate — the line workstation/install.py printed, such as AB:CD:…:EF "
                f"(64 hex digits) — or empty to use {P.TLS_PIN_ENV}.")
        return pin
    raise KeyError(key)


def _memory_size(value: Any) -> Optional[int]:
    """A size the VM host will take, or None (automatic) — refused here in the
    host's own terms rather than stored and then refused at every sync."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) \
            or not P.VM_MEMORY_MIN_MIB <= value <= P.VM_MEMORY_MAX_MIB:
        raise ValueError(f"workstation_vm_memory_mib is a whole number of MiB from "
                         f"{P.VM_MEMORY_MIN_MIB} to {P.VM_MEMORY_MAX_MIB}, or empty for "
                         "automatic.")
    return value


def _cpus_count(value: Any) -> Optional[int]:
    """A pool the VM host will take, or None (every processor it has). One
    above what the host has is held there by the host, not refused."""
    if value is None:
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) \
            or not P.VM_CPUS_MIN <= value <= P.VM_CPUS_MAX:
        raise ValueError(f"workstation_vm_cpus_max is a whole number of processors from "
                         f"{P.VM_CPUS_MIN} to {P.VM_CPUS_MAX}, or empty for all of the host's.")
    return value


def _placement_people(value: Any) -> Dict[str, str]:
    """`{username: "own"|"shared"}`, or `ValueError` saying what is wrong. A
    person given null (or an empty word) is taken off the list: their
    workstation stays where it was made."""
    from src.owner_identity import normalize_owner
    words = " or ".join(P.PLACEMENTS)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"workstation_vm_placement_people maps each username to {words}.")
    out: Dict[str, str] = {}
    for name, where in value.items():
        person = normalize_owner(name) if isinstance(name, str) else None
        if not person:
            raise ValueError(f"workstation_vm_placement_people: “{name}” is not a username.")
        if where is None or (isinstance(where, str) and not where.strip()):
            continue
        where = where.strip().lower() if isinstance(where, str) else where
        if where not in P.PLACEMENTS:
            raise ValueError(f"workstation_vm_placement_people: {person} is {words}.")
        out[person] = where
    if len(out) > P.MAX_PLACEMENT_PEOPLE:
        raise ValueError(f"workstation_vm_placement_people names at most "
                         f"{P.MAX_PLACEMENT_PEOPLE} people.")
    return dict(sorted(out.items()))


def _known_usernames() -> Optional[Dict[str, str]]:
    """Every account's username, keyed by its lowercase spelling — or None
    when the user store cannot be read, which refuses nothing (the setting is
    the admin's, and a store that cannot be read is not a reason to lose it)."""
    try:
        from src.auth_manager_access import shared_auth_manager
        users = getattr(shared_auth_manager(), "users", None)
    except Exception as e:  # noqa: BLE001 — unreadable: checked by shape alone
        logger.warning("could not list the people for own images: %s", e)
        return None
    if not isinstance(users, dict) or not users:
        return None
    return {name.lower(): name for name, rec in users.items()
            if isinstance(name, str) and isinstance(rec, dict)}


def _own_image_people(value: Any) -> Dict[str, str]:
    """`{username: image id}`, or `ValueError` saying what is wrong. A person
    given null (or an empty word) is taken off the list: they run Pantheon's
    own desktop. Whether the VM host holds each image is the host's to say,
    when the map is pushed (`sync_config`): an image added or removed since
    this page was drawn is not a typing mistake."""
    from src.owner_identity import normalize_owner
    key = "workstation_own_image_people"
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{key} maps each username to an image id, such as img-0123456789ab.")
    known = _known_usernames()
    out: Dict[str, str] = {}
    for name, image in value.items():
        person = normalize_owner(name) if isinstance(name, str) else None
        if not person:
            raise ValueError(f"{key}: “{name}” is not a username.")
        if image is None or (isinstance(image, str) and not image.strip()):
            continue
        if known is not None:
            if person.lower() not in known:
                raise ValueError(f"{key}: there is no account called {person}.")
            person = known[person.lower()]
        image = image.strip().lower() if isinstance(image, str) else image
        if not isinstance(image, str) or not P.OWN_IMAGE_ID_RE.match(image):
            raise ValueError(f"{key}: {person}'s image is an id such as img-0123456789ab, "
                             "as the list of images shows it.")
        out[person] = image
    if len(out) > P.MAX_PLACEMENT_PEOPLE:
        raise ValueError(f"{key} names at most {P.MAX_PLACEMENT_PEOPLE} people.")
    return dict(sorted(out.items()))


# ── the daemon, made ready ────────────────────────────────────────────────────

#: The addresses whose workstation was last told of no shared project.
_NOTHING_SHARED_AT: Set[str] = set()


async def _push_shares(client: WorkstationClient, daemon: Dict[str, Any]) -> Dict[str, Any]:
    """What the daemon answered when it was told who edits which shared Code
    project; {} when it knew. It ends the terminals of whoever lost one."""
    from src.code_projects import wanted as shared_wanted
    shared = await asyncio.to_thread(shared_wanted)   # `B1223`: off the loop
    if shared is None:
        return {}    # the database can't say, so the workstation keeps what it has
    held = daemon.get("shared_projects")
    if (held is None and not shared) or {s: sorted(a) for s, a in (held or {}).items()} \
            == {s: sorted(a) for s, a in shared.items()}:
        return {}
    return await client.config(shared_projects=shared)


async def sync_shares(client: WorkstationClient) -> Dict[str, Any]:
    """`health`, with who edits which shared project as it is now: for a caller
    that judges a folder by it."""
    daemon = await client.health()
    daemon.update(await _push_shares(client, daemon))
    return daemon


async def keep_shares() -> None:
    """Every workstation the stack runs, told of a project that stopped being
    shared though nobody works there now: a share taken back or run out, a
    person who left a group, a group archived. Asks nothing of one that was
    last told of none, while there is none."""
    if not wc.enabled():
        return
    from src.code_projects import wanted as shared_wanted
    shared = await asyncio.to_thread(shared_wanted)
    for system in dict.fromkeys([P.DEFAULT_SYSTEM, *wc.systems_offered()]):
        client = wc.from_settings(system) if system != P.DEFAULT_SYSTEM else wc.from_settings()
        if client is None or (not shared and client.base in _NOTHING_SHARED_AT):
            continue
        try:
            told = await sync_shares(client)
            (_NOTHING_SHARED_AT.discard if told.get("shared_projects") else _NOTHING_SHARED_AT.add)(client.base)
        except WorkstationError as e:
            logger.debug("%s was not told who edits the shared projects: %s", client.base, e.message)


async def sync_config(client: WorkstationClient) -> Dict[str, Any]:
    """The daemon's health, with its effective settings, after the admin's
    `sudo` has been pushed if it differed.

    This is also the token check, without a call of its own. `health` answers
    anyone and tells only a caller with the token what `sudo` is, so with the
    token missing or refused `sudo` is absent, "absent" differs from the
    admin's `True` or `False`, and the push goes out — to `config`, which needs
    the token and refuses in the client's own sentence saying which of the two
    it was. (The first version asked `config` first as a separate step; the
    mutation run showed the two paths were the same path.)

    `P20-06`: the admin's network mode goes the same way — to the daemon, which
    holds it for accounts where its machine lets it, and to the network gate
    in front of it when the overlay put one there (`wc.gate_for`), whose answer
    rides back as `network_gate`. A gate that is there and does not take the
    mode is an error, like a refused `sudo`: every tool call comes through
    here, and a command must not run under a wider network than the admin set
    because the gate was not listening.

    `B978`: when nothing answers at the workstation's address and the gate in
    front of it does, the sentence says the one thing that brings it back
    (`GATE_UP_SENTENCE`) instead of asking whether it is running."""
    try:
        daemon = await client.health()
    except wc.WorkstationUnreachable as e:
        if not await _gate_answers(client):
            raise
        raise WorkstationError("unavailable", GATE_UP_SENTENCE) from e
    want = sudo_wanted(daemon.get("backend"))
    if daemon.get("sudo") is not want:
        daemon.update(await client.config(sudo=want))
    mode = network_setting()
    if daemon.get("network") != mode:
        daemon.update(await client.config(network=mode))
    # `B1424`. Who may reach every person's projects folder. Compared like the
    # two above, so it is pushed only when it changed or the daemon forgot it.
    admins = admin_accounts()
    if daemon.get("admins") != admins:
        daemon.update(await client.config(admins=admins))
    # `B2564`. Every shared Code project and who edits it (`src.code_projects`),
    # the same way. A daemon older than the field reports none and is told
    # only once there is a shared project to tell it.
    daemon.update(await _push_shares(client, daemon))
    # The VM host's memory for each machine. Only a host that reports one has
    # it (`memory_choice` in its answer); any other would refuse the size.
    if "memory_choice" in daemon:
        size = vm_memory_choice()
        if daemon.get("memory_choice") != size:
            daemon.update(await client.config(memory_mib=size))
    # …and its pool of processors, the same way (`cpus_max_choice`).
    if "cpus_max_choice" in daemon:
        pool = vm_cpus_max_choice()
        if daemon.get("cpus_max_choice") != pool:
            daemon.update(await client.config(cpus_max=pool))
    # …and where each person's machine is: their own, or the shared one
    # (the owner, 2026-11-17). Only the VM host reports `placement`.
    held = daemon.get("placement")
    if isinstance(held, dict):
        placement = vm_placement_wanted()
        if held.get("default") != placement["default"] \
                or (held.get("people") or {}) != placement["people"]:
            daemon.update(await client.config(placement=placement))
    # …and who runs an image of their own (the owner, 2026-12-10). Only the
    # VM host reports `own_images`; any other would refuse the key.
    if isinstance(daemon.get("own_images"), dict):
        await _sync_own_images(client, daemon)
    # A VM host that makes its machine image on first use (the default stack,
    # `PANTHEON_WORKSTATION_VM_IMAGE=on_first_use`) starts on `config`: being
    # here means the switch is on (or an admin pressed *Check now*), so it is
    # sent even when nothing above differed.
    machine = daemon.get("machine") if isinstance(daemon.get("machine"), dict) else None
    if machine is not None and machine.get("image") == "waiting":
        daemon.update(await client.config(sudo=want))
        daemon["machine"] = {**machine, "image": "preparing"}
    gate = wc.gate_for(client)
    if gate is not None:
        held = await gate.health()
        if held.get("mode") != mode:
            held = await gate.set_mode(mode)
        daemon["network_gate"] = held
    await _sync_closed(client, gate, daemon)
    return daemon


# `B2791`. What a workstation that can't close the out-of-band network says.
# Every command waits on it: a shell is the one door nothing else watches.
CLOSED_NOT_HELD = ("This workstation can't keep the out-of-band network closed to the commands run in it, so nothing "
                   "runs there. Rebuild it (docker compose up -d --build), turn sudo off if it is a machine of its own, "
                   "or take the out-of-band mark off that network in Settings → Networks.")


async def _sync_closed(client: WorkstationClient, gate, daemon: Dict[str, Any]) -> None:
    """`B2791`. The out-of-band ranges, held in the kernel by whoever stands in
    front of the workstation, before anything runs in it. The gate and the VM
    host hold them against root; a container without its gate only against its
    accounts, which counts only while `sudo` is off."""
    from src.networks import closed_ranges, oob_networks
    want = closed_ranges()
    if gate is not None:
        held = daemon["network_gate"]
        if "closed" in held and held["closed"] != want:
            held = daemon["network_gate"] = await gate.set_closed(want)
        by = "host" if held.get("closed") == want else "none"
    else:
        if "closed" in daemon and (daemon["closed"] or []) != want:
            daemon.update(await client.config(closed=want))
        by = daemon.get("closed_by") if daemon.get("closed") == want else "none"
        if by == "accounts" and daemon.get("sudo") is not False:
            by = "none"
    daemon["closed_held_by"] = by if want else None
    # A zone kept apart (`B2797`) is refused by name all the same; only the
    # out-of-band network stops everything until the kernel holds it.
    if want and by == "none" and oob_networks():
        raise WorkstationError("unavailable", CLOSED_NOT_HELD)


# Images of your own: the last map the VM host refused, with its sentence and
# when. `sync_config` runs before every tool call, and a map naming an image the
# host does not hold (removed on the host, or a stale page) is refused every
# time it is sent; so the same map is not sent again for `OWN_IMAGES_RETRY_S`,
# and the refusal is reported (`daemon["own_images_error"]`, the log) instead
# of failing the call — placement, sudo and the network mode are pushed above
# it and do not wait on it. A different map is sent at once, and adding or
# removing an image clears this (`forget_own_images_refusal`).
OWN_IMAGES_RETRY_S = 300.0
_own_images_refused: Dict[str, Any] = {}


def forget_own_images_refusal() -> None:
    """The library changed: the next sync sends the map again."""
    _own_images_refused.clear()


def own_images_refusal() -> Optional[str]:
    """The sentence for the map the VM host last refused, while it stands."""
    return _own_images_refused.get("sentence") or None


async def _sync_own_images(client: WorkstationClient, daemon: Dict[str, Any]) -> None:
    wanted = own_image_wanted()
    held = daemon["own_images"]
    if (held.get("people") or {}) == wanted["people"]:
        _own_images_refused.clear()
        return
    refused = _own_images_refused
    if refused.get("people") == wanted["people"] \
            and time.monotonic() - refused.get("at", 0.0) < OWN_IMAGES_RETRY_S:
        daemon["own_images_error"] = refused.get("sentence")
        return
    try:
        daemon.update(await client.config(own_images=wanted))
    except WorkstationError as e:
        if e.code != "bad_request":
            raise
        sentence = (f"The workstation did not take who runs which image: {e.message} "
                    "Choose again under Images of your own.")
        logger.warning("workstation refused the own-image assignments: %s", e.message)
        _own_images_refused.clear()
        _own_images_refused.update(people=dict(wanted["people"]), sentence=sentence,
                                   at=time.monotonic())
        daemon["own_images_error"] = sentence
        return
    _own_images_refused.clear()


# `B978`. The workstation runs in its network gate's namespace (`P20-06`), and
# a gate that is *recreated* takes that namespace with it: the workstation exits
# (its namespace watch) and cannot restart into a container that no longer
# exists, so it stays down until compose recreates it — measured 2026-10-01,
# `docker compose up -d --force-recreate workstation-net`, and `docker compose up
# -d` brought it back. Fail-closed, as it should be. The gate still answers at
# the same address (it owns the name), which is how this case is told apart
# from a workstation that is simply not there. A plain gate *restart* heals
# itself within its restart policy and may show this for those seconds; the
# command is harmless then. Pantheon holds no Docker socket, so it is said, not done.
GATE_UP_SENTENCE = ("The workstation's network gate is running and the workstation is not. "
                    "Run docker compose up -d where you start Pantheon to bring it back.")


async def _gate_answers(client: WorkstationClient) -> bool:
    """Whether the network gate in front of `client`'s workstation answers its
    open `health` — asked only once the workstation itself did not answer."""
    gate = wc.gate_for(client)
    if gate is None:
        return False
    try:
        await gate.health()
    except WorkstationError:
        return False
    return True


# ── the network mode, as it is (`P20-06`) ─────────────────────────────────────
#
# One word for the panel (`Law 10`), worked out here so the browser only says
# it. The admin's choice, what is in force, who holds it and whether root in the
# workstation can lift it — and the remedy is part of the word, because "not
# enforced" on a container that only needs recreating and on a machine that can
# never enforce one are different things to do.
NETWORK_UNRESTRICTED = "unrestricted"      # full chosen; nothing narrower in force
NETWORK_ENFORCED = "enforced"              # held by the gate: root included
NETWORK_ENFORCED_SUDO_OFF = "enforced_sudo_off"  # held for accounts; sudo is off
NETWORK_LIFTABLE = "liftable"              # held for accounts; sudo is on
NETWORK_NEEDS_RECREATE = "needs_recreate"  # a container started without its gate
NETWORK_NOT_ENFORCED = "not_enforced"      # a machine that holds no mode
NETWORK_PENDING = "pending"                # a mode is held, and it is not the chosen one
NETWORK_UNKNOWN = "unknown"                # not asked, or it did not answer
NETWORK_STATES = (NETWORK_UNRESTRICTED, NETWORK_ENFORCED, NETWORK_ENFORCED_SUDO_OFF,
                  NETWORK_LIFTABLE, NETWORK_NEEDS_RECREATE, NETWORK_NOT_ENFORCED,
                  NETWORK_PENDING, NETWORK_UNKNOWN)


def network_view(chosen: str, daemon: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`{"chosen", "in_force", "enforcement", "state"}` from one synced daemon
    answer (`sync_config`'s), or `unknown` without one."""
    out: Dict[str, Any] = {"chosen": chosen, "in_force": None, "enforcement": None,
                           "state": NETWORK_UNKNOWN}
    if not daemon:
        return out
    gate = daemon.get("network_gate")
    root_can = daemon.get("root_can_change_network") is True
    if isinstance(gate, dict):
        # The gate's rules sit in a namespace the workstation shares: they hold
        # against its root only while that root cannot rewrite them.
        in_force, by, holds_against_root = gate.get("mode"), "gate", not root_can
    elif daemon.get("network_enforcement") == "accounts":
        in_force, by, holds_against_root = daemon.get("network_in_force"), "accounts", False
    elif daemon.get("network_enforcement") == "hypervisor":
        # `B992`: the VM backend's host, outside every machine (`restrict=on`).
        in_force, by, holds_against_root = daemon.get("network_in_force"), "hypervisor", True
    else:
        in_force, by, holds_against_root = None, "none", False
    out.update(in_force=in_force if in_force in P.NETWORK_MODES else None, enforcement=by)
    if chosen == "full" and out["in_force"] in (None, "full"):
        state = NETWORK_UNRESTRICTED
    elif by == "none":
        state = (NETWORK_NEEDS_RECREATE if daemon.get("backend") == "container"
                 else NETWORK_NOT_ENFORCED)
    elif out["in_force"] != chosen:
        state = NETWORK_PENDING
    elif holds_against_root:
        state = NETWORK_ENFORCED
    else:
        sudo = daemon.get("sudo")
        state = NETWORK_ENFORCED_SUDO_OFF if sudo is False else NETWORK_LIFTABLE
    out["state"] = state
    return out


def network_held(daemon: Optional[Dict[str, Any]]) -> Optional[str]:
    """`B977`: the mode actually holding this workstation's commands, from one
    synced answer — the gate's rules or the daemon's own — or None when
    nothing holds one (no gate on a container, a machine that cannot, nobody
    asked). What a refused connection is explained by, so never the setting
    alone: a mode that is chosen and not held refuses nothing."""
    view = network_view(network_setting(), daemon)
    return view["in_force"] if view["enforcement"] in ("gate", "accounts") else None


class Ready(NamedTuple):
    client: WorkstationClient
    account: str
    daemon: Dict[str, Any]
    home: Dict[str, Any]


async def ensure_ready(owner: Optional[str], *, auth_manager: Any = None) -> Ready:
    """The workstation, ready for this person: the three conditions, the
    admin's `sudo` in force on the daemon, and the person's account made.
    Raises `WorkstationError` — a sentence — for anything that stops that."""
    client, account = workstation_for(owner, auth_manager=auth_manager)
    daemon = await sync_config(client)
    home = await client.ensure(account)
    return Ready(client, account, daemon, home)


# ── every account's own workspace, made with the account ──────────────────────
#
# The owner (2026-11-25): Apollo "should be able to link into users workspaces
# which should be predefined and assigned on account creation." A person's
# workspace is their workstation home (`B968`: with no folder picked, the shell
# and file tools start there, and `get_workspace` answers it). It used to be
# made the first time a tool ran there. Now it is made when the account is
# made, and every existing account gets its own at startup, so Apollo's leads
# and Agent mode find it waiting and nobody picks a folder to have one.


async def provision_home(owner: Optional[str], *, auth_manager: Any = None) -> Optional[str]:
    """Make this person's workstation home now. Its account name, or `None`
    when their work doesn't run in the workstation (it is off, routing is off,
    or an admin hasn't let them use it) or the workstation didn't answer. It
    never raises: an account is made whether or not its home could be."""
    try:
        if not workstation_owner(owner) or not routes_tools(owner, auth_manager=auth_manager):
            return None
        ready = await ensure_ready(owner, auth_manager=auth_manager)
        return ready.account
    except WorkstationError as e:
        logger.info("could not make %r's workstation home yet: %s", owner, e)
        return None
    except Exception as e:  # noqa: BLE001 — the next tool call makes it instead
        logger.warning("could not make %r's workstation home: %s", owner, e)
        return None


async def provision_all(auth_manager: Any = None) -> Dict[str, Optional[str]]:
    """Every account's home, made for those that don't have one yet (the
    daemon's `ensure` leaves one that exists as it is). `{name: account|None}`."""
    if auth_manager is None:
        from src.auth_manager_access import shared_auth_manager
        auth_manager = shared_auth_manager()
    users = getattr(auth_manager, "users", {}) or {}
    out: Dict[str, Optional[str]] = {}
    for name in sorted(users):
        out[name] = await provision_home(name, auth_manager=auth_manager)
    return out


async def reset_home(owner: Optional[str], *, auth_manager: Any = None) -> Dict[str, Any]:
    """This person's home back to the image's, and nobody else's. There is no
    parameter naming whose: the account is derived from the caller."""
    client, account = workstation_for(owner, auth_manager=auth_manager)
    # Asked first, so a reset aimed at something that is not a workstation — a
    # router's admin page on the configured port — is refused in a sentence
    # that says so, rather than "the workstation answered 501".
    await client.health()
    return await client.reset(account)


#: What the person reads once their workstation started again, by what did.
RESTART_WORDS = {
    "machine": ("Your workstation machine powered off cleanly and started again. Your files and "
                "everything installed are as they were."),
    "desktop": "Your workstation desktop started again. Your files are as they were.",
}
RESTART_OLD_DAEMON = ("This workstation is older than Restart. Update it, or ask whoever runs "
                      "Pantheon to restart the workstation.")


async def restart_mine(owner: Optional[str], *, auth_manager: Any = None) -> Dict[str, Any]:
    """This person's own workstation started again, nothing erased
    (`protocol.ROUTES["restart"]`), and nobody else's. There is no parameter
    naming whose: the account is derived from the caller."""
    client, account = workstation_for(owner, auth_manager=auth_manager)
    await client.health()
    try:
        answer = await client.restart(account)
    except WorkstationError as e:
        if e.status == 404 and e.code == "not_found":
            raise WorkstationError("unavailable", RESTART_OLD_DAEMON, status=503) from e
        raise
    kind = answer.get("restarted")
    return {"account": answer.get("account"), "restarted": kind,
            "sentence": RESTART_WORDS.get(kind, RESTART_WORDS["desktop"])}


#: `B1733`. What the person reads about their starting point, by its scope.
STARTING_POINT_WORDS = {
    "home": ("Reset puts back your workstation home as you saved it. Software installed "
             "system-wide stays until the workstation container is made again."),
    "machine": "Reset puts back your whole workstation machine as you saved it.",
}
STARTING_POINT_NONE_WORDS = ("No starting point saved: Reset gives you the workstation's own "
                             "clean start.")
STARTING_POINT_OLD_DAEMON = ("This workstation is older than starting points. Update it to "
                             "save one.")


def starting_point_view(answer: Dict[str, Any]) -> Dict[str, Any]:
    """`B1733`. The daemon's answer, with the sentence the window shows."""
    saved = bool(answer.get("saved"))
    scope = answer.get("scope") if answer.get("scope") in P.STARTING_POINT_SCOPES else "home"
    at = answer.get("at")
    return {"saved": saved, "at": at if isinstance(at, (int, float)) else None, "scope": scope,
            "sentence": STARTING_POINT_WORDS[scope] if saved else STARTING_POINT_NONE_WORDS}


async def starting_point(owner: Optional[str], action: str = "status", *,
                         auth_manager: Any = None) -> Dict[str, Any]:
    """`B1733`. This person's starting point — asked, saved or forgotten —
    and nobody else's: the account is derived from the caller, as for
    `reset_home`."""
    client, account = workstation_for(owner, auth_manager=auth_manager)
    if action != "status":
        await client.health()
    try:
        answer = await client.starting_point(account, action)
    except WorkstationError as e:
        if e.status == 404 and e.code == "not_found" and "route" in (e.message or "").lower():
            raise WorkstationError("unavailable", STARTING_POINT_OLD_DAEMON)
        raise
    return starting_point_view(answer)


CPUS_OLD_DAEMON = ("This workstation is older than the processors setting: start it again "
                   "from the current Pantheon to choose your machine's processors.")


SHARED_CPUS_SENTENCE = ("Your workstation is an account on the machine several people share, "
                        "which has every processor this workstation makes available to a "
                        "machine. Ask an admin for a machine of your own to choose its "
                        "processors.")


def cpus_view(answer: Dict[str, Any]) -> Dict[str, Any]:
    """The VM host's answer about one person's processors, with the sentence
    Settings shows beside the choice."""
    keys = ("cpus", "cpus_choice", "cpus_default", "cpus_max", "running_cpus")
    out = {k: answer.get(k) for k in keys}
    if answer.get("placement") == "shared":
        # Not theirs to choose: the machine is several people's.
        out["placement"] = "shared"
        out["sentence"] = SHARED_CPUS_SENTENCE
        return out
    words = (f"Your machine starts with {out['cpus']} of the {out['cpus_max']} processors this "
             "workstation makes available to each machine.")
    running = out.get("running_cpus")
    if isinstance(running, int) and running != out["cpus"]:
        words += (f" It is running with {running} now: it powers off cleanly and starts with "
                  f"{out['cpus']} on its next use, its files kept.")
    out["sentence"] = words
    return out


async def machine_cpus(owner: Optional[str], *count: Optional[int],
                       auth_manager: Any = None) -> Dict[str, Any]:
    """This person's own VM machine's processors — asked, or chosen inside
    the admin's pool — and nobody else's: the account is derived from the
    caller, as for `reset_home`."""
    client, account = workstation_for(owner, auth_manager=auth_manager)
    if count:
        await sync_config(client)   # the admin's pool, there before the choice is checked
    try:
        answer = await client.cpus(account, *count)
    except WorkstationError as e:
        if e.status == 404 and e.code == "not_found" and "route" in (e.message or "").lower():
            raise WorkstationError("unavailable", CPUS_OLD_DAEMON)
        raise
    return cpus_view(answer)


def vm_people_view(daemon: Dict[str, Any], auth_manager: Any = None) -> List[Dict[str, Any]]:
    """Each person, for the admin's *Each person's machine* list: their
    username, the admin's word for them (`choice`, None for none) and where
    the VM host says their workstation is now (`where`, None while they have
    none). Empty when the workstation reports no placement."""
    held = daemon.get("placement") if isinstance(daemon, dict) else None
    if not isinstance(held, dict):
        return []
    where = held.get("where") if isinstance(held.get("where"), dict) else {}
    chosen = vm_placement_people()
    try:
        if auth_manager is None:
            from src.auth_manager_access import shared_auth_manager
            auth_manager = shared_auth_manager()
        names = sorted(n for n, rec in (getattr(auth_manager, "users", {}) or {}).items()
                       if isinstance(rec, dict))
    except Exception as e:  # noqa: BLE001 — the list is a convenience, never a gate
        logger.warning("could not list people for the workstation: %s", e)
        names = sorted(chosen)
    out = []
    for name in sorted(set(names) | set(chosen)):
        account = account_of(name)
        out.append({"name": name, "account": account, "choice": chosen.get(name),
                    "where": where.get(account) if where.get(account) in P.PLACEMENTS
                    else None})
    return out


def _daemon_view(daemon: Dict[str, Any]) -> Dict[str, Any]:
    """The daemon's own answer, in the fields the panel shows."""
    keep = ("agent", "protocol", "backend", "version", "sudo", "network", "screen", "accounts",
            "machine",   # `P20-07`: what it runs on, and for a VM whether it is emulated
            "machines",  # `B979`: on the VM backend, how many run and when one stops
            "system",    # `B1747`: which system answered (its /etc/os-release)
            # The VM host's memory and processors for each machine — what
            # Settings shows beside the admin's choices.
            "memory_mib", "memory_choice", "memory_default_mib", "memory_default_source",
            "host_memory_mib", "memory_returns_to_host", "phone_room_mib",
            "cpus_max", "cpus_max_choice", "cpus_default", "host_cpus",
            # Own VM or the shared one, and who is where.
            "placement",
            # Images of your own: who runs which (VM host only), and the
            # sentence when the host refused the admin's map.
            "own_images", "own_images_error")
    return {k: daemon.get(k) for k in keep if k in daemon}


async def status_for(owner: Optional[str], *, is_admin: bool, auth_manager: Any = None,
                     probe_when_off: bool = False) -> Dict[str, Any]:
    """Everything the Settings panel says, for the person asking.

    A person without the privilege learns whether it is on and that they may
    not use it, and nothing is probed on their behalf. An admin also gets
    `settings` (`settings_view`, no token). `probe_when_off` is the admin's
    *Check now*: it asks a workstation that is switched off whether it would
    answer, so an admin can start the overlay, check, and then turn it on."""
    enabled = wc.enabled()
    # `B1747`: the person's system; Ubuntu's is asked for the way it always was.
    system = system_for(owner)
    other = system != P.DEFAULT_SYSTEM
    base, _source = wc.resolve_base(system) if other else wc.resolve_base()
    permitted = may_use(owner, auth_manager=auth_manager)
    out: Dict[str, Any] = {
        "enabled": enabled,
        "is_admin": bool(is_admin),
        "may_use": permitted,
        "state": STATE_OFF,
        "sentence": OFF_SENTENCE,
        "probe": PROBE_NOT_CHECKED,
        "daemon": None,
        "error": None,
        "you": None,
        "checked_at": time.time(),
        # `P20-06`: replaced by what the daemon said once it answers. Nothing
        # for a person who may not use it — the admin's choice is not theirs.
        "network": network_view(network_setting(), None) if (permitted or is_admin) else None,
        # `B1747`: which system this person's workstation is, and the others.
        "system": systems_view(owner) if (permitted or is_admin) else None,
    }
    if is_admin:
        out["settings"] = settings_view()
    if permitted:
        out["you"] = {"account": account_of(owner), "home": None, "home_state": HOME_UNKNOWN}

    if not enabled and is_admin:
        out["sentence"] = ADMIN_OFF_SENTENCE
    if not enabled and not (probe_when_off and is_admin and base):
        return out
    if not permitted and not is_admin:
        out.update(state=STATE_NOT_PERMITTED, sentence=NOT_PERMITTED_SENTENCE)
        return out
    if not base:
        out.update(state=STATE_UNCONFIGURED, sentence=UNCONFIGURED_SENTENCE)
        return out

    token = wc.configured_token(system) if other else wc.configured_token()
    client = WorkstationClient(base, token, timeout=_STATUS_TIMEOUT_S)
    try:
        daemon = await sync_config(client)
        out["daemon"] = _daemon_view(daemon)
        if is_admin and isinstance(daemon.get("placement"), dict):
            out["settings"]["vm_people"] = vm_people_view(daemon, auth_manager)
        out["network"] = network_view(network_setting(), daemon)
        if enabled and permitted:
            # `B959`: looked at, not made — opening the panel makes no account.
            seen = await client.account(out["you"]["account"])
            exists = seen.get("exists")
            out["you"].update(home=seen.get("home") if exists else None,
                              home_state=(HOME_KEPT if exists is True else HOME_NONE
                                          if exists is False else HOME_UNKNOWN))
            if seen.get("machine") in P.MACHINE_STATES:
                # `B979`: on the VM backend, whether the person's machine is up
                # or powered off until their next call — looked at, not booted.
                out["you"]["machine"] = seen["machine"]
            if seen.get("placement") in P.PLACEMENTS:
                # Their own machine, or an account on the shared one.
                out["you"]["placement"] = seen["placement"]
    except WorkstationError as e:
        out.update(probe=PROBE_FAILED, error={"code": e.code, "message": e.message})
        if enabled:
            out.update(state=STATE_DOWN, sentence=e.message)
        return out
    out["probe"] = PROBE_OK
    if enabled:
        image = ((daemon.get("machine") or {}) if isinstance(daemon.get("machine"), dict) else {}).get("image")
        sentence = (PREPARING_SENTENCE if image in ("preparing", "waiting")
                    else IMAGE_FAILED_SENTENCE if image == "failed" else UP_SENTENCE)
        out.update(state=STATE_UP, sentence=sentence)
    return out


__all__ = [
    "ADMIN_OFF_SENTENCE", "HOME_KEPT", "HOME_MADE_NOW", "HOME_NONE", "HOME_UNKNOWN",
    "NOT_PERMITTED_SENTENCE", "OFF_SENTENCE",
    "PRIVILEGE", "PROBE_FAILED", "PROBE_NOT_CHECKED", "PROBE_OK", "RECREATE_COMMAND", "Ready",
    "SETTING_KEYS",
    "STATES", "STATE_DOWN", "STATE_NOT_PERMITTED", "STATE_OFF", "STATE_UNCONFIGURED",
    "STATE_UP", "UNCONFIGURED_SENTENCE", "UP_SENTENCE", "PREPARING_SENTENCE",
    "IMAGE_FAILED_SENTENCE", "account_of", "backend_setting",
    "ensure_ready", "may_use", "network_setting", "reset_home", "route_tools_wanted",
    "routes_tools", "settings_view", "status_for", "sudo_wanted", "sync_config",
    "validate_setting", "workstation_for", "workstation_owner",
    "vm_placement_default", "vm_placement_people", "vm_placement_wanted",
    "own_image_people", "own_image_wanted", "own_image_max_bytes", "forget_own_images_refusal", "own_images_refusal",
    # `P20-06`
    "NETWORK_ENFORCED", "NETWORK_ENFORCED_SUDO_OFF", "NETWORK_LIFTABLE", "NETWORK_NEEDS_RECREATE",
    "NETWORK_NOT_ENFORCED", "NETWORK_PENDING", "NETWORK_STATES", "NETWORK_UNKNOWN",
    "NETWORK_UNRESTRICTED", "network_view",
    # `B977`, `B978`
    "GATE_UP_SENTENCE", "network_held",
    # `B1747`
    "SYSTEM_PREF", "checked_system", "system_choice", "system_for", "systems_view",
]
