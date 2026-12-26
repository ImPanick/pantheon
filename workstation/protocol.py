# SPDX-License-Identifier: AGPL-3.0-or-later
"""The workstation protocol, version 1 — `P20`, `D-2026-09-30-03`.

One small HTTP contract between Pantheon and the daemon inside a workstation
(`workstation/agentd.py`). It is the only thing either side knows about the
other, which is what lets the same daemon run in the container image, in a VM,
or on any machine an admin points Pantheon at (`P20-07`) without anything above
`src/workstation_client.py` noticing which.

**This file is the single statement of the contract (`Law 7`).** The daemon
imports it; Pantheon's client imports it; the tests import it. It is standard
library only and imports nothing from Pantheon, because the daemon may not
(`netagent`'s rule, enforced by a test for both packages), and a contract the
daemon had to restate would be two contracts.

WIRE RULES
==========

* JSON in, JSON out, UTF-8. Bytes (file content, screenshots) travel as
  base64 in `*_b64` fields.
* Every route except `health` needs ``Authorization: Bearer <token>``. A
  missing or wrong token is `401` with error `unauthorized`, and the answer is
  the same for both so a caller cannot tell which it got wrong.
* An error is a non-2xx status with ``{"error": <code>, "message": <sentence>}``
  where `code` is one of `ERRORS` and `message` is written for a person (it is
  shown in the tool card as it stands, so it names what to do).
* `{account}` in a path is `account_name(owner)` — never a raw Pantheon
  username. The daemon refuses any account that does not match `ACCOUNT_RE`,
  so a path segment cannot name `root`, `../`, or another system user.
* Paths inside requests are relative to the account's home, or absolute. The
  daemon resolves them and refuses one outside the home with
  `outside_home` — unless `sudo` is on for that workstation, when the agent is
  root-equivalent anyway and the jail would be a fiction (the Settings panel
  says so beside the switch).

THE ADVERSARY (`Law 17`)
========================

Content the agent reads tells it to run something. The daemon is the thing it
runs *inside*, so the daemon's job is not to judge commands — it runs what it
is given, as the account it is given — but to make sure the only things a
caller can reach are: that account's home, that account's display, and the
settings Pantheon holds a token for. It holds no Pantheon secret. The token it
checks lets a caller drive the workstation and nothing else.
"""
from __future__ import annotations

import hashlib
import re
import ssl
from typing import Dict, Optional, Tuple

PROTOCOL_VERSION = 1
AGENT_NAME = "pantheon-workstation"

# ── where it listens, and how the two sides pair ──────────────────────────────
DEFAULT_PORT = 7040
# The compose service name. The overlay that starts the workstation also sets
# `URL_ENV` on Pantheon to `http://workstation:7040`, so an admin who switched
# it on has nothing to type — and nothing ships pointing anywhere, because the
# address lives in the overlay they chose to run (`D-2026-08-31-01`).
DEFAULT_HOST = "workstation"
URL_ENV = "PANTHEON_WORKSTATION_URL"
# Zero-config pairing: the daemon writes a token into a volume that only the
# two services mount, and Pantheon reads it from there. The environment
# variable overrides the file on both sides (a remote daemon has no shared
# volume, so its operator sets it).
TOKEN_ENV = "PANTHEON_WORKSTATION_TOKEN"
PAIRING_DIR_ENV = "PANTHEON_WORKSTATION_PAIRING"
DEFAULT_PAIRING_DIR = "/workstation-pairing"
# `B1478`, `D-2026-10-25-04` §3. Both local backends side by side
# (`docker/workstation-both.yml`): the VM backend's address and pairing folder,
# set on Pantheon by that overlay. Which of the two Pantheon talks to is
# Settings → Workstation → Backend.
VM_URL_ENV = "PANTHEON_WORKSTATION_VM_URL"
VM_PAIRING_DIR_ENV = "PANTHEON_WORKSTATION_VM_PAIRING"
# `B1747`. The systems a workstation can be: Ubuntu, Debian, Fedora and Rocky
# Linux (the RHEL 9 family) — the owner's ask for a choice of golden images,
# 2026-11-02, general-purpose systems only (`D-2026-11-02-01`). Ubuntu is the workstation above, the
# container or the VM, at `URL_ENV`. Each of the others is a container of its
# own behind the same network gate, built from the same `Dockerfile` and
# `provision.sh` (`WORKSTATION_OS`), started only when its compose profile is
# (`COMPOSE_PROFILES=fedora`, …), listening on its own port in the gate's
# namespace, with its own homes and its own pairing volume. Each person picks
# theirs (their preference `workstation_system`); a system the stack does not
# run is shown, and says how to add it, but is never routed to.
SYSTEMS = ("ubuntu", "debian", "fedora", "rocky")
DEFAULT_SYSTEM = "ubuntu"
SYSTEM_NAMES = {"ubuntu": "Ubuntu 24.04", "debian": "Debian 13",
                "fedora": "Fedora 45", "rocky": "Rocky Linux 9"}
SYSTEM_PORTS = {"ubuntu": DEFAULT_PORT, "debian": 7042, "fedora": 7043, "rocky": 7044}


def system_url_env(system: str) -> str:
    """Where Pantheon reads the address of `system`'s workstation."""
    return URL_ENV if system == DEFAULT_SYSTEM else f"PANTHEON_WORKSTATION_{system.upper()}_URL"


def system_pairing_dir_env(system: str) -> str:
    return PAIRING_DIR_ENV if system == DEFAULT_SYSTEM else f"PANTHEON_WORKSTATION_{system.upper()}_PAIRING"


def system_pairing_dir(system: str) -> str:
    """The folder Pantheon mounts `system`'s pairing volume at by default."""
    return DEFAULT_PAIRING_DIR if system == DEFAULT_SYSTEM else f"/workstation-{system}-pairing"


TOKEN_FILENAME = "token"
TOKEN_PREFIX = "pws_"
TOKEN_ENTROPY_BYTES = 32

# ── the shared projects folder, `B1417` ───────────────────────────────────────
# Where the folder Pantheon makes projects in is mounted inside the workstation
# (`docker/workstation.yml`: `./data/projects:/projects`), so the agent can run
# and test what it builds in the one place that is safe to run it.
#
# The daemon's jail admits it beside each account's home — and only when it is
# a real directory, so a workstation started without the mount answers exactly
# as it did before. It is one more place an agent may work, never a door to
# anything Pantheon holds: the mount is a subdirectory of Pantheon's data, and a
# subdirectory bind exposes nothing above it.
PROJECTS_DIR = "/projects"
PROJECTS_DIR_ENV = "PANTHEON_WORKSTATION_PROJECTS"
#
# `B1424`. **One folder per person under it, never one folder for everyone.**
# The owner, 2026-10-22: *"per-user scoped and instanced. No overlaps, no shared
# events. Admins should be able to see and access other users' projects."* A
# person's folder is `PROJECTS_DIR/<project_folder(owner)>` in the workstation
# and `<data>/projects/<project_folder(owner)>` on Pantheon — the same name on
# both sides because both read it from here. The jail admits a person's own
# folder; an account the admin list names (`config`'s `admins`) is admitted to
# the whole of `PROJECTS_DIR`. Every command a person runs sees its own folder
# as `$PROJECTS_ENV` — and, in a workstation with nothing mounted there, the
# folder it would be, which is not there (`B1643`: never unset, so a `cd
# "$PANTHEON_PROJECTS"/'<folder>'` fails instead of landing in `/<folder>`).
PROJECTS_ENV = "PANTHEON_PROJECTS"

# ── a workstation on another machine (`P20-07`, added) ────────────────────────
# The token is a bearer secret: whoever reads it off the wire drives every
# person's account, and with `sudo` on (the default) is root there. The
# adversary is anyone on the path between Pantheon and the daemon (`Law 17`).
# So the rule, enforced by the CLIENT — the side that holds the token and
# decides whether to send it:
#
#   * `http://` only to an address that is not globally routable — loopback,
#     the private ranges, link-local, a tailnet's 100.64.0.0/10, IPv6 ULA —
#     and for a name, only when every address it resolves to is one. That is
#     the compose network, a LAN and a VPN: the reach between the operator's
#     own boxes the owner ruled normal (`D-2026-09-01-03`), and the same
#     posture as the network agent (`P17-01`).
#   * Anything else is `https://` or nothing: the client refuses before a
#     byte is sent, with a sentence.
#   * `https://` is verified, never skipped. A certificate a system trust
#     store already accepts (a real one) needs nothing more. A self-signed
#     one — what `workstation/install.py` makes — is trusted by its SHA-256
#     fingerprint in `TLS_PIN_ENV`, compared on the handshake, before the
#     request (and so the token) is written.
TLS_PIN_ENV = "PANTHEON_WORKSTATION_CERT_SHA256"

#   * `B2628`. TLS 1.3 at both ends, the only version that carries the hybrid
#     post-quantum group X25519MLKEM768 (ML-KEM-768 with X25519). Every
#     OpenSSL from 3.5 offers it first by default, so the link's key exchange
#     is post-quantum whenever both machines' Pythons are built on one; the
#     installer and Admin > Keys say whether that is so here.
TLS_MINIMUM = ssl.TLSVersion.TLSv1_3
HYBRID_GROUP = "X25519MLKEM768"
_HYBRID_OPENSSL = (3, 5, 0)


