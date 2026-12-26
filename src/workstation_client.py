# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon's side of the workstation — `P20-02`, `D-2026-09-30-03`.

The workstation is a separate machine (a container beside Pantheon, a VM, or
any host running `workstation/agentd.py`), and this module is the only thing in
Pantheon that talks to it. It imports the protocol rather than restating it
(`Law 7`): a route, a field bound or an error code exists once, in
`workstation/protocol.py`, and the daemon reads the same file.

**WHERE IT IS, AND THE TOKEN, WITHOUT ANYONE TYPING EITHER.** The admin setting
wins; otherwise the environment the compose overlay sets
(`PANTHEON_WORKSTATION_URL`); otherwise nothing, and the workstation is off. The
token: the setting, then `PANTHEON_WORKSTATION_TOKEN`, then the file the daemon
wrote into the pairing volume the two services share. Switching the overlay on
is the consent; nothing ships pointing anywhere (`D-2026-08-31-01`).

**WHY THE URL IS NOT PUT THROUGH THE SSRF VALIDATORS.** They guard addresses
that arrive from content. This one is an admin's setting, and every request's
path comes from `protocol.ROUTES` — the same argument `src/netagent_client.py`
makes: there is no parameter through which a model can name where a request
goes. Calls go through `src.paced_http` / the outbound limiter like every other
(a local host is paced at zero, so it costs nothing).

**NEVER RAISES ANYTHING BUT `WorkstationError`,** whose `message` is a sentence
for a person — the tool layer puts it in the card as it stands.

**A WORKSTATION ON ANOTHER MACHINE (`P20-07`).** The token is a bearer secret,
and this is the side that decides whether to send it, so the rule
`workstation/protocol.py` states above `TLS_PIN_ENV` is enforced here, before a
byte goes out: `http://` only to an address that is not globally routable (a
name only when every address it resolves to is one), and `https://` verified
— by the system's trust store, or by the certificate's SHA-256 fingerprint
when one is pinned — in Settings → Workstation or by
`PANTHEON_WORKSTATION_CERT_SHA256` (`resolve_pin`, `B980`) — compared on the handshake
and so before the request carrying the token is written. A redirect is not
followed: a workstation never sends one, and following it is how a request
with the token in it ends up somewhere nobody configured.

**A PROXY IN THE ENVIRONMENT (`B982`).** httpx honours `HTTPS_PROXY` and
reads `NO_PROXY`'s names, not its ranges; a workstation whose address — or,
for a name, every address it resolves to — is in a range `NO_PROXY` names goes
direct, through `src.paced_http.direct_mounts`, the one place that reads them.

**A backend that starts machines.** The VM backend boots a person's machine
on first use (`workstation/vm.py`); its `health` says `backend: "vm"`, and a
client that has heard that waits `protocol.MACHINE_START_S` longer on that
person's routes before calling the workstation down. Every other backend gets
the bounds it always had, so a hung container is still reported in seconds.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import ssl
import threading
import weakref
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union
from urllib.parse import urlencode, urlsplit, urlunsplit

from workstation import protocol as P

logger = logging.getLogger(__name__)

URL_ENV = P.URL_ENV
_TIMEOUT = 30.0
# `P23-07` (`PERF-M-10`): how long a call waits for the CONNECTION, apart from
# the answer. One 30 s timeout covered both, so a workstation on an address
# that drops packets was reported down after 30 s (`health`), 15 s
# (`status`), 35 s (`screen`) — measured on `32df791` against 10.255.255.1. A
# workstation is on this machine or this network: an open port answers a
# connect in milliseconds, so three seconds of silence is "not there". The
# answer itself keeps the call's own timeout (an exec, a VM starting up).
_CONNECT_S = 3.0
# `B2762`: and one short second try. The three seconds run on this process's own
# clock, so a Pantheon that was held up itself (a busy host, a long collection)
# called a workstation that had answered "not there". A connection that was
# never made has carried nothing, so asking again repeats nothing, and a
# workstation that is there answers it in milliseconds.
_CONNECT_AGAIN_S = 1.0
# An exec's answer can take as long as the command; the daemon enforces the
# command's own timeout and this only has to outlast it.
_EXEC_GRACE_S = 15.0

account_for = P.account_name


def _timeouts(total: float, connect: Optional[float] = None):
    """`P23-07`: `total` for the answer, at most `connect` (`_CONNECT_S`) for the connection."""
    import httpx
    return httpx.Timeout(total, connect=min(_CONNECT_S if connect is None else connect, total))


async def _connected(send: Callable[[Any], Awaitable[Any]], total: float) -> Any:
    """`send(timeouts)`, once more when the connection was not made in time."""
    import httpx
    try:
        return await send(_timeouts(total))
    except httpx.ConnectTimeout:
        return await send(_timeouts(total, _CONNECT_AGAIN_S))


# ── `code-ide` P25 (`B2439`): one kept connection pool per workstation ─────────
#
# Every call built its own `httpx.AsyncClient` and closed it after. Building one
# loads the CA store into a TLS context (and again for each proxy the
# environment names), whether or not the request is TLS: measured at ~29 ms a
# client on the test machine, spent on the event loop, before a fresh TCP (and,
# to a workstation on https, TLS) connection to the daemon. Opening one folder
# in the Code page's file tree is two calls, a project switch a dozen, and a
# tree refresh two per open folder, so each click paid that tax several times
# over and every other request waited behind it. `B1608` fixed the same thing
# for the sync model lookups; this is its async twin for the workstation.
#
# A client is bound to the event loop it was first used on, so the pool is
# keyed by the running loop as well as by the workstation's address, its TLS
# verification and its proxy mounts. An entry whose loop has closed is dropped
# (its connections went with the loop). The timeout is given per request.

_SHARED: Dict[Tuple[Any, ...], Tuple[Any, Any]] = {}
_SHARED_LOCK = threading.Lock()
#: How long an idle connection to the daemon is kept for the next call.
KEEPALIVE_S = 30.0


def _shared_http(base: str, verify_key: Any, verify: Any, mounts: Dict[str, None]):
    """The kept `httpx.AsyncClient` for this workstation on the running loop."""
    import httpx
    loop = asyncio.get_running_loop()
    key = (id(loop), base, verify_key, tuple(sorted(mounts or {})))
    with _SHARED_LOCK:
        hit = _SHARED.get(key)
        if hit is not None and hit[0]() is loop and not hit[1].is_closed:
            return hit[1]
        for k, (ref, _client) in list(_SHARED.items()):
            gone = ref()
            if gone is None or gone.is_closed():
                _SHARED.pop(k, None)
        client = httpx.AsyncClient(timeout=_timeouts(_TIMEOUT), verify=verify, follow_redirects=False,
                                   mounts=mounts or None,  # `B982`
                                   # No cap on connections at once: a streamed command
                                   # holds one for as long as it runs, and a cap would
                                   # leave a folder waiting behind a long build.
                                   limits=httpx.Limits(max_connections=None, max_keepalive_connections=16,
                                                       keepalive_expiry=KEEPALIVE_S))
        _SHARED[key] = (weakref.ref(loop), client)
        return client


async def close_shared() -> None:
    """Close the kept clients made on the running loop (a test's teardown, or
    the app's shutdown)."""
    loop = asyncio.get_running_loop()
    with _SHARED_LOCK:
        mine = [(k, c) for k, (ref, c) in _SHARED.items() if ref() is loop]
        for k, _c in mine:
            _SHARED.pop(k, None)
    for _k, client in mine:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 — closing a client that is gone
            pass