def hybrid_key_exchange() -> bool:
    """Whether this process's TLS offers `HYBRID_GROUP`. Python 3.15 names the
    groups outright; before it, the OpenSSL release decides (LibreSSL and
    others are not claimed)."""
    ctx = ssl.create_default_context()
    groups = getattr(ctx, "get_groups", None)
    if groups is not None:
        try:
            return HYBRID_GROUP in groups()
        except (ssl.SSLError, ValueError):
            return False
    return (ssl.OPENSSL_VERSION.startswith("OpenSSL ")
            and tuple(ssl.OPENSSL_VERSION_INFO[:3]) >= _HYBRID_OPENSSL)

# ── the routes ────────────────────────────────────────────────────────────────
# name -> (method, path template). Declared, not derived: a client that
# forwards an arbitrary path is a proxy, and the client refuses a name that is
# not in this table.
ROUTES: Dict[str, Tuple[str, str]] = {
    # No token. {"ok", "agent", "protocol", "backend", "version", "sudo",
    #            "network", "screen": [w, h], "accounts": int}
    # `P20-06`, added: "network_in_force" (a mode, or null when nothing here
    # enforces one), "network_enforcement" (one of NETWORK_ENFORCEMENT, for what
    # THIS daemon holds — a gate answers for itself) and
    # "root_can_change_network" (CAP_NET_ADMIN is in this machine's bounding
    # set, so root here could rewrite any rule in its network namespace,
    # including a gate's that it shares).
    # `B1642`, added: "projects_root" — the folder each person's projects
    # folder is in here (`PROJECTS_DIR`, or where `PROJECTS_DIR_ENV` says) —
    # and "projects_mounted" (bool), whether anything is there. A person's
    # folder is "projects_root"/`project_folder(owner)`, mounted or not.
    "health": ("GET", "/v1/health"),
    # Admin settings the daemon enforces itself. Body: any of {"sudo": bool,
    # "network": one of NETWORK_MODES (`P20-06`, added),
    # "closed": [range, ...] refused in every mode (`B2791`, added); the answer
    # has "closed", the list held, or null, and "closed_by": "host" (outside
    # every machine), "accounts" (for its accounts) or "none",
    # "admins": [account, ...] — the accounts admitted to every person's
    # projects folder (`B1424`, added)}.
    # Answers the effective settings, the same shape `health` reports them in.
    # Placement (the owner, 2026-11-17), added — the VM backend's host only:
    #   "placement": {"default": one of PLACEMENTS,
    #                 "people": {account: one of PLACEMENTS}}
    # where each person's machine is: one of their own, or the one machine
    # several people share (`SHARED_MACHINE`), an account each in it. `default`
    # is for a person who has no machine yet; once a person's workstation is
    # made, it stays where it was made unless `people` names them. `people`
    # replaces the whole list. The host's `health` and `config` answer
    #   "placement": {"default", "people", "where": {account: one of
    #                 PLACEMENTS} for every person with a workstation,
    #                 "shared": {"running": bool,
    #                 "accounts": [account, ...]}, "shared_sudo": false}
    # and every other backend answers nothing and refuses the field (`400`).
    # `B2564`, added: "shared_projects": {slug: [account, ...]} — every shared
    # Code project (`SHARED_PROJECTS_DIR`) and the accounts of the people who
    # edit it, its owner first. Replaces the whole map. Each is a folder
    # "projects_root"/`SHARED_PROJECTS_DIR`/slug that only those accounts (and
    # the admins) are admitted to. `health` and `config` answer the map.
    "config": ("POST", "/v1/config"),
    # Makes the account, its home and its display on first use; a no-op after.
    # {} -> {"account", "home", "display", "created": bool, "sudo": bool,
    #        "screen": [w, h], "holder": "agent"|"person",
    #        "projects": the person's own projects folder or null (`B1424`, added)}
    "ensure": ("POST", "/v1/users/{account}/ensure"),
    # The home back to the image's skeleton, the display restarted.
    # {} -> {"account", "reset": true}
    "reset": ("POST", "/v1/users/{account}/reset"),
    # The account's own workstation started again, nothing erased (the owner,
    # 2026-11-16: logged out of the desktop, and nothing brought it back).
    # {} -> {"account", "restarted": one of RESTART_KINDS}: "machine" where
    # the person has a machine of their own (the VM backend: powered off
    # cleanly and started again, its disk as it was), "desktop" where accounts
    # share one system (their display and desktop session, started again).
    # Nobody else's is touched. A daemon older than the route answers 404.
    "restart": ("POST", "/v1/users/{account}/restart"),
    # The power switch of the account's own workstation (the owner,
    # 2026-12-25: Apollo "should be able to power on/off and reboot the VM as
    # it needs to"). {"action": one of POWER_ACTIONS, "by": one of HOLDERS}
    # -> {"account", "state": one of POWER_STATES, "scope": one of
    #     RESTART_KINDS, "held": bool, "acted": the action or null,
    #     "working": int, "windows": [str], "procs": int, "holder"}
    # `scope` is "machine" where the person has a machine of their own and
    # "desktop" where accounts share one system: there `off` is refused and
    # `restart` starts their desktop again, nobody else's. `status` looks and
    # never starts anything. A machine turned `off` stays off (`held`): every
    # other route answers `powered_off` until `on` or `restart`, so a screen
    # left open doesn't boot it again. For an "agent", `off` and `restart` are
    # `busy` while a person holds the screen, and wait up to `POWER_WAIT_S` for
    # a command in flight. A daemon older than the route answers 404.
    "power": ("POST", "/v1/users/{account}/power"),
    # {"command": str, "shell": "bash"|"python", "cwd": str|None,
    #  "timeout_s": float, "env": {str: str}, "stdin": str|None,
    #  "stream": bool}
    # -> {"stdout", "stderr", "exit_code", "timed_out", "truncated",
    #     "duration_ms", "cwd"}
    # With "stream": true the answer is `application/x-ndjson`: zero or more
    # {"type": "stdout"|"stderr", "data": str} lines, then exactly one
    # {"type": "exit", ...the fields above} line. The final line is the
    # result; the ones before it are progress.
    "exec": ("POST", "/v1/users/{account}/exec"),
    # {"path", "offset": int=0, "max_bytes": int=MAX_FILE_BYTES}
    # -> {"path", "size", "data_b64", "truncated"}
    "read": ("POST", "/v1/users/{account}/files/read"),
    # {"path", "data_b64", "append": bool=False, "make_dirs": bool=True}
    # -> {"path", "size"}
    "write": ("POST", "/v1/users/{account}/files/write"),
    # {"path", "recursive": bool=False, "max_entries": int=MAX_LIST_ENTRIES}
    # -> {"path", "entries": [{"path", "type", "size", "mtime"}], "truncated"}
    # `path` in an entry is relative to the listed directory; `type` is one
    # of ENTRY_TYPES.
    "list": ("POST", "/v1/users/{account}/files/list"),
    # Query: ?format=png|jpeg (default png)
    # -> {"mime", "data_b64", "width", "height", "digest"}
    # `digest` is a hash of the image bytes, so a viewer polling for frames
    # (`P20-05`) can skip one it already has. With ?if_none_match=<digest>
    # and an unchanged screen, the answer is `304` with no body.
    "screenshot": ("GET", "/v1/users/{account}/screenshot"),
    # {"action": one of INPUT_ACTIONS, "x", "y", "to_x", "to_y", "text",
    #  "keys", "dx", "dy", "ms", "holder": "agent"|"person"="agent",
    #  "screenshot_after": bool=False}
    # -> {"ok": true, "action"} (+ "screenshot": {...screenshot answer...}
    #     when asked for, taken after the screen settles)
    # While a person holds the display (`control`), input from the agent is
    # `409 busy`; the person's own input carries "holder": "person".
    "input": ("POST", "/v1/users/{account}/input"),
    # {"holder": "agent"|"person"} -> {"holder", "since"}. GET-less on
    # purpose: the current holder is also in `ensure`'s answer.
    "control": ("POST", "/v1/users/{account}/control"),
    # `B959`, added by `P20-07`: whether this account's home exists, asked
    # WITHOUT making it — every other account route runs `ensure` first, so
    # until this route a panel that only looked made an account (and, on the
    # Ubuntu backend, a Unix user and a desktop). Never `ensure`s, never
    # starts anything. -> {"account", "exists": bool, "home": str|None}
    # Placement, added: the VM backend's host also answers "placement" (one
    # of PLACEMENTS: where this person's workstation is or will be made).
    # A daemon older than this answers `404 not_found`; a caller reads that
    # as "cannot tell", never as "does not exist".
    # `B1684`, added: "projects_env" — the folder this daemon gives every
    # command the account runs as `$PROJECTS_ENV` (the VM host: only while
    # the machine runs, since the machine gives it). Missing from an older
    # daemon, where a path spelled against it stays unknown to the gate.
    "account": ("GET", "/v1/users/{account}"),
    # `B984`, added: the machine's clock, so the VM backend's host can keep each
    # of its machines to its own time over the one channel it has to them (no
    # NTP server, no pool — `Law 16`). Needs the token.
    #   {} -> {"time": float}                 this daemon's clock, epoch seconds
    #   {"step_s": float} -> {"time": float}  the clock stepped by that much first
    # Only a daemon started with `--backend vm` — one of the VM host's own
    # machines — steps its clock; any other answers `unavailable`, and a step
    # that is not a finite number of seconds within MAX_CLOCK_STEP_S is
    # `bad_request`.
    "clock": ("POST", "/v1/clock"),
    # `P25-05`, added: the person's own browser — Firefox in this account,
    # driven over WebDriver BiDi (`workstation/browser.py`).
    #   {"action": one of BROWSER_ACTIONS, ...its fields, "holder": "agent"|"person"="agent"}
    #   -> {"ok": true, "action", "url", "title", "tabs": [{"tab", "url", "current"}]}
    #      `read` adds {"text", "cut", "elements": [{"ref", "tag", "label", "type"?, "href"?,
    #      "box"?}], "viewport"?}; `G1` (`D-2026-11-01-04`), added: every element in view is
    #      numbered and carries "box", [x, y, w, h] in the viewport's CSS pixels — the page's
    #      screenshot's — and "viewport" is [width, height], so marks can be drawn on it;
    #      `frame` is {"mime", "data_b64", "digest", "width", "height", "url", "title", "tabs",
    #      "activity": [{"id", "seq", "at", "who", "action", "label", "x"?, "y"?,
    #                    "phase": "doing"|"done"|"failed"}], "seq"} — what the browser did
    #      after "since" (`P25-07`, added) — or `304` when "if_none_match" names the frame
    #      the caller has and nothing was done since. Asking for frames is watching: while
    #      someone watches, the agent's hand waits a moment before it acts.
    # While a person holds the screen, the agent's actions are `409 busy`
    # (`input`'s rule: the browser is on that screen). A daemon older than
    # this answers `404 not_found`.
    "browser": ("POST", "/v1/users/{account}/browser"),
    # `P27-04`, added. The account's whole set of names and pinned certificates:
    # {"map": {name: address}, "pins": [{"origin", "pem"}]}
    # -> {"proxy": "http://127.0.0.1:N" | null, "ca_file": path | null, "names": [...],
    #     "pins": int, "digest", "changed": bool}. A change restarts the browser.
    "names": ("POST", "/v1/users/{account}/names"),
    # `P16-20`, added (`D-2026-10-25-02`), trimmed (`D-2026-10-25-03`): what
    # network the workstation is on, and whether it can reach one host
    # (`workstation/netcheck.py`), as the account, within its network mode.
    #   {"action": one of NETWORK_ACTIONS, ...}
    #   interfaces {} -> {"interfaces": [{name, up, addresses:[{ip, cidr, family}]}], "ip_available"}
    #   reach {host, port, timeout_ms?, deny?: [{name, cidrs}]} -> {"host", "address", "port",
    #         "result": "connected"|"refused"|"no answer", "via_gateway", "took_ms"}
    # Which hosts may be reached is Pantheon's, decided before the call
    # (`src/networks.py`): a run's scope, and a network marked untrusted, whose
    # ranges ride along as `deny` and are checked after the name resolves here.
    "network": ("POST", "/v1/users/{account}/network"),
    # `D-2026-10-31-01`, added: the account's live desktop — its display served
    # by KasmVNC (`workstation/ubuntu.py`), so a person sees it move as it moves
    # and takes it over without a frame's wait.
    #   GET, no `Upgrade` -> {"kind": one of DESKTOP_KINDS | null, "holder": "agent"|"person",
    #                         "why": str — only when "kind" is null}
    #   GET with `Upgrade: websocket`, `Sec-WebSocket-Protocol: DESKTOP_SUBPROTOCOL`
    #       and ?viewer=one of DESKTOP_VIEWERS -> `101`, then the display's RFB
    #       stream on that websocket, both ways, byte for byte. `person` drives
    #       only while the person holds the display (`control`) and watches
    #       otherwise; `watch` — an admin looking on (`B1424`) — never drives.
    # A "kind" of null is a display that has no live desktop (a machine without
    # KasmVNC, a system without a display): the caller shows screenshots. An
    # error before the `101` is the usual JSON one; after it there is only the
    # stream, and the end of the stream is the end of the desktop. A daemon
    # older than this answers `404 not_found`.
    "desktop": ("GET", "/v1/users/{account}/desktop"),
    # `D-2026-11-01-01`, added: the account's browser on a screen of its own —
    # Firefox alone on a second display of the account's, served by KasmVNC
    # like the desktop (`workstation/ubuntu.py`, an `XDisplay` of role
    # "browser"), so a person sees the browser the agent drives as it moves,
    # apart from the desktop, with Firefox's own tabs and address bar, and
    # takes it over. `ROUTES["desktop"]`'s two shapes and its rules exactly —
    # the same viewers and subprotocol, `person` driving exactly while the
    # person holds `control` — for that screen; the GET without the upgrade
    # also starts the browser. A "kind" of null is a browser without a screen
    # of its own (no KasmVNC here: it runs headless, as before), shown as
    # `frame`s. A daemon older than this answers `404 not_found`.
    "browser_screen": ("GET", "/v1/users/{account}/browser/screen"),
    # `B1733` (`D-2026-11-01-02`), added: the account's **starting point** —
    # the workstation as its person set it up, which `reset` then puts back
    # instead of the image's own clean start. On the container backend it is
    # the home ("scope": "home": what was installed system-wide stays until
    # the container is made again); on the VM backend, the machine's whole
    # disk ("scope": "machine"), saved with the machine powered off and
    # started again after.
    #   {"action": one of STARTING_POINT_ACTIONS}
    #   -> {"account", "saved": bool, "at": epoch seconds | null,
    #       "scope": one of STARTING_POINT_SCOPES}
    # `save` replaces any saved one; `forget` drops it, so `reset` is the
    # image's clean start again. A daemon older than this answers
    # `404 not_found`.
    "starting_point": ("POST", "/v1/users/{account}/starting-point"),
    # The VM backend's processors for the account's own machine, within the
    # pool an admin makes available (`config`'s `cpus_max`). Kept on the host
    # with the machines, never asked of the machine itself.
    #   {"cpus": VM_CPUS_MIN..cpus_max | null (the default)}, or {} to ask
    #   -> {"account", "cpus": what the machine starts with,
    #       "cpus_choice": int | null, "cpus_default", "cpus_max",
    #       "running_cpus": what the running machine has | null}
    # A running machine given another count powers off cleanly and boots with
    # it on its next use. A backend without machines of its own answers
    # `400 bad_request`; a daemon older than this, `404 not_found`.
    "cpus": ("POST", "/v1/users/{account}/cpus"),
    # `G2` (`D-2026-11-01-04`), added: what on the account's screen can be
    # clicked or typed into, as the desktop's accessibility tree describes it
    # (`workstation/a11y_marks.py`, read as the account on its display) — so
    # the agent is shown the screenshot with each control numbered on it and
    # clicks a number rather than guessing a pixel.
    #   -> {"source": "a11y", "width", "height",
    #       "marks": [{"role", "name", "box": [x, y, w, h], "app", "window"?, "editable"?}],
    #       "windows": [{"app", "name", "box", "role", "active", "id", "marks"}],
    #       "why"?: str — when the tree could not be read (then "marks" is empty)}
    # Boxes are in the screenshot's own pixels, on the screen, at most
    # MAX_MARKS of them, in reading order; a control a window covers is left
    # out. `windows` says which windows the tree describes (their "marks"
    # count), so the caller reads the picture for one it does not. A screen
    # that has no tree answers `unavailable`; a daemon older than this answers
    # `404 not_found`. Either way the caller reads the picture instead.
    "marks": ("GET", "/v1/users/{account}/marks"),
    # `B1751`, added: the account's **phone** — Google's Android Emulator
    # running a real Android system image as one of `PHONE_DEVICES`
    # (`workstation/phone.py`), on a screen of its own like the browser's: an
    # `XDisplay` of role "phone" under KasmVNC, where scrcpy shows the
    # emulator's display and turns a click into a touch, a drag into a swipe
    # and the wheel into a fling. Only where the workstation was built with it
    # (`WORKSTATION_PHONE=on`) and the host has KVM: Android's emulator does
    # not run usefully without it, and the answer says which is missing.
    #   {"action": one of PHONE_ACTIONS, ...its fields, "holder": "agent"|"person"="agent"}
    #   status {}            -> the phone's state (below), starting nothing
    #   start {device?}      -> the state; boots the device (the person's last, or
    #                           PHONE_DEFAULT_DEVICE) and returns while it boots
    #   stop {}              -> the state; the emulator saved and stopped
    #   device {device}      -> the state; that device chosen, and booted if one ran
    #   button {button}      -> one of PHONE_BUTTONS pressed on the device
    #   posture {posture}    -> one of PHONE_POSTURES (a foldable only)
    #   rotate {}            -> the device turned a quarter
    #   open_url {url}       -> the address opened on the device (http, https)
    #   screenshot {}        -> `ROUTES["screenshot"]`'s answer, of the phone's screen
    #   input {input, ...}   -> `ROUTES["input"]`'s, on the phone's screen: "input" is
    #                           one of INPUT_ACTIONS (its fields beside it, and
    #                           "screenshot_after"), in that screen's own pixels
    #   marks {}             -> `ROUTES["marks"]`'s, read from the device's own UI tree
    #                           (uiautomator), boxes in the phone screen's pixels
    #   install {device?, accept_license?}
    #                        -> `B1756`: the state; what the device needs (the SDK's
    #                           tools the first time, its system image) installed by
    #                           `provision.sh phone`, then the device booted. The
    #                           Android SDK License is accepted once, by a person
    #                           ("accept_license": true with holder "person"); `start`
    #                           of a device not installed yet installs it the same way.
    #   app {name, data_b64, package?, launch?=true}
    #                        -> `code-ide` P10 (`B2330`): an app (.apk, at most
    #                           MAX_FILE_BYTES) installed with `adb install -r -t`,
    #                           then, given its package, opened at its launcher
    #                           activity: {"ok", "action": "app", "name", "bytes",
    #                           "sha256", "package", "opened"}. A running device
    #                           only, never the browser preview.
    # `B1756`: each device in "devices" also says "installed" and "android" (its
    # Android version); the state says "installed", "license": {"accepted", "url"},
    # "install": {"state": idle|running|done|failed, "step"?, "step_label"?,
    # "percent"?, "said"?, "why"?, "android"?} and, for a device not installed,
    # "can_install". State "installing" is a device being installed.
    # The state: {"ok", "action", "available": bool, "why"?: str, "state": one of
    #   PHONE_STATES, "device": a PHONE_DEVICES key, "devices": [{"id", "name",
    #   "maker", "kind", "foldable", "width", "height", "density"}], "posture":
    #   one of PHONE_POSTURES | null, "rotation": 0|1|2|3, "screen": [w, h],
    #   "accel": "kvm" | null, "android": str (the system image)}.
    # While a person holds the screen the agent's actions other than `status`,
    # `screenshot` and `marks` are `409 busy` (one holder, on every screen). A
    # daemon older than this answers `404 not_found`.
    "phone": ("POST", "/v1/users/{account}/phone"),
    # `B1751`, added: the phone's screen live — `ROUTES["browser_screen"]`'s two
    # shapes and rules exactly, for the phone's display. The GET without the
    # upgrade starts nothing: a phone boots only when asked to (`phone` start).
    "phone_screen": ("GET", "/v1/users/{account}/phone/screen"),
    "phone_choice": ("POST", "/v1/users/{account}/phone/choice"),
    # `code-ide` P1, added: the Code surface's plumbing — the editor, its
    # terminal, and (later phases) its language servers and debug adapters all
    # live in the account's workstation, so the account is the only one that
    # can see or touch them.
    #
    # **Processes** (`workstation/code_procs.py`): a long-lived process the
    # account owns, run as the account, its output kept in a ring of
    # PROC_RING_BYTES the caller reads by offset — so a page that reloads, or
    # a connection that drops, picks up where it was and is told when the
    # ring passed it ("dropped"). Two kinds:
    #   "pty"  — a terminal: a pseudo-terminal, `cols` x `rows`, stdout and
    #            stderr as one stream, the way a person's shell is.
    #   "pipe" — plain pipes, stdout and stderr kept apart: what a language
    #            server or a debug adapter speaks its protocol on.
    #   proc_open {"kind", "argv"?: [str], "command"?: str, "cwd"?, "env"?,
    #              "cols"?, "rows"?, "title"?}
    #       -> the process (below). With neither "argv" nor "command" a "pty"
    #          is the account's login shell; "command" runs through `bash -lc`.
    #   proc_read {"id", "since"?: int, "stream"?: "out"|"err", "wait_ms"?,
    #              "max_bytes"?}
    #       -> {"id", "data_b64", "offset": where the data starts, "next": the
    #           offset to ask for next, "dropped": bool, "running", "exit_code"}
    #          Waits up to "wait_ms" (at most PROC_MAX_WAIT_MS) for anything
    #          past "since"; an empty answer is a quiet process.
    #   proc_write {"id", "data_b64"} -> {"id", "written"}
    #   proc_resize {"id", "cols", "rows"} -> the process ("pty" only)
    #   proc_close {"id"} -> {"id", "closed": true}; the process group killed
    #   proc_list {} -> {"procs": [the process, ...]}
    # The process: {"id", "kind", "title", "argv", "cwd", "pid", "running",
    #               "exit_code", "cols", "rows", "started", "next"}.
    # Another account's id is `404 not_found`, never `403`: one account cannot
    # learn another has a process. At most PROC_MAX_PER_ACCOUNT each.
    "proc_open": ("POST", "/v1/users/{account}/procs/open"),
    "proc_read": ("POST", "/v1/users/{account}/procs/read"),
    "proc_write": ("POST", "/v1/users/{account}/procs/write"),
    "proc_resize": ("POST", "/v1/users/{account}/procs/resize"),
    "proc_close": ("POST", "/v1/users/{account}/procs/close"),
    "proc_list": ("POST", "/v1/users/{account}/procs/list"),
    # **Search** (`workstation/code_search.py`), as the account, inside its
    # jail. What a `.gitignore` ignores is not searched (ripgrep where the
    # image has it, `git grep` in a repository otherwise).
    #   {"action": one of SEARCH_ACTIONS, "path"?, "query"?, "regex"?: bool,
    #    "case"?: one of SEARCH_CASES, "globs"?: [str], "max_results"?}
    #   text  -> {"path", "engine", "matches": [{"path", "line", "col", "text"}],
    #             "truncated"}
    #   files -> {"path", "engine", "files": [path, ...], "truncated"}
    # Paths in the answer are relative to "path".
    "search": ("POST", "/v1/users/{account}/search"),
    # **Watch** (`workstation/code_watch.py`): what changed under a folder,
    # by the kernel's inotify, as offsets into the folder's own list of
    # changes — the editor sees a file the agent or a terminal changed.
    #   {"path"?, "since"?: int, "wait_ms"?}
    #   -> {"path", "available": bool, "events": [{"seq", "path", "kind": one
    #       of WATCH_KINDS}], "next", "overflow": bool}
    # "overflow" is changes lost (the kernel's queue, or more than the list
    # keeps): the caller reads the folder again. "available" false is a
    # system without inotify; the caller polls `list` instead.
    "watch": ("POST", "/v1/users/{account}/watch"),
    # ── own images (the owner, 2026-12-10), added. The VM backend's host only.
    # An admin gives the host an operating-system image of their own — a live
    # ISO, a raw disk image or a qcow2 — by uploading it or by a link Pantheon
    # fetches, and chooses who runs it ("Direct image upload, and the link. For
    # admin controls, admin only. Admins provide the image to the backend.").
    # A person assigned one gets, as their machine, that image booted on a
    # throwaway disk made fresh at every start. Pantheon's own software is not
    # in it, so only the screen, keyboard and mouse reach it: `screenshot`,
    # `input` and `control` are answered by the host itself (QEMU's screen and
    # input), `desktop` answers `available: false` with `OWN_IMAGE_SCREEN_WHY`,
    # and every other per-account route answers `unavailable` with
    # `OWN_IMAGE_ONLY_SCREEN`. Every other backend answers `not_found` to these
    # three routes and refuses `config`'s `own_images` (`400`).
    #
    # The library:
    #   -> {"images": [OWN_IMAGE_FIELDS ...], "max_bytes": int,
    #       "free_bytes": int | null}
    "own_images": ("GET", "/v1/own-images"),
    # One image, as the request body itself (not JSON): `Content-Length` is
    # required and at most OWN_IMAGE_MAX_BYTES and the free space; the query
    # carries "name" (1..OWN_IMAGE_NAME_MAX printable characters) and,
    # optionally, "sha256" (64 hex) which the bytes must match. The host reads
    # the format from the bytes (OWN_IMAGE_FORMATS) and refuses anything else,
    # and a qcow2 that names a backing or data file (it could point at another
    # person's disk) — `400 bad_request` with a sentence; too big is
    # `413 too_large`.
    #   -> {"image": OWN_IMAGE_FIELDS}
    "own_image_add": ("PUT", "/v1/own-images"),
    # Takes the image out of the library. Everyone assigned it is put back on
    # Pantheon's desktop, and a machine running it is powered off first.
    #   -> {"removed": bool, "people": [account, ...] (the ones moved back)}
    "own_image_remove": ("DELETE", "/v1/own-images/{image}"),
    # And `config` takes
    #   "own_images": {"people": {account: image id}}
    # which replaces the whole map (an account not named runs Pantheon's own
    # desktop); an id the library does not hold is `400`. A running machine
    # whose image changes powers off cleanly and boots the new one on its next
    # use. The host's `health` (with the token) and `config` answer
    #   "own_images": {"people": {account: image id}, "count": int}
    # and its `ensure` and `account` answers add
    #   "own_image": {"id", "name", "format"} | null
}

# ── what the fields may hold ──────────────────────────────────────────────────
SHELLS = ("bash", "python")
ENTRY_TYPES = ("file", "dir", "symlink", "other")
SCREENSHOT_FORMATS = ("png", "jpeg")
HOLDERS = ("agent", "person")
# `D-2026-10-31-01`. What serves a live desktop (`ROUTES["desktop"]`), who may
# look at one, and the websocket subprotocol its stream travels in — RFB is
# binary, and KasmVNC's own web client asks for exactly this one.
DESKTOP_KINDS = ("kasmvnc",)
DESKTOP_VIEWERS = ("person", "watch")
DESKTOP_SUBPROTOCOL = "binary"
# The most a desktop handshake's answer may be before the stream starts.
MAX_DESKTOP_HANDSHAKE_BYTES = 16_384
# `P16-20` / `D-2026-10-25-03`. The network actions (`workstation/netcheck.py`):
# one connection per `reach`, no ranges.
NETWORK_ACTIONS = ("interfaces", "reach")
# `B1751`. The phone (`ROUTES["phone"]`, `workstation/phone.py`).
PHONE_ACTIONS = ("status", "start", "stop", "device", "button", "posture", "rotate",
                 "open_url", "screenshot", "input", "marks", "install", "preview", "edition", "transfer", "usb",
                 "app")