class WorkstationError(Exception):
    """What went wrong, as a protocol code and a sentence for a person."""

    def __init__(self, code: str, message: str, status: int = 0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_result(self) -> Dict[str, Any]:
        """The shape a tool handler returns, so a refusal reads like any other
        failed tool call."""
        return {"error": self.message, "exit_code": 1, "workstation_error": self.code}


class WorkstationUnreachable(WorkstationError):
    """`B978`: nothing answered at the workstation's address at all — not a
    refusal, not something else answering, not a certificate. Still the code
    `unavailable` (a subclass, so every `except WorkstationError` is as it
    was); the type lets `workstation_access.sync_config` ask whether the
    network gate in front of it is up, which is the one case it can say more."""


def _setting(key: str, default: Any = "") -> Any:
    try:
        from src.settings import get_setting
        return get_setting(key, default)
    except Exception:  # noqa: BLE001 — unreadable settings are "not configured"
        return default


def parse_base(raw: str) -> Optional[str]:
    """An origin (`scheme://host[:port]`) out of a string, or None. Rebuilt from
    its parts, so a value carrying a path, a query or credentials cannot
    survive by looking like a base URL (`src/netagent_client.parse_agent_base`)."""
    raw = str(raw or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username or parts.password:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


# Where a value came from, as the Settings panel says it (`P20-02`). One word
# per layer, in the order the layers are consulted; `none` means no layer
# answered. An enum rather than a pair of booleans (`Law 10`).
SOURCE_SETTING = "setting"
SOURCE_ENVIRONMENT = "environment"
SOURCE_PAIRING = "pairing"
SOURCE_NONE = "none"


# ── which local backend (`B1478`, `D-2026-10-25-04` §3–4) ─────────────────────

_VM_ACCEL_TTL_S = 60.0
_vm_accel_cache: Dict[str, Any] = {"at": 0.0, "accel": None}


def vm_configured() -> bool:
    """Whether this install has the VM backend beside the container
    (`docker/workstation-both.yml` sets its address on Pantheon)."""
    return bool(parse_base(os.environ.get(P.VM_URL_ENV, "")))


def _vm_token() -> str:
    try:
        return (Path(os.environ.get(P.VM_PAIRING_DIR_ENV) or "/workstation-vm-pairing")
                / P.TOKEN_FILENAME).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def vm_accel() -> Optional[str]:
    """The VM backend's acceleration, `kvm` or `tcg`, from its own health —
    or None when it is not configured or does not answer. Cached for a minute:
    `auto` asks it on the way to every call."""
    import time as _time
    if not vm_configured():
        return None
    now = _time.monotonic()
    if now - _vm_accel_cache["at"] < _VM_ACCEL_TTL_S:
        return _vm_accel_cache["accel"]
    accel = None
    try:
        import httpx
        base = parse_base(os.environ.get(P.VM_URL_ENV, ""))
        token = _vm_token()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with httpx.Client(timeout=_timeouts(5.0), trust_env=False) as c:
            body = c.get(f"{base}/v1/health", headers=headers).json()
        accel = ((body or {}).get("machine") or {}).get("accel")
        accel = accel if accel in P.ACCELS else None
    except Exception:  # noqa: BLE001 — "did not answer" is the None answer
        accel = None
    _vm_accel_cache.update(at=now, accel=accel)
    return accel


def forget_vm_accel() -> None:
    """Ask the VM backend again next time — after a switch, its answer moves."""
    _vm_accel_cache.update(at=0.0, accel=None)


def backend_choice() -> str:
    """The admin's choice: a backend, or `auto` (the shipped default)."""
    value = _setting("workstation_backend", "auto")
    return value if value in P.BACKEND_CHOICES else "auto"


def effective_backend() -> str:
    """The local backend Pantheon talks to. `auto` (`D-2026-10-25-04` §4): the
    VM where this install has one and it runs on KVM — a machine per person,
    root included, with no overlaps — else the container."""
    choice = backend_choice()
    if choice != "auto":
        return choice
    if not vm_configured():
        return "container"
    # The owner (2026-10-31): the workstation is *a proper VM* — and, on a
    # Docker with no KVM, *"Local test doesn't populate a VM at all"*: an
    # emulated machine takes the better part of an hour to make its image.
    # Pantheon's own stack ships both, so `auto` is the VM where it runs on KVM
    # and the container (seconds to start) where it cannot, or has not said
    # yet. An install with the VM host alone uses it whatever it runs on.
    if not parse_base(os.environ.get(URL_ENV, "")):
        return "vm"
    return "vm" if vm_accel() == "kvm" else "container"


# ── which system (`B1747`) ─────────────────────────────────────────────────────

def system_pairing_token_path(system: str) -> Path:
    return (Path(os.environ.get(P.system_pairing_dir_env(system)) or P.system_pairing_dir(system))
            / P.TOKEN_FILENAME)


def system_runs(system: str) -> bool:
    """Whether the stack runs `system`'s workstation: its address is in
    Pantheon's environment (the compose files set all of them) AND its daemon
    has written a pairing token — which it does when it first starts, so a
    profile nobody switched on is not offered. Ubuntu is the workstation
    `resolve_base` has always meant, and is there whenever any is."""
    if system == P.DEFAULT_SYSTEM:
        return stack_provides() or bool(parse_base(str(_setting("workstation_url", "") or "")))
    if system not in P.SYSTEMS or not parse_base(os.environ.get(P.system_url_env(system), "")):
        return False
    try:
        return bool(system_pairing_token_path(system).read_text(encoding="utf-8").strip())
    except OSError:
        return False


def systems_offered() -> List[str]:
    """The systems a person may pick, in `protocol.SYSTEMS`' order. An
    address an admin typed (another machine) is one machine: then only it."""
    if parse_base(str(_setting("workstation_url", "") or "")):
        return [P.DEFAULT_SYSTEM]
    return [s for s in P.SYSTEMS if system_runs(s)]


def system_in_use(chosen: Optional[str]) -> str:
    """The system a person who chose `chosen` gets: theirs when the stack runs
    it, Ubuntu otherwise — never an address nothing answers at."""
    if chosen in P.SYSTEMS and chosen != P.DEFAULT_SYSTEM and chosen in systems_offered():
        return chosen
    return P.DEFAULT_SYSTEM


def resolve_base(system: Optional[str] = None) -> tuple[Optional[str], str]:
    """`(origin, source)`: the address in effect and the layer it came from.

    `P20-02`. The order lives here and only here — `configured_base` is this
    function's first half — so the panel's "where it came from" and the address
    the client actually calls cannot disagree (`Law 7`). A stored value that
    does not parse falls through to the environment rather than winning; the
    settings route refuses one at the moment it is typed, so that only happens
    to a hand-edited file.

    `B1478`: with both local backends configured, the environment layer is the
    one the effective backend names — the VM's address for `vm`, the
    container's otherwise. A stored address (another machine) still wins.

    `B1747`: `system` is the one a person picked (`system_in_use`); a system
    other than Ubuntu is its own container's address, whatever the backend."""
    stored = parse_base(str(_setting("workstation_url", "") or ""))
    if stored:
        return stored, SOURCE_SETTING
    if system and system != P.DEFAULT_SYSTEM:
        env = parse_base(os.environ.get(P.system_url_env(system), ""))
        return (env, SOURCE_ENVIRONMENT) if env else (None, SOURCE_NONE)
    if vm_configured() and effective_backend() == "vm":
        return parse_base(os.environ.get(P.VM_URL_ENV, "")), SOURCE_ENVIRONMENT
    env = parse_base(os.environ.get(URL_ENV, ""))
    if env:
        return env, SOURCE_ENVIRONMENT
    return None, SOURCE_NONE


def configured_base(system: Optional[str] = None) -> Optional[str]:
    return resolve_base(system)[0]


def pairing_token_path(system: Optional[str] = None) -> Path:
    """The pairing token of the daemon `resolve_base` names: the VM backend's
    own folder when that is the one in use (`B1478`), or the picked system's
    (`B1747`)."""
    if system and system != P.DEFAULT_SYSTEM \
            and not parse_base(str(_setting("workstation_url", "") or "")):
        return system_pairing_token_path(system)
    if vm_configured() and effective_backend() == "vm" \
            and not parse_base(str(_setting("workstation_url", "") or "")):
        return Path(os.environ.get(P.VM_PAIRING_DIR_ENV) or "/workstation-vm-pairing") / P.TOKEN_FILENAME
    return Path(os.environ.get(P.PAIRING_DIR_ENV) or P.DEFAULT_PAIRING_DIR) / P.TOKEN_FILENAME


def resolve_token(system: Optional[str] = None) -> tuple[str, str]:
    """`(token, source)`. The value never leaves the server: the panel is told
    the source and whether there is one, and nothing else (`P20-02`).
    `B1747`: another system's daemon has its own token, in its own pairing
    volume — the setting and the environment are Ubuntu's (or a remote's)."""
    other = bool(system and system != P.DEFAULT_SYSTEM
                 and not parse_base(str(_setting("workstation_url", "") or "")))
    token = "" if other else str(_setting("workstation_token", "") or "").strip()
    if token:
        return token, SOURCE_SETTING
    token = "" if other else (os.environ.get(P.TOKEN_ENV) or "").strip()
    if token:
        return token, SOURCE_ENVIRONMENT
    try:
        token = pairing_token_path(system).read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if token:
        return token, SOURCE_PAIRING
    return "", SOURCE_NONE


def configured_token(system: Optional[str] = None) -> str:
    return resolve_token(system)[0]


def enabled_choice() -> Optional[bool]:
    """The admin's own answer, or None when nobody has answered (`B1720`)."""
    value = _setting("workstation_enabled", None)
    return value if isinstance(value, bool) else None


def stack_provides() -> bool:
    """Whether the stack Pantheon was started in runs a workstation beside it:
    the compose files set its address in Pantheon's environment
    (`docker-compose.yml`, the GPU files, `docker/workstation-remote.yml`)."""
    return bool(parse_base(os.environ.get(URL_ENV, ""))
                or parse_base(os.environ.get(P.VM_URL_ENV, "")))


def enabled() -> bool:
    """The admin's switch, and — until an admin answers it — whether the stack
    runs a workstation (`B1720`, `D-2026-10-31-03`).

    It was off until an admin turned it on, which made sense while the
    workstation was an overlay someone had to choose. Since `9687cdf` it is in
    the default stack, so the off default meant a fresh install ran a
    workstation its agent could not use until someone found the switch. An
    admin's explicit on or off always wins; an install with no workstation
    address in its environment is off exactly as before (`Law 1`)."""
    choice = enabled_choice()
    if choice is not None:
        return choice
    return stack_provides()


def from_settings(system: Optional[str] = None) -> Optional["WorkstationClient"]:
    """The configured client, or None when the workstation is off or has no
    address. A missing token is not None — it is a client whose calls say
    what is missing, because "off" and "misconfigured" are different answers.
    `B1747`: `system` is the one the person uses (`system_in_use`)."""
    if not enabled():
        return None
    base, _ = resolve_base(system)
    if not base:
        return None
    # A desktop is never an Android endpoint, whatever its backend: a phone is
    # its own VM beside the desktop, on the Android VM service
    # (`src/phone_runtime.py`), never a VM nested inside the desktop's. Nested,
    # it stalled before its display under Docker Desktop (2026-11-16), and it
    # would have tied the phone to whichever system the desktop runs.
    return WorkstationClient(base, configured_token(system), android_vm_endpoint=False)


ProgressCb = Callable[[str, str], Union[None, Awaitable[None]]]


# ── the wire, for a workstation on another machine (`P20-07`) ────────────────

def normalise_pin(raw: str) -> Optional[str]:
    """A SHA-256 fingerprint as 64 lowercase hex digits, from what `openssl
    x509 -fingerprint -sha256` prints (`sha256 Fingerprint=AB:CD:…`), a bare hex
    string, or either with spaces — or None when it is not one."""
    text = str(raw or "").strip().lower()
    if "=" in text:
        text = text.rsplit("=", 1)[1]
    text = text.replace(":", "").replace(" ", "")
    if len(text) != 64 or any(c not in "0123456789abcdef" for c in text):
        return None
    return text


def resolve_pin() -> tuple[Optional[str], str, str]:
    """`(pin, source, raw)` — `B980`. The setting (`workstation_tls_pin`,
    Settings → Workstation), then `PANTHEON_WORKSTATION_CERT_SHA256`, then
    nothing (the trust store). The order lives here only, like the address's
    and the token's (`Law 7`). A layer that holds something that is not a
    fingerprint still answers — `pin` None, `raw` what it holds — so the
    client refuses with a sentence rather than falling through to a weaker
    check."""
    raw = str(_setting("workstation_tls_pin", "") or "").strip()
    if raw:
        return normalise_pin(raw), SOURCE_SETTING, raw
    raw = (os.environ.get(P.TLS_PIN_ENV) or "").strip()
    if raw:
        return normalise_pin(raw), SOURCE_ENVIRONMENT, raw
    return None, SOURCE_NONE, ""


def configured_pin() -> tuple[Optional[str], bool]:
    """`(pin, set)`: the pinned fingerprint, and whether one was set at all —
    so a value that is not a fingerprint is refused with a sentence rather
    than quietly falling back to the trust store. `resolve_pin`'s first half."""
    pin, _source, raw = resolve_pin()
    return pin, bool(raw)


def display_pin(pin: Optional[str]) -> str:
    """A fingerprint the way `workstation/install.py` and `openssl` print it —
    `AB:CD:…` — or "" (`B980`)."""
    pin = normalise_pin(pin or "")
    return ":".join(pin[i:i + 2] for i in range(0, 64, 2)).upper() if pin else ""


# Where a pin was set, as a sentence's words (`B980`).
_PIN_WHERE = {SOURCE_SETTING: "the fingerprint set in Settings → Workstation",
              SOURCE_ENVIRONMENT: P.TLS_PIN_ENV}


def cert_fingerprint(der: bytes) -> str:
    return hashlib.sha256(der or b"").hexdigest()


class CertificatePinMismatch(ssl.SSLCertVerificationError):
    """The workstation presented a certificate other than the pinned one."""

    def __init__(self, got: str):
        super().__init__(f"certificate sha256 {got} is not the pinned one")
        self.got = got


def _pinned_context(pin: str) -> ssl.SSLContext:
    """A client context that trusts exactly one certificate: the one whose
    SHA-256 is `pin`. The chain and the name are not consulted — an exact
    certificate is a stronger statement than either, which is SSH's host-key
    model — and the comparison runs inside the handshake (`do_handshake`, the
    method every TLS stack calls until it completes), so a certificate that
    does not match fails the connection before the request is written."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = P.TLS_MINIMUM   # `B2628`: the post-quantum key exchange's version
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def _check(obj) -> None:
        got = cert_fingerprint(obj.getpeercert(binary_form=True) or b"")
        if not hmac.compare_digest(got, pin):
            raise CertificatePinMismatch(got)

    class _PinnedObject(ssl.SSLObject):
        def do_handshake(self):
            super().do_handshake()
            _check(self)

    class _PinnedSocket(ssl.SSLSocket):
        def do_handshake(self, block=False):
            super().do_handshake(block)
            _check(self)

    ctx.sslobject_class = _PinnedObject
    ctx.sslsocket_class = _PinnedSocket
    return ctx


def _not_global(host: str) -> Optional[bool]:
    """True/False for an IP literal, None for a name."""
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    # `is_global`, not `is_private`: a tailnet's 100.64.0.0/10 is neither
    # private nor global, and `check-destinations.py` learnt that once already.
    return not ip.is_global


class WorkstationClient:
    """One workstation, one token. Every method is one route in `ROUTES`."""

    def __init__(self, base: str, token: str, *, timeout: float = _TIMEOUT,
                 android_vm_endpoint: bool = False, tls_pin_override: Optional[str] = None):
        parsed = parse_base(base)
        if not parsed:
            raise WorkstationError("bad_request", f"{base!r} is not a workstation address.")
        self.base = parsed
        self.token = token or ""
        self.timeout = timeout
        self.android_vm_endpoint = android_vm_endpoint is True
        self._tls_pin_override = tls_pin_override
        # `P20-07`: learnt from this workstation's own `health`.
        self._starts_machines = False
        # `B1661`: which run of the daemon answered `health` — None until it
        # is asked, "" from a daemon older than the field.
        self.daemon_run: Optional[str] = None
        self._verify: Any = None
        self._verify_key: Any = True   # `B2439`: what the kept pool is keyed by
        self._pin_source = SOURCE_NONE  # `B980`: where the pin in force came from
        # `B982`: httpx `mounts` that keep this workstation off an environment
        # proxy when `NO_PROXY` names its address by range (`paced_http.
        # direct_mounts`), worked out with `_verify`, once.
        self._mounts: Dict[str, None] = {}

    # -- the wire (`P20-07`) ----------------------------------------------------

    async def _wire(self) -> Any:
        """What httpx is given as `verify`, once the address has passed the
        rule in the module docstring; a `WorkstationError` when it has not."""
        if self._verify is not None:
            return self._verify
        parts = urlsplit(self.base)
        host = parts.hostname or ""
        if parts.scheme == "https":
            pin, source, raw = resolve_pin() if self._tls_pin_override is None else (
                normalise_pin(self._tls_pin_override), SOURCE_ENVIRONMENT, self._tls_pin_override)  # Endpoint-specific pins never borrow the desktop pin.
            self._pin_source = source
            if raw and pin is None:
                where = ("The certificate fingerprint in Settings → Workstation"
                         if source == SOURCE_SETTING else P.TLS_PIN_ENV)
                raise WorkstationError(
                    "bad_request",
                    f"{where} is not a SHA-256 fingerprint. It is the line "
                    "workstation/install.py printed, such as AB:CD:…:EF (64 hex digits).")
            self._mounts = await self._direct(host, parts.port or 443)  # `B982`
            self._verify_key = ("pin", pin) if pin else True   # `B2439`
            self._verify = _pinned_context(pin) if pin else True
            return self._verify
        verdict = _not_global(host)
        addresses: Any = None
        if verdict is None:
            try:
                infos = await asyncio.get_running_loop().getaddrinfo(
                    host, parts.port or 80, type=0, proto=0)
            except OSError as e:
                raise WorkstationUnreachable(
                    "unavailable", f"The workstation at {self.base} did not answer. "
                                   "Is it running?") from e
            addresses = {info[4][0] for info in infos}
            verdict = bool(addresses) and all(_not_global(a) for a in addresses)
        if not verdict:
            raise WorkstationError(
                "bad_request",
                f"Pantheon will not send the workstation's token to {host} over plain http: it is "
                "a public address, and anyone on the way could read the token and drive the "
                f"workstation. Use https:// (workstation/install.py sets it up and prints the "
                f"{P.TLS_PIN_ENV} line), or reach it over a private network or VPN.")
        self._mounts = await self._direct(host, parts.port or 80, addresses)  # `B982`
        self._verify = True
        return self._verify

    async def _direct(self, host: str, port: int, addresses: Any = None) -> Dict[str, None]:
        """`B982`. `paced_http.direct_mounts` for this workstation: a name is
        looked up only when `NO_PROXY` has a range to look it up for (and the
        plain-http rule above has usually looked already); a lookup that fails
        leaves the environment to decide, as it always did."""
        from src import paced_http
        if not paced_http.no_proxy_ranges():
            return {}
        if addresses is None and _not_global(host) is None:
            try:
                infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=0, proto=0)
                addresses = {info[4][0] for info in infos}
            except OSError:
                addresses = ()
        return paced_http.direct_mounts(self.base, addresses=addresses or ())

    def _http(self, verify: Any):
        """`B2439`: the kept client for this workstation, not a new one a call."""
        return _shared_http(self.base, self._verify_key, verify, self._mounts)  # `B982`

    def _unreachable(self, e: BaseException) -> WorkstationError:
        """The sentence for a request that never got an answer — and for a
        certificate, which one it was and what to do."""
        # `P23-07` (`PERF-U-7`): the sentence a person reads, without the
        # exception's class name; `_call` logs that at INFO for whoever needs it.
        return self._certificate_refused(e) or WorkstationUnreachable(
            "unavailable",
            f"The workstation at {self.base} did not answer. Is it running?")

    def _certificate_refused(self, e: BaseException) -> Optional[WorkstationError]:
        """The sentence when the connection failed on the certificate, found
        anywhere in the chain httpx and its transport wrap it in; else None."""
        seen, cause = set(), e
        while cause is not None and id(cause) not in seen:
            seen.add(id(cause))
            if isinstance(cause, CertificatePinMismatch):
                where = _PIN_WHERE.get(self._pin_source, P.TLS_PIN_ENV)
                return WorkstationError(
                    "unavailable",
                    f"The workstation at {self.base} presented a certificate (sha256 "
                    f"{cause.got}) that is not the one {where} names, so Pantheon sent "
                    "nothing. If the workstation was reinstalled, use the fingerprint its "
                    "installer printed; if it was not, something else is answering there.")
            if isinstance(cause, ssl.SSLCertVerificationError):
                return WorkstationError(
                    "unavailable",
                    f"The workstation at {self.base} presented a certificate Pantheon cannot "
                    f"verify ({getattr(cause, 'verify_message', None) or cause}), so it sent "
                    f"nothing. For the certificate workstation/install.py made, paste the "
                    f"fingerprint it printed into Settings → Workstation (or set "
                    f"{P.TLS_PIN_ENV}).")
            cause = cause.__cause__ or cause.__context__
        return None

    def _grace(self, name: str, account: Optional[str]) -> float:
        if account and name != "account" and self._starts_machines:
            return P.MACHINE_START_S
        return 0.0

    # -- plumbing ---------------------------------------------------------------

    def _image_url(self, name: str, image: Optional[str] = None,
                   query: Optional[Dict] = None):
        """`_url` for the own-image routes, whose path names an image, not an
        account (`P.route_path` refuses an id that is not one)."""
        method, path = P.route_path(name, image=image)
        url = f"{self.base}{path}"
        if query:
            url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        return method, url

    def _url(self, name: str, account: Optional[str] = None, query: Optional[Dict] = None):
        method, path = P.route_path(name, account)
        url = f"{self.base}{path}"
        if query:
            url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        return method, url

    def _headers(self) -> Dict[str, str]:
        if not self.token:
            raise WorkstationError(
                "unauthorized",
                "Pantheon has no token for the workstation. It is read from the pairing volume the "
                "workstation shares with Pantheon, or set in Settings → Workstation.")
        return {"Authorization": f"Bearer {self.token}"}

    @staticmethod
    def _error_from(response) -> WorkstationError:
        status = getattr(response, "status_code", 0)
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            body = {}
        code = body.get("error") if isinstance(body, dict) else None
        message = body.get("message") if isinstance(body, dict) else None
        if status == 401:
            return WorkstationError(
                "unauthorized",
                "The workstation refused Pantheon's token. If it was set by hand, it must match "
                "the workstation's PANTHEON_WORKSTATION_TOKEN.", status)
        if code in P.ERRORS and message:
            return WorkstationError(code, str(message), status)
        return WorkstationError("internal", f"The workstation answered {status}.", status)

    async def _call(self, name: str, account: Optional[str] = None, body: Optional[Dict] = None,
                    *, query: Optional[Dict] = None, timeout: Optional[float] = None,
                    allow_304: bool = False, image: Optional[str] = None) -> Optional[Dict]:
        method, url = (self._image_url(name, image, query) if name in _OWN_IMAGE_ROUTES
                       else self._url(name, account, query))
        headers = self._headers() if name != "health" else (
            {"Authorization": f"Bearer {self.token}"} if self.token else {})
        verify = await self._wire()  # `P20-07`: before the token goes anywhere
        wait = (timeout or self.timeout) + self._grace(name, account)
        try:
            from src import paced_http
            kwargs: Dict[str, Any] = {"headers": headers, "authenticated": True}
            if method == "POST":
                kwargs["json"] = body or {}
            http = self._http(verify)   # `B2439`
            response = await _connected(lambda t: paced_http.request(
                method, url, client=http, request_timeout=t, **kwargs), wait)
        except WorkstationError:
            raise
        except Exception as e:  # noqa: BLE001
            logger.info("workstation unreachable at %s: %s", self.base, type(e).__name__)
            raise self._unreachable(e) from e
        if allow_304 and response.status_code == 304:
            return None
        if response.status_code != 200:
            raise self._error_from(response)
        try:
            payload = response.json()
        except Exception as e:  # noqa: BLE001
            raise WorkstationError("internal", "The workstation answered with something that is "
                                               "not JSON.") from e
        if not isinstance(payload, dict):
            raise WorkstationError("internal", "The workstation's answer was not an object.")
        return payload

    # -- the routes -------------------------------------------------------------

    async def health(self) -> Dict:
        payload = await self._call("health")
        if payload.get("agent") != P.AGENT_NAME:
            # Something answered on that port, and it is not a workstation.
            raise WorkstationError(
                "unavailable", f"Something answered at {self.base}, but it is not a Pantheon "
                               "workstation.")
        if payload.get("protocol") != P.PROTOCOL_VERSION:
            raise WorkstationError(
                "unavailable", f"The workstation speaks protocol {payload.get('protocol')}; this "
                               f"Pantheon speaks {P.PROTOCOL_VERSION}. Update the older one.")
        self._starts_machines = payload.get("backend") == "vm"  # `P20-07`
        self.daemon_run = str(payload.get("run") or "")  # `B1661`
        return payload

    async def account(self, account: str) -> Dict:
        """`B959` (`P20-07`): `{"account", "exists", "home"}` — whether this
        person's home is there, without making it. A daemon older than the
        route answers `not_found` for the route itself; that comes back as
        `exists: None` — "cannot tell" — never as "does not exist".
        `B1684`: and `"projects_env"`, the folder its commands are given as
        `$PANTHEON_PROJECTS`, from a daemon that reports it."""
        try:
            return await self._call("account", account)
        except WorkstationError as e:
            if e.status == 404:
                return {"account": account, "exists": None, "home": None}
            raise

    async def config(self, **settings: Any) -> Dict:
        return await self._call("config", body=settings)

    async def ensure(self, account: str) -> Dict:
        return await self._call("ensure", account)

    async def reset(self, account: str) -> Dict:
        return await self._call("reset", account, timeout=120.0)

    async def restart(self, account: str) -> Dict:
        """`{"account", "restarted": "desktop"|"machine"}`: the account's own
        workstation started again, nothing erased (`protocol.ROUTES["restart"]`).
        A machine's clean power-off (up to 90 s, then QEMU is told to quit)
        and its desktop coming up are in the wait; its boot is the grace a VM
        backend's calls are given anyway (`_grace`)."""
        return await self._call("restart", account, timeout=240.0)

    async def power(self, account: str, action: str = "status", *, by: str = "agent") -> Dict:
        """`protocol.ROUTES["power"]`: whether the account's own VM is on and
        what is open in it, or it turned on, off or restarted. `status` starts
        nothing, so it gets no machine's boot in its wait. A daemon older than
        the route answers `not_found`."""
        if action not in P.POWER_ACTIONS:
            raise WorkstationError("bad_request", f"“{action}” is not one of {', '.join(P.POWER_ACTIONS)}.")
        return await self._call("power", account, {"action": action, "by": by},
                                timeout=_TIMEOUT if action == "status" else 240.0)

    async def starting_point(self, account: str, action: str = "status") -> Dict:
        """`B1733`. `{"account", "saved", "at", "scope"}`: the account's
        starting point — asked, saved or forgotten
        (`protocol.ROUTES["starting_point"]`). Saving a VM machine powers it
        off, copies its disk and starts it again, so it is given the time a
        boot takes. A daemon older than the route answers `not_found`."""
        if action not in P.STARTING_POINT_ACTIONS:
            raise WorkstationError(
                "bad_request", f"“{action}” is not one of {', '.join(P.STARTING_POINT_ACTIONS)}.")
        return await self._call("starting_point", account, {"action": action},
                                timeout=300.0 if action == "save" else 30.0 + _TIMEOUT)

    async def cpus(self, account: str, *count: Optional[int]) -> Dict:
        """`{"account", "cpus", "cpus_choice", "cpus_default", "cpus_max",
        "running_cpus"}`: the processors of the account's own VM machine —
        asked, or chosen when a count (None: the default) is given
        (`protocol.ROUTES["cpus"]`). A daemon older than the route answers
        `not_found`; one with no machines of its own, `bad_request`."""
        if len(count) > 1:
            raise TypeError("cpus() takes one count at most")
        return await self._call("cpus", account, {"cpus": count[0]} if count else {})

    async def control(self, account: str, holder: str) -> Dict:
        return await self._call("control", account, {"holder": holder})

    async def exec(self, account: str, command: str, *, shell: str = "bash",
                   cwd: Optional[str] = None, timeout_s: float = P.DEFAULT_EXEC_TIMEOUT_S,
                   env: Optional[Dict[str, str]] = None, stdin: Optional[str] = None,
                   on_output: Optional[ProgressCb] = None) -> Dict:
        """Run a command as `account`. With `on_output`, the output is streamed
        to it as `(kind, text)` while the command runs; the return value is the
        same either way."""
        body: Dict[str, Any] = {"command": command, "shell": shell, "timeout_s": timeout_s}
        if cwd:
            body["cwd"] = cwd
        if env:
            body["env"] = env
        if stdin is not None:
            body["stdin"] = stdin
        wait = min(float(timeout_s), P.MAX_EXEC_TIMEOUT_S) + _EXEC_GRACE_S
        if on_output is None:
            return await self._call("exec", account, body, timeout=wait)
        return await self._stream_exec(account, dict(body, stream=True), on_output, wait)

    async def _stream_exec(self, account: str, body: Dict, on_output: ProgressCb,
                           wait: float) -> Dict:
        import inspect

        from src.paced_http import _host, _observe
        from src.rate_limiter import outbound

        method, url = self._url("exec", account)
        host = _host(url)
        verify = await self._wire()  # `P20-07`
        wait += self._grace("exec", account)
        await outbound.acquire_async(host, authenticated=True)
        result: Optional[Dict] = None
        try:
            client = self._http(verify)   # `B2439`: the kept pool, as `_call`
            headers = self._headers()
            async with contextlib.aclosing(await _connected(lambda t: client.send(
                    client.build_request(method, url, json=body, headers=headers, timeout=t),
                    stream=True), wait)) as r:
                _observe(host, r)
                if r.status_code != 200:
                    await r.aread()
                    raise self._error_from(r)
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("type") == "exit":
                        result = {k: v for k, v in event.items() if k != "type"}
                        continue
                    out = on_output(str(event.get("type")), str(event.get("data") or ""))
                    if inspect.isawaitable(out):
                        await out
        except WorkstationError:
            raise
        except Exception as e:  # noqa: BLE001
            outbound.note_failure(host)
            refused = self._certificate_refused(e)
            if refused is not None:  # `P20-07`: it never connected, so nothing ran
                raise refused from e
            raise WorkstationError(
                "unavailable", f"The workstation at {self.base} stopped answering while the "
                               f"command ran ({type(e).__name__}).") from e
        if result is None:
            raise WorkstationError("internal", "The workstation ended the command without a result.")
        if result.get("error") in P.ERRORS and "stdout" not in result:
            raise WorkstationError(result["error"], str(result.get("message") or ""))
        return result

    async def read(self, account: str, path: str, *, offset: int = 0,
                   max_bytes: Optional[int] = None) -> Dict:
        """`{"path", "size", "data": bytes, "truncated"}`."""
        body: Dict[str, Any] = {"path": path, "offset": offset}
        if max_bytes is not None:
            body["max_bytes"] = max_bytes
        payload = await self._call("read", account, body, timeout=120.0)
        payload["data"] = base64.b64decode(payload.pop("data_b64", "") or "")
        return payload

    async def write(self, account: str, path: str, data: Union[bytes, str], *,
                    append: bool = False, make_dirs: bool = True) -> Dict:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        if len(raw) > P.MAX_FILE_BYTES:
            raise WorkstationError("too_large", f"A file is at most {P.MAX_FILE_BYTES:,} bytes.")
        return await self._call("write", account, {
            "path": path, "data_b64": base64.b64encode(raw).decode(),
            "append": bool(append), "make_dirs": bool(make_dirs)}, timeout=120.0)

    async def list(self, account: str, path: Optional[str] = None, *, recursive: bool = False,
                   max_entries: Optional[int] = None) -> Dict:
        body: Dict[str, Any] = {"recursive": bool(recursive)}
        if path:
            body["path"] = path
        if max_entries is not None:
            body["max_entries"] = max_entries
        return await self._call("list", account, body)

    # -- `code-ide` P1: the Code surface's processes, search and watch ---------

    async def proc(self, name: str, account: str, body: Optional[Dict] = None) -> Dict:
        """One of the process routes (`ROUTES["proc_open"]` and the five
        beside it), the body as the protocol says it. `proc_read` waits up to
        its own "wait_ms" for output, so the wait here is that much longer."""
        if name not in ("proc_open", "proc_read", "proc_write", "proc_resize", "proc_close",
                        "proc_list"):
            raise WorkstationError("bad_request", f"“{name}” is not a process route.")
        body = dict(body or {})
        try:
            wait = float(body.get("wait_ms") or 0) / 1000
        except (TypeError, ValueError):
            wait = 0.0
        return await self._call(name, account, body,
                                timeout=_TIMEOUT + min(max(wait, 0.0), P.PROC_MAX_WAIT_MS / 1000))

    async def search(self, account: str, body: Dict) -> Dict:
        """Find in files, or every file for quick open (`ROUTES["search"]`)."""
        return await self._call("search", account, dict(body),
                                timeout=P.SEARCH_TIMEOUT_S + _TIMEOUT)

    async def watch(self, account: str, body: Dict) -> Dict:
        """What changed under a folder since a number (`ROUTES["watch"]`)."""
        body = dict(body)
        try:
            wait = float(body.get("wait_ms") or 0) / 1000
        except (TypeError, ValueError):
            wait = 0.0
        return await self._call("watch", account, body,
                                timeout=_TIMEOUT + min(max(wait, 0.0), P.PROC_MAX_WAIT_MS / 1000))

    async def screenshot(self, account: str, *, fmt: str = "png",
                         if_none_match: Optional[str] = None) -> Optional[Dict]:
        """The screen, or None when `if_none_match` names the frame already held."""
        return await self._call("screenshot", account,
                                query={"format": fmt, "if_none_match": if_none_match},
                                allow_304=True)

    async def marks(self, account: str) -> Dict:
        """`G2` (`D-2026-11-01-04`). What on the screen can be clicked, from
        the desktop's accessibility tree (`ROUTES["marks"]`). A daemon older
        than the route raises `not_found`; one whose screen has no tree,
        `unavailable` — the caller reads the picture instead either way."""
        return await self._call("marks", account, timeout=30.0)

    async def input(self, account: str, action: str, *, holder: str = "agent",
                    screenshot_after: bool = False, **fields: Any) -> Dict:
        if action not in P.INPUT_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“{action}” is not one of {', '.join(P.INPUT_ACTIONS)}.")
        body = {"action": action, "holder": holder, "screenshot_after": bool(screenshot_after),
                **{k: v for k, v in fields.items() if v is not None}}
        return await self._call("input", account, body, timeout=P.MAX_WAIT_MS / 1000 + _TIMEOUT)

    async def browser(self, account: str, action: str, *, holder: str = "agent",
                      **fields: Any) -> Optional[Dict]:
        """`P25-05`. One action on the account's browser; a `frame` the caller
        already holds (`if_none_match`) answers None."""
        if action not in P.BROWSER_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“{action}” is not one of {', '.join(P.BROWSER_ACTIONS)}.")
        body = {"action": action, "holder": holder, **{k: v for k, v in fields.items() if v is not None}}
        # The first call starts the browser (up to half a minute), and a page
        # may take its own time to load on top.
        return await self._call("browser", account, body, timeout=120.0 + _TIMEOUT, allow_304=True)


    async def phone_choice(self, account: str, device: str, edition: str, *, holder: str, changing: bool = False) -> Dict:
        """Persist an independent host's desired profile without booting it."""
        if not self.android_vm_endpoint:
            raise WorkstationError("unavailable", "This endpoint is not an independent Android host.")
        return await self._call("phone_choice", account, {"device": device, "edition": edition, "holder": holder, "changing": changing}, timeout=90.0 + _TIMEOUT)

    async def phone(self, account: str, action: str, *, holder: str = "agent",
                    **fields: Any) -> Dict:
        """`B1751`. One action on the account's phone (`ROUTES["phone"]`). A
        daemon older than the phone answers `not_found`; that comes back as a
        phone that is not there, with a sentence, never as a failure."""
        if action not in P.PHONE_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“{action}” is not one of {', '.join(P.PHONE_ACTIONS)}.")
        body = {"action": action, "holder": holder, **{k: v for k, v in fields.items() if v is not None}}
        try:
            if action not in ("status", "stop", "preview"):
                status = await self._call("phone", account, {"action": "status", "holder": holder},
                                          timeout=90.0 + _TIMEOUT)
                if not (self.android_vm_endpoint and status.get("isolation") == "per_user_vm"):
                    if status.get("isolation") == "shared" and status.get("mode") == "mobile_view" and action in (
                            "button", "device", "edition", "posture", "rotate", "open_url", "input", "screenshot", "marks"):
                        # Preview controls cannot race a preview closing and
                        # turn legacy Power/device into an Android start.
                        if action == "button" and fields.get("button") == "power":
                            body = {"action": "stop", "holder": holder}
                        elif action == "device":
                            body = {**body, "action": "preview"}
                        # Edition saves the image preference and stops the
                        # old producer. It never starts Android or installs it.
                    elif not (action in ("device", "edition") and status.get("isolation") == "shared"
                              and status.get("mode") is None and status.get("state") in ("off", "unavailable")):
                        # Choosing a profile or SDK edition only saves the
                        # person's preference. It must remain possible before
                        # an Android VM is available; executing Android and
                        # exposing its screen still require the VM boundary.
                        raise WorkstationError("unavailable", P.PHONE_ISOLATION_REQUIRED)
            # A screenshot after an input waits for the screen to settle, and
            # stopping a phone saves it first.
            # `B2330`: an app's install takes longer (`phone.APP_TIMEOUT_S`).
            answer = await self._call("phone", account, body,
                                      timeout=(200.0 if action == "app" else 90.0) + _TIMEOUT)
            if (action in ("status", "start", "install", "stop", "device", "edition", "preview")
                    and not self._phone_boundary(answer)):
                return {**answer, "available": False, "state": "unavailable", "mode": None,
                        "can_start": False, "stream_ready": False, "why": P.PHONE_ISOLATION_REQUIRED}
            return answer
        except WorkstationError as e:
            if e.status == 404:
                raise WorkstationError(
                    "unavailable", "This workstation is older than the phone. Rebuild it: "
                                   "docker compose up -d --build.") from e
            raise

    def _phone_boundary(self, state: Dict) -> bool:
        # Missing metadata is an old/unverified daemon, including for a
        # preview whose producer might change between status and the stream.
        return ((self.android_vm_endpoint and state.get("isolation") == "per_user_vm") or
                (state.get("isolation") == "shared" and state.get("mode") == "mobile_view"))

    async def phone_screen(self, account: str) -> Dict:
        """`B1751`. `{"kind", "holder", "why"?}` for the phone's screen —
        `browser_screen`'s answer, for the phone."""
        try:
            status = await self.phone(account, "status")
            if not self._phone_boundary(status):
                return {"kind": None, "holder": None, "why": P.PHONE_ISOLATION_REQUIRED}
            return await self._call("phone_screen", account, timeout=60.0)
        except WorkstationError as e:
            if e.status == 404:
                return {"kind": None, "holder": None,
                        "why": "This workstation is older than the phone. Rebuild it: "
                               "docker compose up -d --build."}
            raise

    def phone_screen_stream(self, account: str, viewer: str):
        """`B1751`. The phone's screen, as `desktop_stream` gives the desktop."""
        return self.desktop_stream(account, viewer, route="phone_screen")

    async def names(self, account: str, names: Dict[str, str], pins: List[Dict[str, str]]) -> Dict:
        """`P27-04`. The account's whole set of mapped names and pinned
        certificates; answers what a command there is given."""
        return await self._call("names", account, {"map": names, "pins": pins}, timeout=60.0 + _TIMEOUT)

    async def network(self, account: str, action: str, **fields: Any) -> Dict:
        """`P16-20` / `D-2026-10-25-03`. The account's interfaces, or whether
        one host answers on one port (`workstation/netcheck.py`)."""
        if action not in P.NETWORK_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“{action}” is not one of {', '.join(P.NETWORK_ACTIONS)}.")
        body = {"action": action, **{k: v for k, v in fields.items() if v is not None}}
        return await self._call("network", account, body, timeout=30.0 + _TIMEOUT)


    # -- own images (the owner, 2026-12-10) ------------------------------------
    #
    # "Direct image upload, and the link. For admin controls, admin only.
    # Admins provide the image to the backend." The VM host keeps a library of
    # operating-system images an admin gave it; these three are its routes
    # (`protocol.ROUTES["own_images"]` and the two beside it). Every other
    # backend, and a VM host older than them, answers `not_found` for the
    # route itself, which is said as `OWN_IMAGES_NOT_HERE`.

    async def own_images(self) -> Dict:
        """`{"images": [OWN_IMAGE_FIELDS …], "max_bytes", "free_bytes"}`."""
        try:
            return await self._call("own_images")
        except WorkstationError as e:
            if e.status == 404:
                raise WorkstationError("not_found", OWN_IMAGES_NOT_HERE, 404) from e
            raise

    async def own_image_remove(self, image: str) -> Dict:
        """`{"removed", "people"}`: the image out of the library, and the
        accounts the host moved back to Pantheon's own desktop. A machine
        running it is powered off first, so this waits as long as that may."""
        if not isinstance(image, str) or not P.OWN_IMAGE_ID_RE.match(image):
            raise WorkstationError("bad_request", f"{image!r} is not an image id.")
        return await self._call("own_image_remove", image=image, timeout=150.0)

    async def own_image_add(self, source: Union[str, "os.PathLike[str]", Any], *, size: int,
                            name: str, sha256: Optional[str] = None,
                            timeout: Optional[float] = None,
                            on_sent: Optional[Callable[[int], None]] = None) -> Dict:
        """`{"image": OWN_IMAGE_FIELDS}`: one image given to the VM host, as
        the request body itself (`ROUTES["own_image_add"]`).

        `source` is a path or an open binary file; it is read and sent in
        pieces, never held whole, because an image is gigabytes. `size` is
        its length in bytes and goes as `Content-Length`, which the host
        requires; a file that turns out longer or shorter than that stops the
        request rather than sending something else. Under the same wire rule
        as every call (`_wire`, before the token goes anywhere), on the same
        kept connection pool (`_http`), paced like `_call` (`paced_http`)."""
        if isinstance(size, bool) or not isinstance(size, int) or size < 1:
            raise WorkstationError("bad_request", "An image's size is a whole number of bytes.")
        if size > P.OWN_IMAGE_MAX_BYTES:
            raise WorkstationError(
                "too_large", f"An image is at most {P.OWN_IMAGE_MAX_BYTES // 1024 ** 3} GiB.")
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name) > P.OWN_IMAGE_NAME_MAX or not name.isprintable():
            raise WorkstationError(
                "bad_request", f"An image's name is 1 to {P.OWN_IMAGE_NAME_MAX} printable "
                               "characters.")
        if sha256 is not None:
            sha256 = sha256.strip().lower() if isinstance(sha256, str) else ""
            if not _SHA256_RE.match(sha256):
                raise WorkstationError("bad_request", "A SHA-256 is 64 hexadecimal digits.")
        method, url = self._image_url("own_image_add", query={"name": name, "sha256": sha256})
        headers = {**self._headers(), "Content-Length": str(size),
                   "Content-Type": "application/octet-stream"}
        verify = await self._wire()  # `P20-07`: before the token goes anywhere
        owned = not hasattr(source, "read")
        fh = open(source, "rb") if owned else source  # noqa: SIM115 — closed below

        async def _body():
            sent = 0
            while True:
                chunk = await asyncio.to_thread(fh.read, _IMAGE_CHUNK)
                if not chunk:
                    break
                sent += len(chunk)
                if sent > size:
                    raise WorkstationError("bad_request",
                                           "The image is longer than the size it was sent as.")
                if on_sent is not None:
                    on_sent(sent)
                yield chunk
            if sent != size:
                raise WorkstationError("bad_request",
                                       "The image is shorter than the size it was sent as.")

        # The host reads and checks every byte as it lands: give the transfer
        # a floor of ten minutes, and past that as long as 10 MiB a second
        # takes (a slow disk on the host, a VPN in between).
        wait = timeout or max(600.0, size / (10 * 1024 * 1024))
        try:
            from src import paced_http
            http = self._http(verify)   # `B2439`
            response = await paced_http.request(
                method, url, client=http, headers=headers, content=_body(),
                authenticated=True, request_timeout=_timeouts(wait))
        except WorkstationError:
            raise
        except Exception as e:  # noqa: BLE001
            # httpx wraps what the body raised; the sentence is the body's.
            cause: Optional[BaseException] = e
            while cause is not None:
                if isinstance(cause, WorkstationError):
                    raise cause from e
                cause = cause.__cause__ or cause.__context__
            logger.info("workstation unreachable at %s: %s", self.base, type(e).__name__)
            raise self._unreachable(e) from e
        finally:
            if owned:
                fh.close()
        if response.status_code == 404:
            raise WorkstationError("not_found", OWN_IMAGES_NOT_HERE, 404)
        if response.status_code != 200:
            raise self._error_from(response)
        try:
            payload = response.json()
        except Exception as e:  # noqa: BLE001
            raise WorkstationError("internal", "The workstation answered with something that is "
                                               "not JSON.") from e
        if not isinstance(payload, dict) or not isinstance(payload.get("image"), dict):
            raise WorkstationError("internal", "The workstation did not say which image it kept.")
        return payload

    # -- `D-2026-10-31-01`: the live desktop ------------------------------------

    async def desktop(self, account: str) -> Dict:
        """`{"kind", "holder", "why"?}`: whether this account's display
        streams (`protocol.ROUTES["desktop"]`). A daemon older than the route
        answers `not_found` for the route itself; that comes back as a display
        without a stream, with a sentence, never as a failure — the window
        shows pictures, as it always did."""
        try:
            return await self._call("desktop", account, timeout=60.0)
        except WorkstationError as e:
            if e.status == 404:
                return {"kind": None, "holder": None,
                        "why": "This workstation is older than the live desktop, so its screen "
                               "is shown as pictures. Rebuild it: docker compose up -d --build."}
            raise

    async def browser_screen(self, account: str) -> Dict:
        """`D-2026-11-01-01`. `{"kind", "holder", "why"?}`: whether this
        account's browser runs on a screen of its own that streams
        (`protocol.ROUTES["browser_screen"]`) — `desktop`'s answer, for the
        browser. A daemon older than the route answers `not_found`; that is a
        browser without a screen of its own, shown as frames, never a failure."""
        try:
            return await self._call("browser_screen", account, timeout=90.0)
        except WorkstationError as e:
            if e.status == 404:
                return {"kind": None, "holder": None,
                        "why": "This workstation is older than the live browser, so the browser "
                               "is shown as pictures. Rebuild it: docker compose up -d --build."}
            raise

    def browser_screen_stream(self, account: str, viewer: str):
        """`D-2026-11-01-01`. The browser's screen, as `desktop_stream` gives
        the desktop: the same websocket, to `ROUTES["browser_screen"]`."""
        return self.desktop_stream(account, viewer, route="browser_screen")

    @contextlib.asynccontextmanager
    async def desktop_stream(self, account: str, viewer: str, route: str = "desktop"):
        """The account's live desktop, as a websocket to the daemon
        (`protocol.ROUTES["desktop"]` with the upgrade) — the RFB stream,
        byte for byte, for Pantheon to relay to the person's browser.

        Under the same wire rule as every other call (`_wire`, before the
        token goes anywhere): a pinned certificate for `https://`, a private
        address for `http://`. Never through an environment proxy (`B982`'s
        rule; `websockets` reads `HTTPS_PROXY` unless told not to). No pings
        of its own: KasmVNC answers none (it ignores every control frame), so
        a ping would only time the stream out; a dead stream ends when either
        side's connection does. For the same reason the closing handshake is
        not waited for long: KasmVNC stops reading at a close frame rather than
        answering it with one (websocket.c, read at 1.5.2), so the connection
        is dropped two seconds after asking."""
        if viewer not in P.DESKTOP_VIEWERS:
            raise WorkstationError("bad_request",
                                   f"“viewer” is one of {', '.join(P.DESKTOP_VIEWERS)}.")
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus, WebSocketException

        if route not in ("desktop", "browser_screen", "phone_screen"):
            raise WorkstationError("bad_request", "That is not a stream the workstation serves.")
        if route == "phone_screen":
            status = await self.phone(account, "status")
            if not self._phone_boundary(status):
                raise WorkstationError("unavailable", P.PHONE_ISOLATION_REQUIRED)
        headers = self._headers()
        verify = await self._wire()  # `P20-07`: before the token goes anywhere
        _, url = self._url(route, account, {"viewer": viewer})
        secure = url.startswith("https://")
        ws_url = ("wss://" + url[len("https://"):]) if secure else ("ws://" + url[len("http://"):])
        context = None
        if secure:
            context = verify if isinstance(verify, ssl.SSLContext) else ssl.create_default_context()
        wait = self.timeout + self._grace(route, account)
        try:
            upstream = await connect(
                ws_url, additional_headers=headers, subprotocols=[P.DESKTOP_SUBPROTOCOL],
                ssl=context, proxy=None, compression=None, open_timeout=wait,
                ping_interval=None, close_timeout=2.0, max_size=2 ** 20, max_queue=64,
                user_agent_header=None)
        except InvalidStatus as e:
            raise self._error_from(_StatusResponse(e.response)) from e
        except (OSError, asyncio.TimeoutError, WebSocketException) as e:
            logger.info("workstation desktop unreachable at %s: %s", self.base, type(e).__name__)
            raise self._unreachable(e) from e
        try:
            yield upstream
        finally:
            await upstream.close()


#: Own images (the owner, 2026-12-10): the routes whose path names an image.
_OWN_IMAGE_ROUTES = frozenset({"own_images", "own_image_add", "own_image_remove"})
#: How much of an image is read from disk and sent at a time.
_IMAGE_CHUNK = 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
#: Said for a workstation that answers `not_found` to the routes themselves.
OWN_IMAGES_NOT_HERE = (
    "This workstation takes no images of its own. Only the virtual-machine workstation does, "
    "and one older than images of your own does not either: choose Virtual machine under "
    "Kind of machine, or update it (docker compose up -d --build).")


class _StatusResponse:
    """A `websockets` refusal, read the way `_error_from` reads an httpx answer."""

    def __init__(self, response: Any) -> None:
        self.status_code = getattr(response, "status_code", 0)
        self._body = bytes(getattr(response, "body", b"") or b"")

    def json(self) -> Any:
        return json.loads(self._body.decode("utf-8"))


# ── the network gate (`P20-06`) ───────────────────────────────────────────────
#
# The container the workstation shares its network with, holding the admin's
# network mode where the workstation's root cannot reach (`workstation/gate.py`).
# It exists only where the overlay says so: `GATE_URL_ENV` on Pantheon, and its
# token in a volume the workstation never mounts. No setting names it — an admin
# who points `workstation_url` somewhere else has pointed away from this gate,
# and `gate_for` (below) is what notices.

def gate_token_path() -> Path:
    return (Path(os.environ.get(P.GATE_PAIRING_DIR_ENV) or P.DEFAULT_GATE_PAIRING_DIR)
            / P.TOKEN_FILENAME)


def resolve_gate() -> tuple[Optional[str], str]:
    """`(origin, token)` of the network gate the overlay set, or `(None, "")`."""
    base = parse_base(os.environ.get(P.GATE_URL_ENV, ""))
    if not base:
        return None, ""
    try:
        token = gate_token_path().read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    return base, token


def gate_for(client: "WorkstationClient") -> Optional["NetGateClient"]:
    """The gate in front of THIS workstation, or None. Only when the gate's
    host is the workstation's host: a gate in front of some other machine
    says nothing about this one, and claiming its rules for it would be the
    panel saying something the system does not keep."""
    base, token = resolve_gate()
    if not base:
        return None
    if urlsplit(base).hostname != urlsplit(client.base).hostname:
        return None
    return NetGateClient(base, token, timeout=client.timeout)


class NetGateClient(WorkstationClient):
    """The gate's two routes (`protocol.GATE_ROUTES`), with the workstation
    client's plumbing — pacing, errors as sentences, the token never in one."""

    def _url(self, name: str, account: Optional[str] = None, query: Optional[Dict] = None):
        if name not in P.GATE_ROUTES:
            raise KeyError(f"no network gate route named {name!r}")
        method, path = P.GATE_ROUTES[name]
        return method, f"{self.base}{path}"

    def _headers(self) -> Dict[str, str]:
        if not self.token:
            raise WorkstationError(
                "unauthorized",
                "Pantheon has no token for the workstation's network gate. It is read from the "
                "gate's pairing volume, which the workstation overlay mounts into Pantheon.")
        return {"Authorization": f"Bearer {self.token}"}

    @staticmethod
    def _error_from(response) -> WorkstationError:
        if getattr(response, "status_code", 0) == 401:
            return WorkstationError("unauthorized", "The workstation's network gate refused "
                                                    "Pantheon's token.", 401)
        return WorkstationClient._error_from(response)

    async def health(self) -> Dict:
        payload = await self._call("health")
        if payload.get("agent") != P.GATE_AGENT_NAME:
            raise WorkstationError("unavailable", f"Something answered at {self.base}, but it is "
                                                  "not the workstation's network gate.")
        return payload

    async def set_mode(self, mode: str) -> Dict:
        payload = await self._call("mode", body={"mode": mode})
        return payload

    async def set_closed(self, closed: List[str]) -> Dict:
        """`B2791`. The ranges refused in every mode."""
        return await self._call("mode", body={"closed": closed})


__all__ = ["display_pin", "resolve_pin",  # `B980`
           "CertificatePinMismatch", "NetGateClient", "SOURCE_ENVIRONMENT", "SOURCE_NONE",
           "SOURCE_PAIRING", "SOURCE_SETTING", "URL_ENV", "WorkstationClient", "WorkstationError",
           "WorkstationUnreachable",  # `B978`, added
           "account_for", "cert_fingerprint", "configured_base", "configured_pin", "configured_token",
           "enabled", "from_settings", "gate_for", "gate_token_path", "normalise_pin",
           "pairing_token_path", "parse_base", "resolve_base", "resolve_gate", "resolve_token",
           # `B1747`, added.
           "system_in_use", "system_pairing_token_path", "system_runs", "systems_offered"]