PHONE_EDITIONS = ("standard", "google_play")
# `code-ide` P10 (`B2330`). An Android app id, like com.example.app: two or more
# dot-separated parts, each a letter then letters, digits or `_`. Judged part
# by part, so a caller's string is never fed to a pattern that can backtrack
# (CodeQL `py/polynomial-redos` on a single pattern with a repeated group).
APP_ID_MAX = 255
_APP_ID_PART = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


def is_app_id(value) -> bool:
    """Whether `value` is an Android app id (`com.example.app`)."""
    if not isinstance(value, str) or not value or len(value) > APP_ID_MAX:
        return False
    parts = value.split(".")
    return len(parts) >= 2 and all(_APP_ID_PART.fullmatch(part) for part in parts)
PHONE_ISOLATION_REQUIRED = ("Android runs as its own VM beside your desktop, on Pantheon's Android VM "
                            "service, never inside the desktop. That service isn't running here. An "
                            "admin starts it with the rest of Pantheon (docker compose up -d --build "
                            "android-vm), or on a host without Docker with python -m "
                            "workstation.native_android.bootstrap up (docs/android-host.md). Your "
                            "device data is kept.")
#: The ones that never move the phone, so never `busy`.
PHONE_LOOK_ACTIONS = ("status", "screenshot", "marks")
PHONE_STATES = ("off", "installing", "starting", "on", "unavailable")
#: `B1753`. What runs as the phone: the real Android ("android", which needs
#: KVM), or an explicitly requested web preview ("mobile_view": the
#: workstation's Firefox shaped and identified as the device). The state's
#: "mode" says which; with "mobile_view" it also says "why_not_android".
PHONE_MODES = ("android", "mobile_view")
#: The hardware keys, each the Android key code it sends (`input keyevent`).
PHONE_BUTTONS = {"power": 26, "volume_up": 24, "volume_down": 25, "back": 4, "home": 3,
                 "recents": 187}
#: A foldable's two postures: open flat, or closed onto its cover screen.
PHONE_POSTURES = ("open", "half_open", "closed")
#: The real devices a phone can be: each one's screen as the maker ships it
#: (pixels and the density Android draws at), and for a foldable the cover
#: screen it shows when closed — emulated as a region of the inner screen, the
#: way the SDK's own foldable devices are, so its width is the cover's and its
#: height the inner's. Every profile runs generic Android. These profiles
#: approximate hardware dimensions and appearance, not retail device identity
#: or OEM firmware. OEM images are a future option only after technical
#: validation and an explicit review of acquisition and redistribution rights.
PHONE_DEVICES: Dict[str, Dict] = {
    # ── Google ──
    "pixel_9": {"name": "Google Pixel 9", "maker": "Google", "kind": "phone",
                "width": 1080, "height": 2424, "density": 420},
    "pixel_9_pro": {"name": "Google Pixel 9 Pro", "maker": "Google", "kind": "phone",
                    "width": 1280, "height": 2856, "density": 480},
    "pixel_9_pro_xl": {"name": "Google Pixel 9 Pro XL", "maker": "Google", "kind": "phone",
                       "width": 1344, "height": 2992, "density": 480},
    "pixel_8": {"name": "Google Pixel 8", "maker": "Google", "kind": "phone",
                "width": 1080, "height": 2400, "density": 420},
    "pixel_8a": {"name": "Google Pixel 8a", "maker": "Google", "kind": "phone",
                 "width": 1080, "height": 2400, "density": 420},
    "pixel_9_pro_fold": {"name": "Google Pixel 9 Pro Fold", "maker": "Google", "kind": "foldable",
                         "width": 2076, "height": 2152, "density": 420, "cover_width": 1038},
    "pixel_fold": {"name": "Google Pixel Fold", "maker": "Google", "kind": "foldable",
                   "width": 2208, "height": 1840, "density": 420, "cover_width": 1104},
    "pixel_tablet": {"name": "Google Pixel Tablet", "maker": "Google", "kind": "tablet",
                     "width": 2560, "height": 1600, "density": 320},
    # ── Samsung ──
    "galaxy_s25": {"name": "Samsung Galaxy S25", "maker": "Samsung", "kind": "phone",
                   "width": 1080, "height": 2340, "density": 420},
    "galaxy_s25_ultra": {"name": "Samsung Galaxy S25 Ultra", "maker": "Samsung", "kind": "phone",
                         "width": 1080, "height": 2340, "density": 440},
    "galaxy_a55": {"name": "Samsung Galaxy A55", "maker": "Samsung", "kind": "phone",
                   "width": 1080, "height": 2340, "density": 420},
    "galaxy_z_fold6": {"name": "Samsung Galaxy Z Fold6", "maker": "Samsung", "kind": "foldable",
                       "width": 1856, "height": 2160, "density": 420, "cover_width": 928},
    "galaxy_tab_s9": {"name": "Samsung Galaxy Tab S9", "maker": "Samsung", "kind": "tablet",
                      "width": 2560, "height": 1600, "density": 320},
    "galaxy_tab_s10_ultra": {"name": "Samsung Galaxy Tab S10 Ultra", "maker": "Samsung", "kind": "tablet",
                             "width": 2960, "height": 1848, "density": 320},
    # Generic SDK clamshells at the manufacturers' panel resolutions; not OEM firmware.
    "galaxy_z_flip6": {"name": "Samsung Galaxy Z Flip6", "maker": "Samsung", "kind": "foldable",
                       "width": 1080, "height": 2640, "density": 420, "cover_width": 720,
                       "cover_height": 748, "fold_axis": "horizontal"},
    "razr_50_ultra": {"name": "Motorola Razr 50 Ultra", "maker": "Motorola", "kind": "foldable",
                      "width": 1080, "height": 2640, "density": 420, "cover_width": 1080,
                      "cover_height": 1272, "fold_axis": "horizontal"},
    # ── OnePlus and Nothing ──
    "oneplus_12": {"name": "OnePlus 12", "maker": "OnePlus", "kind": "phone",
                   "width": 1440, "height": 3168, "density": 560},
    "oneplus_pad_2": {"name": "OnePlus Pad 2", "maker": "OnePlus", "kind": "tablet",
                      "width": 3000, "height": 2120, "density": 400},
    "nothing_phone_2": {"name": "Nothing Phone (2)", "maker": "Nothing", "kind": "phone",
                        "width": 1080, "height": 2412, "density": 420},
}
#: `B1757`. What each device looks like from the front, for the window and
#: the Devices room to draw it as the thing in the hand: its finish (the
#: frame's colour and the maker's name for it), how round its corners are and
#: how thick its bezel (each a share of the body's short side), where its
#: front camera sits ("punch-center", "punch-left", "punch-right" in the
#: screen; "bezel-top", "bezel-right" in the rim; a foldable's is its inner
#: screen's), and its side keys, edge by edge, top to bottom or left to right.
#: A drawing only: Android is told none of it.
_GOOGLE_KEYS = {"right": ["power", "volume_up", "volume_down"]}
_SAMSUNG_KEYS = {"right": ["volume_up", "volume_down", "power"]}
_SPLIT_KEYS = {"left": ["volume_up", "volume_down"], "right": ["power"]}
_TABLET_KEYS = {"top": ["power", "volume_up", "volume_down"]}
PHONE_LOOKS: Dict[str, Dict] = {
    "galaxy_z_flip6": {"finish": "#b1c5d9", "finish_name": "Blue", "corner": 0.07, "bezel": 0.025,
                       "cutout": "punch-center", "keys": {"right": ["volume_up", "volume_down", "power"]}},
    "razr_50_ultra": {"finish": "#37534d", "finish_name": "Spring Green", "corner": 0.09, "bezel": 0.025,
                      "cutout": "punch-center", "keys": {"right": ["volume_up", "volume_down", "power"]}},

    "pixel_9": {"finish": "#202124", "finish_name": "Obsidian", "corner": 0.12, "bezel": 0.035,
                "cutout": "punch-center", "keys": _GOOGLE_KEYS},
    "pixel_9_pro": {"finish": "#8b8e83", "finish_name": "Hazel", "corner": 0.12, "bezel": 0.03,
                    "cutout": "punch-center", "keys": _GOOGLE_KEYS},
    "pixel_9_pro_xl": {"finish": "#232425", "finish_name": "Obsidian", "corner": 0.11, "bezel": 0.03,
                       "cutout": "punch-center", "keys": _GOOGLE_KEYS},
    "pixel_8": {"finish": "#7d8577", "finish_name": "Hazel", "corner": 0.13, "bezel": 0.04,
                "cutout": "punch-center", "keys": _GOOGLE_KEYS},
    "pixel_8a": {"finish": "#8db1d6", "finish_name": "Bay", "corner": 0.14, "bezel": 0.055,
                 "cutout": "punch-center", "keys": _GOOGLE_KEYS},
    "pixel_9_pro_fold": {"finish": "#252627", "finish_name": "Obsidian", "corner": 0.07, "bezel": 0.03,
                         "cutout": "punch-right", "keys": _GOOGLE_KEYS},
    "pixel_fold": {"finish": "#e6e1d8", "finish_name": "Porcelain", "corner": 0.06, "bezel": 0.05,
                   "cutout": "bezel-right", "keys": _GOOGLE_KEYS},
    "pixel_tablet": {"finish": "#ebe5da", "finish_name": "Porcelain", "corner": 0.05, "bezel": 0.07,
                     "cutout": "bezel-top", "keys": _TABLET_KEYS},
    "galaxy_s25": {"finish": "#2e3950", "finish_name": "Navy", "corner": 0.1, "bezel": 0.03,
                   "cutout": "punch-center", "keys": _SAMSUNG_KEYS},
    "galaxy_s25_ultra": {"finish": "#5b6a7c", "finish_name": "Titanium Silverblue", "corner": 0.05,
                         "bezel": 0.025, "cutout": "punch-center", "keys": _SAMSUNG_KEYS},
    "galaxy_a55": {"finish": "#b8d3ea", "finish_name": "Awesome Iceblue", "corner": 0.1, "bezel": 0.055,
                   "cutout": "punch-center", "keys": _SAMSUNG_KEYS},
    "galaxy_z_fold6": {"finish": "#9aa0a6", "finish_name": "Silver Shadow", "corner": 0.05, "bezel": 0.03,
                       "cutout": "punch-right", "keys": _SAMSUNG_KEYS},
    "galaxy_tab_s9": {"finish": "#3a3b3e", "finish_name": "Graphite", "corner": 0.04, "bezel": 0.05,
                      "cutout": "bezel-top", "keys": _TABLET_KEYS},
    "galaxy_tab_s10_ultra": {"finish": "#6d7074", "finish_name": "Moonstone Gray", "corner": 0.035,
                             "bezel": 0.04, "cutout": "bezel-top", "keys": _TABLET_KEYS},
    "oneplus_12": {"finish": "#2e5a4a", "finish_name": "Flowy Emerald", "corner": 0.11, "bezel": 0.025,
                   "cutout": "punch-left", "keys": _SPLIT_KEYS},
    "oneplus_pad_2": {"finish": "#5e6166", "finish_name": "Nimbus Gray", "corner": 0.05, "bezel": 0.055,
                      "cutout": "bezel-top", "keys": _TABLET_KEYS},
    "nothing_phone_2": {"finish": "#2d2e30", "finish_name": "Dark Grey", "corner": 0.1, "bezel": 0.035,
                        "cutout": "punch-left", "keys": _SPLIT_KEYS},
}
PHONE_CUTOUTS = ("punch-center", "punch-left", "punch-right", "bezel-top", "bezel-right")
PHONE_KEY_SIDES = ("left", "right", "top")
PHONE_DEFAULT_DEVICE = "pixel_9_pro"
#: The most the phone's screen is, in its own pixels: the device's screen
#: scaled to fit, so a screenshot is one a model can read and a stream one a
#: browser can carry. Inside the protocol's screen, so every bound holds.
PHONE_SCREEN_MAX = (1280, 1100)  # the width is SCREEN_WIDTH, stated below


def phone_screen_size(device: str) -> Tuple[int, int]:
    """The phone screen's `(width, height)` for a device: its screen scaled
    to fit `PHONE_SCREEN_MAX`, both even (video encoders want even sides)."""
    d = PHONE_DEVICES.get(device) or PHONE_DEVICES[PHONE_DEFAULT_DEVICE]
    w, h = d["width"], d["height"]
    scale = min(PHONE_SCREEN_MAX[0] / w, PHONE_SCREEN_MAX[1] / h, 1.0)
    return max(2, int(w * scale) // 2 * 2), max(2, int(h * scale) // 2 * 2)


# `B1733`. What a starting point may be asked (`ROUTES["starting_point"]`),
# and what one holds.
STARTING_POINT_ACTIONS = ("status", "save", "forget")
STARTING_POINT_SCOPES = ("home", "machine")
# What `ROUTES["restart"]` started again.
RESTART_KINDS = ("desktop", "machine")
# `ROUTES["power"]`, added.
POWER_ACTIONS = ("status", "on", "off", "restart")
POWER_STATES = ("on", "off")
POWER_WAIT_S = 20.0
MAX_POWER_WINDOWS = 20
# Every action takes coordinates in the screenshot's own pixels; the screen is
# a fixed size, so there is no scaling for either side to get wrong.
INPUT_ACTIONS = (
    "click",          # x, y
    "double_click",   # x, y
    "triple_click",   # x, y
    "right_click",    # x, y
    "middle_click",   # x, y
    "move",           # x, y
    "drag",           # x, y -> to_x, to_y
    "mouse_down",     # x?, y?
    "mouse_up",       # x?, y?
    "scroll",         # x, y, dx, dy (in wheel clicks; +dy is down)
    "type",           # text
    "key",            # keys, xdotool syntax: "ctrl+l", "Return", "alt+Tab"
    "wait",           # ms
)
# `P25-05`. What the browser route does (`ROUTES["browser"]`): open a url,
# read the page (its text and numbered elements), click an element by its
# number or a point, type (into an element, and Enter with "submit"), press
# keys, scroll, go back, forward or reload, list tabs, open, switch to or close
# one, and a frame of the page for the person's window.
# `P27-06`, added: `login` {"origins", "label", "username", "secret", "otp"} fills
# the open page's sign-in form from a saved login, refused unless the page's
# origin is one of `origins`; answers {"filled": ["user name", "password", …],
# "still_asking": bool} and never a value. Only Pantheon's server sends it.
BROWSER_ACTIONS = ("open", "read", "click", "type", "press", "scroll", "back", "forward",
                   "reload", "tabs", "tab_new", "tab_switch", "tab_close", "frame", "login",
                   "note_add", "note_edit", "note_remove", "notes", "note_done", "notes_sent",
                   "inspect", "point", "activity")
# `D-2026-11-01-01`, added. activity {since} -> `frame`'s answer without the
# picture — {"ok", "action", "url", "title", "tabs", "activity", "seq", "view"} —
# for a window that shows the browser live (`ROUTES["browser_screen"]`), so it
# can draw the agent's hand without a screenshot a second. Asking is watching,
# as for `frame`. Both now carry "view": where the page sits on the browser's
# screen, {"x", "y", "w", "h"} in its pixels (under Firefox's tabs and address
# bar), or null for a headless browser, whose page is the whole picture.
# The two a window asks while it watches: never `busy`, whoever holds the screen.
WATCH_ACTIONS = ("frame", "activity")
# `P25-10` / `P25-11`, added. inspect {ref | pointed | selector | x, y | nothing: the page}
#   -> {"ok", "action", "title", "url", "element": {tag, selector, role, text, box, styles,
#      on_background, children, href?, src?, alt?, natural?} | "page": {…counted…},
#      "pointed"?, "elsewhere"?}. point {x, y | page: true} (a person's only)
#   -> {"ok", "action", "pointed": {page, url, title, anchor, facts, page_facts, at}, …state}.
#   Any agent action may carry "why": a sentence the window shows (`P25-12`).
# `P26-01` … `P26-03`, added. Notes pinned to the open page's elements:
#   note_add {x, y, text} · note_edit {note, text?, shapes?} · note_remove {note}
#   (a person's only) · notes {all?} · note_done {note | notes, said?, declined?}
#   · notes_sent {notes}. Each answers {"ok", "action", "url", "notes": [{"id", "n",
#   "page", "anchor": {"selector", "tag", "role", "text"}, "at", "text", "shapes",
#   "status": "open"|"sent"|"done"|"declined", "said", "lost"?, "box"?, "where"?}]}.
NOTE_ACTIONS = ("note_add", "note_edit", "note_remove", "notes", "note_done", "notes_sent")
BACKENDS = ("container", "vm", "remote")
# What an admin may choose: a backend, or `auto` — the VM where this install has
# one on KVM, else the container (`D-2026-10-25-04` §4). `auto` is a choice, not
# something a daemon reports; `BACKENDS` stays the daemon's vocabulary.
BACKEND_CHOICES = ("auto",) + BACKENDS
# ── what the machine is (`P20-07`, added) ─────────────────────────────────────
# `health`, for a caller with the token, also answers
#   "machine": {"virtualization": str, "accel": "kvm"|"tcg"|None}
# `virtualization` is systemd-detect-virt's word for what the daemon runs on
# ("none" on bare metal, "kvm", "qemu", "docker", "vmware", …, or "unknown"
# when it cannot be told). For a QEMU guest it is also the speed answer:
# "kvm" is hardware-accelerated and "qemu" is QEMU emulating the CPU in
# software (TCG) — slow, and said rather than left for a person to wonder.
# `accel` restates exactly that in one of `ACCELS`, and is None for anything
# that is not a QEMU guest. The VM backend's host answers "image" there too:
# one of `MACHINE_IMAGE_STATES`, whether the Ubuntu image every person's
# machine starts from is ready (`workstation/vm.py`).
ACCELS = ("kvm", "tcg")
# `waiting` (added 2026-10-31): a host that makes its image on first use
# (`PANTHEON_WORKSTATION_VM_IMAGE=on_first_use`) and has not been asked yet.
MACHINE_IMAGE_STATES = ("ready", "preparing", "failed", "waiting")
# `B979`, added. The VM backend's host powers off a machine nobody has used for
# a while and caps how many run (`workstation/vm.py`). Its `health`, for a
# caller with the token, also answers
#   "machines": {"running": int, "max_running": int|None, "idle_stop_s": float|None}
# (None: no cap / never stopped for being unused), and its `account` route adds
#   "machine": one of MACHINE_STATES
# for a person whose machine exists — whether it is up, or powered off with its
# disk kept until their next call boots it. No other backend says either.
MACHINE_STATES = ("running", "stopped")
# `B1661`, added. `health`, for a caller with the token, also answers
#   "run": str
# made when the daemon starts and new at every start. An address is not a
# daemon: one reinstalled or replaced at the address Pantheon knows — or, in a
# test run, started on a port an earlier one freed — is another daemon, with
# its homes where it keeps them. Pantheon remembers an account's home per run
# (`src/agent_tools/workstation_tools._home_path`), not per address.
# `P20-06`. What the admin chose; where it is enforced is that row's subject.
NETWORK_MODES = ("full", "internet", "none")

# The VM backend's memory for each person's machine, in MiB, when an admin
# chooses one (`config`'s `memory_mib`; null is automatic). The bounds are the
# ones `PANTHEON_WORKSTATION_VM_MEMORY_MIB` always had.
VM_MEMORY_MIN_MIB = 1024
VM_MEMORY_MAX_MIB = 262_144

# The VM backend's processors for each person's machine (`ROUTES["cpus"]`) and
# the pool an admin makes available (`config`'s `cpus_max`; null is every
# processor the host has). The bounds are the ones
# `PANTHEON_WORKSTATION_VM_CPUS` always had.
VM_CPUS_MIN = 1
VM_CPUS_MAX = 64

# Placement (the owner, 2026-11-17): where a person's machine is on the VM
# backend. `own` is a machine of their own, the wall between people a
# hypervisor. `shared` is one machine several people share, a Unix account and
# desktop each in it, the wall Unix permissions — so `sudo` is always off in
# it, whatever the admin chose for machines of their own: with it on, one
# person's agent is root there and reads everyone's home. `SHARED_MACHINE` is
# that machine's name on the host; it never matches `ACCOUNT_RE`, so no
# person's own machine can be it.
PLACEMENTS = ("own", "shared")
DEFAULT_PLACEMENT = "own"
SHARED_MACHINE = "shared"
MAX_PLACEMENT_PEOPLE = 10_000

# Own images (`ROUTES["own_images"]`). `iso` boots as a read-only CD with an
# empty throwaway disk beside it; `raw` and `qcow2` boot from a throwaway
# overlay on top of the image, which itself is never written.
OWN_IMAGE_FORMATS = ("iso", "raw", "qcow2")
# What the library says of each image.
OWN_IMAGE_FIELDS = ("id", "name", "format", "bytes", "sha256", "added")
OWN_IMAGE_ID_RE = re.compile(r"^img-[0-9a-f]{12}$")
OWN_IMAGE_NAME_MAX = 80
# The host's own ceiling. An admin's own cap (Pantheon's
# `workstation_own_image_max_gib`) sits under it.
OWN_IMAGE_MAX_BYTES = 128 * 1024 ** 3
# The empty disk an ISO boots beside, and the most a raw/qcow2 overlay may grow
# to, in GiB. Sparse: it takes only what the machine writes, and it is thrown
# away when the machine powers off.
OWN_IMAGE_SCRATCH_GIB = 32
OWN_IMAGE_SCREEN_WHY = ("This machine runs an image of its own, so it shows as pictures: "
                        "take over to use its mouse and keyboard.")
OWN_IMAGE_ONLY_SCREEN = ("Your workstation runs {name}, an image an admin gave it. Pantheon "
                         "can see its screen and use its keyboard and mouse, and nothing else: "
                         "no shell, files, browser or phone tools.")

# ── the network mode in force (`P20-06`, additive) ────────────────────────────
#
# THE ADVERSARY (`Law 17`, named in `D-2026-09-30-03`): content the agent reads
# steers it into running code that reaches devices on the owner's network. With
# `sudo` on (the default) that code is root inside the workstation, so a rule
# root can change is not enforcement. Who holds the mode is therefore reported,
# never assumed — one word, not a pair of booleans (`Law 10`):
#
#   gate      rules in the network namespace's owner: a separate container
#             (`workstation/gate.py`) that the workstation shares a network with
#             and cannot reach into. They hold for every process in the
#             workstation, root included — measured 2026-10-01: root there
#             cannot change them (no CAP_NET_ADMIN) or write around them (no
#             CAP_NET_RAW, which the overlay drops; with it, a raw frame got a
#             SYN-ACK from a blocked LAN host past the rules).
#   accounts  rules the daemon itself holds, for workstation accounts only
#             (`meta skuid` over the account uid range). They hold while `sudo`
#             is off; an account with `sudo` is root and can delete them. What a
#             VM or another machine running `--system ubuntu` can do.
#   none      nothing enforces a mode: the workstation has whatever network its
#             machine gives it.
#   hypervisor  (`B992`, added) the VM backend's host holds it outside each
#             person's machine: QEMU starts the machine's network with
#             `restrict=on`, so nothing it sends is routed out or to the host
#             but the one forwarded port. Root in the machine cannot change it.
#             `none` only — user-mode networking cannot filter by destination,
#             so *internet* on that backend is `accounts`, held in each machine.
NETWORK_ENFORCEMENT = ("gate", "accounts", "none", "hypervisor")

# What *internet* excludes: every address that is not on the public internet —
# private and shared ranges (the LAN, Docker's own networks, CGNAT/Tailscale),
# loopback, link-local (and the 169.254.169.254 metadata service in it),
# documentation and benchmarking ranges, 6to4 (which tunnels to any IPv4 address,
# a LAN one included), multicast and reserved. One list, both sides read it
# (`Law 7`); `tests/test_the_workstation_network_is_the_one_chosen.py` checks it
# covers every range the standard library calls not global, and adds only
# multicast and the deprecated site-local range on top.
# Loopback inside the workstation itself stays open in every mode — a dev server
# on localhost is the workstation talking to itself.
INTERNET_EXCLUDED_V4 = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15",
    "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/3",
)
INTERNET_EXCLUDED_V6 = (
    "::/127", "::ffff:0:0/96", "64:ff9b:1::/48", "100::/64", "2001::/23", "2001:db8::/32",
    "2002::/16", "3fff::/20", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8",
)

# The network gate (`workstation/gate.py`): its own port beside the daemon's, in
# the network namespace the two share, and its own token in its own volume —
# one the workstation does not mount, so root in the workstation cannot read it
# and tell the gate to open up. The overlay sets `GATE_URL_ENV` on Pantheon;
# without it there is no gate, and the daemon's own report is all there is.
GATE_AGENT_NAME = "pantheon-workstation-net"
GATE_PORT = 7041
GATE_URL_ENV = "PANTHEON_WORKSTATION_NET_URL"
GATE_PAIRING_DIR_ENV = "PANTHEON_WORKSTATION_NET_PAIRING"
DEFAULT_GATE_PAIRING_DIR = "/workstation-net-pairing"
GATE_ROUTES: Dict[str, Tuple[str, str]] = {
    # No token. {"ok", "agent": GATE_AGENT_NAME, "protocol", "mode",
    #            "enforcement": "gate", "self_test", "applied_at", "refused"}
    # `B1021`, added: "refused" — packets the rules refused since the mode was
    # written (an int, or null when nft cannot be asked).
    # `mode` is read back from the kernel's own table after it was written,
    # not remembered; `self_test` is one of GATE_SELF_TESTS.
    "health": ("GET", "/v1/network"),
    # {"mode": one of NETWORK_MODES} -> the health answer, after the rules are
    # in force. Needs the gate's token. `B2791`, added: {"closed": [range, ...]}
    # beside it or alone, refused in every mode; `health` answers "closed", the
    # list the kernel holds, or null when it holds none that was asked for.
    "mode": ("POST", "/v1/network"),
}
# `refused`: a connection to a test address the mode excludes (192.0.2.1, a
# documentation address that is never a real host) was refused by the rules
# just written — measured, at the moment they were applied. `not_needed`: the
# mode is `full`, and there is nothing to refuse.
GATE_SELF_TESTS = ("refused", "not_needed")

# ── the bounds, stated once ───────────────────────────────────────────────────
# `G2` (`D-2026-11-01-04`). The most marks one screen answers, and the most of
# a control's name that travels with it.
MAX_MARKS = 80
MARK_NAME_MAX = 80
SCREEN_WIDTH = 1280
SCREEN_HEIGHT = 800
DEFAULT_EXEC_TIMEOUT_S = 120.0
MAX_EXEC_TIMEOUT_S = 3600.0
# Per stream, in bytes, kept from the END of the output (the end is where the
# error is). The tool layer caps again at `MAX_OUTPUT_CHARS` for the model;
# this bound is what a runaway `yes` cannot exceed on the wire.
MAX_OUTPUT_BYTES = 1_000_000
MAX_FILE_BYTES = 20_000_000
MAX_LIST_ENTRIES = 5_000
# The largest request body the daemon reads: a max-size file in base64, plus
# room for the JSON around it.
MAX_BODY_BYTES = (MAX_FILE_BYTES * 4) // 3 + 64_000
MAX_TYPE_CHARS = 20_000
# Wheel clicks per scroll, each way (`B973`, found by `P20-04`: the bound was a
# literal in the daemon, so the tool's schema could not state it).
MAX_SCROLL_CLICKS = 50
MAX_WAIT_MS = 30_000
# `P25-05`. The agent browser's page, in CSS pixels: the screen's size, so a
# frame and a screenshot read the same. `D-2026-11-01-01`: that is the page of
# a headless browser; on a screen of its own the page is the window's content,
# under Firefox's tabs and address bar, so a little shorter — every frame says
# its own size, and a point is checked against the page as it is.
BROWSER_WIDTH = SCREEN_WIDTH
BROWSER_HEIGHT = SCREEN_HEIGHT
# `P20-07`, added. How much longer than its own bound a per-account route may
# take when the backend has to start that person's machine before it can
# answer — the VM backend boots one on first use and after a reset
# (`workstation/vm.py`). A caller waits this long on top before calling the
# workstation down. The VM host itself refuses to wait longer and answers
# `unavailable` with a sentence instead.
MACHINE_START_S = 600.0
# `B984`, added: the largest step a `clock` request may ask for, either way
# (ten years — a machine whose clock is wrong by more was never set at all).
MAX_CLOCK_STEP_S = 10 * 366 * 86400.0
# `code-ide` P1, added (`ROUTES["proc_open"]`, `["search"]`, `["watch"]`).
PROC_KINDS = ("pty", "pipe")
PROC_STREAMS = ("out", "err")
PROC_RING_BYTES = 2_000_000
PROC_MAX_PER_ACCOUNT = 24
PROC_MAX_WAIT_MS = 25_000
PROC_MAX_ARGV = 256
PROC_MAX_COLS = 1000
PROC_MAX_ROWS = 1000
SEARCH_ACTIONS = ("text", "files")
SEARCH_CASES = ("smart", "sensitive", "insensitive")
SEARCH_MAX_RESULTS = 5_000
SEARCH_MAX_FILES = 200_000
SEARCH_TIMEOUT_S = 60.0
WATCH_KINDS = ("created", "modified", "deleted")
WATCH_MAX_EVENTS = 10_000
WATCH_MAX_DIRS = 20_000
WATCH_MAX_PER_ACCOUNT = 8

# ── errors ────────────────────────────────────────────────────────────────────
# code -> HTTP status. The client maps each to its own exception text; the
# daemon never invents a code outside this table.
ERRORS: Dict[str, int] = {
    "bad_request": 400,
    "unauthorized": 401,
    "outside_home": 403,
    # `P20-01`, added: the path is inside the home (or the jail is lifted) and
    # the account itself may not touch it — a file it made read-only, a
    # directory it cannot search. Not `outside_home`: that answer would send a
    # person looking for the wrong fix (`Law 10`).
    "forbidden": 403,
    "not_found": 404,
    "busy": 409,          # a person holds the display (`control`)
    "usb_ejected": 409,   # USB lease revoked; reconnect rather than retry it
    "license": 409,       # SDK terms require explicit acceptance by a person
    # The person's machine is off because somebody turned it off (`ROUTES["power"]`).
    "powered_off": 409,
    # It restarted while the request was in it, and is up again: whether that
    # last step finished is not known.
    "restarted": 409,
    "too_large": 413,
    "unavailable": 503,   # no display, or the account could not be made
    "internal": 500,
}

# ── shared Code projects (`B2564`) ────────────────────────────────────────────
#: Team collaboration plan, phase 8 (the owner, 2026-12-11: *"Shared chats,
#: shared IDE access (on select repos/projects) etc…"*). One person's projects
#: folder stays theirs alone (`PROJECTS_DIR`); a project they share moves to a
#: folder of its own under this one, given to a Unix group of the people who
#: edit it, so each still works as their own account.
SHARED_PROJECTS_DIR = "group"
SHARED_PROJECT_RE = re.compile(r"^[a-z0-9-]{1,20}-[0-9a-f]{8}$")
SHARED_PROJECTS_MAX = 10_000
SHARED_EDITORS_MAX = 1_000


def shared_project_group(slug: str) -> str:
    """The Unix group of a shared project's editors: at most 32 characters."""
    if not SHARED_PROJECT_RE.match(slug or ""):
        raise ValueError(f"{slug!r} is not a shared project")
    return f"pg-{slug}"


# ── accounts ──────────────────────────────────────────────────────────────────
ACCOUNT_PREFIX = "pw-"
ACCOUNT_RE = re.compile(r"^pw-[a-z0-9-]{1,20}-[0-9a-f]{8}$")
LOCAL_OWNER_SLUG = "local"


def account_name(owner: Optional[str]) -> str:
    """The Unix account a Pantheon owner works as inside the workstation.

    Readable (the slug of the username, so `ps` in the workstation says whose
    command it is) and unambiguous (the hash of the exact username, so `Ann`
    and `ann`, or two names that slug alike, are never one account). `None`
    and `""` are the single-user owner. Always matches `ACCOUNT_RE`, always
    fits the 32 characters `useradd` allows.
    """
    raw = owner or ""
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")[:20].strip("-")
    slug = slug or LOCAL_OWNER_SLUG
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{ACCOUNT_PREFIX}{slug}-{digest}"


def project_folder(owner: Optional[str]) -> str:
    """`B1424`. The name of a person's own projects folder — their account
    name without its prefix: readable, and as unambiguous as the account."""
    return account_name(owner)[len(ACCOUNT_PREFIX):]


def project_folder_of(account: str) -> str:
    """The same name, from an account name the daemon was handed."""
    if not ACCOUNT_RE.match(account or ""):
        raise ValueError(f"{account!r} is not a workstation account")
    return account[len(ACCOUNT_PREFIX):]


def route_path(name: str, account: Optional[str] = None, *,
               image: Optional[str] = None) -> Tuple[str, str]:
    """`(method, path)` for a route name, refusing a name not in `ROUTES` and
    an account that does not match `ACCOUNT_RE` — and, for the own-image
    routes, an image id that does not match `OWN_IMAGE_ID_RE`."""
    if name not in ROUTES:
        raise KeyError(f"no workstation route named {name!r}")
    method, template = ROUTES[name]
    if "{image}" in template:
        if not image or not OWN_IMAGE_ID_RE.match(image):
            raise ValueError(f"{image!r} is not an own image id")
        return method, template.format(image=image)
    if "{account}" in template:
        if not account or not ACCOUNT_RE.match(account):
            raise ValueError(f"{account!r} is not a workstation account")
        return method, template.format(account=account)
    return method, template


def error_body(code: str, message: str) -> Dict[str, str]:
    """The one shape an error takes on the wire."""
    if code not in ERRORS:
        code = "internal"
    return {"error": code, "message": message}


__all__ = [
    # `P20-07`, added.
    "ACCELS", "BACKEND_CHOICES", "MACHINE_IMAGE_STATES", "MACHINE_START_S", "TLS_PIN_ENV",
    "VM_PAIRING_DIR_ENV", "VM_URL_ENV",
    # `B979`, added.
    "MACHINE_STATES",
    # `B984`, added.
    "MAX_CLOCK_STEP_S",
    # `D-2026-10-31-01`, added.
    "DESKTOP_KINDS", "DESKTOP_SUBPROTOCOL", "DESKTOP_VIEWERS", "MAX_DESKTOP_HANDSHAKE_BYTES",
    "ACCOUNT_PREFIX", "ACCOUNT_RE", "AGENT_NAME", "BACKENDS", "DEFAULT_EXEC_TIMEOUT_S",
    "DEFAULT_HOST", "DEFAULT_PAIRING_DIR", "DEFAULT_PORT", "ENTRY_TYPES",
    "ERRORS", "HOLDERS", "INPUT_ACTIONS", "LOCAL_OWNER_SLUG", "MARK_NAME_MAX", "MAX_MARKS", "MAX_BODY_BYTES",
    "MAX_EXEC_TIMEOUT_S", "MAX_FILE_BYTES", "MAX_LIST_ENTRIES", "MAX_OUTPUT_BYTES",
    "MAX_SCROLL_CLICKS", "MAX_TYPE_CHARS", "MAX_WAIT_MS", "NETWORK_ACTIONS", "NETWORK_MODES", "PAIRING_DIR_ENV", "PROTOCOL_VERSION",
    "PROJECTS_DIR", "PROJECTS_DIR_ENV", "PROJECTS_ENV", "ROUTES", "SCREEN_HEIGHT", "SCREEN_WIDTH", "SCREENSHOT_FORMATS", "SHELLS", "TOKEN_ENTROPY_BYTES",
    "TOKEN_ENV", "TOKEN_FILENAME", "TOKEN_PREFIX", "URL_ENV", "account_name", "error_body",
    "project_folder", "project_folder_of",
    "route_path",
    # `P20-06`, added
    "DEFAULT_GATE_PAIRING_DIR", "GATE_AGENT_NAME", "GATE_PAIRING_DIR_ENV", "GATE_PORT",
    "GATE_ROUTES", "GATE_SELF_TESTS", "GATE_URL_ENV", "INTERNET_EXCLUDED_V4",
    "INTERNET_EXCLUDED_V6", "NETWORK_ENFORCEMENT",
    # `B1733`, added.
    "STARTING_POINT_ACTIONS", "STARTING_POINT_SCOPES",
    # Restart (2026-11-16), added.
    "RESTART_KINDS",
    # Power (2026-12-25), added.
    "MAX_POWER_WINDOWS", "POWER_ACTIONS", "POWER_STATES", "POWER_WAIT_S",
    # Placement (2026-11-17), added.
    "DEFAULT_PLACEMENT", "MAX_PLACEMENT_PEOPLE", "PLACEMENTS", "SHARED_MACHINE",
    # `B1747`, added.
    "DEFAULT_SYSTEM", "SYSTEMS", "SYSTEM_NAMES", "SYSTEM_PORTS", "system_pairing_dir",
    "system_pairing_dir_env", "system_url_env",
    # `B1751`, added.
    "PHONE_ACTIONS", "PHONE_BUTTONS", "PHONE_DEFAULT_DEVICE", "PHONE_DEVICES", "PHONE_EDITIONS",
    "PHONE_ISOLATION_REQUIRED",
    "PHONE_LOOK_ACTIONS", "PHONE_MODES", "PHONE_POSTURES", "PHONE_SCREEN_MAX", "PHONE_STATES",
    "phone_screen_size",
    # `code-ide` P1, added.
    "PROC_KINDS", "PROC_MAX_ARGV", "PROC_MAX_COLS", "PROC_MAX_PER_ACCOUNT", "PROC_MAX_ROWS",
    "PROC_MAX_WAIT_MS", "PROC_RING_BYTES", "PROC_STREAMS", "SEARCH_ACTIONS", "SEARCH_CASES",
    "SEARCH_MAX_FILES", "SEARCH_MAX_RESULTS", "SEARCH_TIMEOUT_S", "WATCH_KINDS",
    "WATCH_MAX_DIRS", "WATCH_MAX_EVENTS", "WATCH_MAX_PER_ACCOUNT",
    # Own images (2026-12-10), added.
    "OWN_IMAGE_FIELDS", "OWN_IMAGE_FORMATS", "OWN_IMAGE_ID_RE", "OWN_IMAGE_MAX_BYTES",
    "OWN_IMAGE_NAME_MAX", "OWN_IMAGE_ONLY_SCREEN", "OWN_IMAGE_SCRATCH_GIB",
    "OWN_IMAGE_SCREEN_WHY",
]
