# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reaching a host over SSH with a certificate that lives five minutes.
`B2663`, phase H2 of the host-access plan (`pantheon/host-access/plan.md`).

The owner, 2026-12-19, on the plan's three ways in: *"Why not options for all
3?"*; on SSH certificates, 2026-12-22: *"you have my yes on SSH certificates -
imports"*. That yes amends `D-2026-09-11-01`, which turned down "host SSH
credentials in the container" because such a credential *"survives the
container and works from anywhere"* (`D-2026-12-22-02` records the amendment).
Everything below is the answer to those two words.

**NOTHING THAT SURVIVES.** Pantheon holds one thing at rest: the certificate
authority's private key, sealed under `.app_key` like every saved secret, so
`key_rotation` reseals it. Each call makes a fresh key pair in a private
temporary folder, has the CA sign it for five minutes (one minute back for a
slow clock), uses it once and deletes the folder. The private half is never
written anywhere that outlives the call, and no agent socket is offered
(`SSH_AUTH_SOCK` is not passed on).

**NOTHING THAT WORKS FROM ANYWHERE.** A certificate names one principal, which
names one host and one tier (`pantheon-diag-<host>`), so a certificate for one
machine is refused by every other. It carries `source-address` when the
install says where it connects from (Settings → Host access → SSH), and its
permissions are cleared: no terminal, no forwarding, no agent, no `~/.ssh/rc`.
A diagnose certificate also carries `force-command`, so whatever the host's
own configuration says, the only program it runs is the diagnose table
(`netagent/diag.py`, installed as `pantheon-diag`). Removing a host revokes its
certificates by key id in the revocation list the host fetches.

**POST-QUANTUM KEY EXCHANGE, OR NONE.** `D-2026-12-20` (the owner: *"All
encryption should incorporate post-quantum"*). The client offers only the
hybrid exchanges this machine's OpenSSH knows — `mlkem768x25519-sha256`
(OpenSSH 9.9, the default from 10.0) and `sntrup761x25519-sha512` (OpenSSH
9.0) — and a host that speaks neither is refused rather than reached
classically. *SSH, ML-KEM only* narrows it to the first. Signatures stay
Ed25519: no OpenSSH release signs with a post-quantum algorithm yet, and a
signature cannot be recorded now and forged later. Hosts hold a slot for a
second CA key, so moving to one is adding a line (*Start a new CA key*) and
then retiring the old one.

**THE HOST IS PINNED.** Its key (or the CA that signs host keys) is stored when
the host is set up, under an alias, and `StrictHostKeyChecking=yes`: a changed
key refuses and says so; nothing is learned on the way.

The executor is the system's OpenSSH (`ssh`, `ssh-keygen`, `ssh-keyscan`),
which the image already carries for the Forge; nothing is added to
`requirements.txt`.

**TAILSCALE SSH (`B2669`).** The same executor with no certificate: the
tailnet's policy says which account Pantheon's node (`tag:pantheon`) may log
in as, so Pantheon holds no key at all. Inside Docker the connection goes
through the `tailscale` sidecar's SOCKS5 proxy (`PANTHEON_TAILSCALE_SOCKS`,
`src/socks_connect.py`); a native install on the tailnet connects directly.
The host key is pinned the same way and the key exchange is hybrid or
nothing, on top of WireGuard's own hybrid handshake. Tailscale SSH bypasses
`sshd`, so nothing forces a command: Pantheon sends only `pantheon-diag` and
its question, and what the account could do besides is the tailnet policy's
and the account's to limit. The setup script makes that account
unprivileged and installs the table.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import secrets
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# The hybrid exchanges, preferred first. OpenSSH 9.9 also answers to
# `sntrup761x25519-sha512`; the `@openssh.com` spelling is the one every
# release since 9.0 knows.
HYBRID_KEX = ("mlkem768x25519-sha256", "sntrup761x25519-sha512@openssh.com",
              "sntrup761x25519-sha512")
MLKEM = "mlkem768x25519-sha256"

CERT_MINUTES = 5
DIAG_USER = "pantheon-diag"
DIAG_COMMAND = "/usr/local/bin/pantheon-diag"
CHANGE_USER = "pantheon-change"
CHANGE_COMMAND = "/usr/local/bin/pantheon-change"
ONCE_END = "/usr/local/sbin/pantheon-once-end"
#: `B2731`. On a host whose owner lets approved plans run anything as root, and
#: only there: an account of its own, which only a certificate of the `root`
#: tier signs in to, so what the change account may do is as narrow as before.
ROOT_USER = "pantheon-root"
#: `B3040`. On a host whose owner lets ONE plan act as root: an account that is there only
#: while it runs, and only for the very commands of that plan (`netagent/change.py`, `--once`).
ONCE_USER = "pantheon-once"
#: How long a setup with a login used once may take.
SETUP_SECONDS = 180
TIERS = ("diag", "change", "root", "once")
USERS = {"diag": DIAG_USER, "change": CHANGE_USER, "root": ROOT_USER, "once": ONCE_USER}


def forced(tier: str) -> str:
    """The one command a certificate of ``tier`` may run, read when it is
    signed so the account table stays the single place it is named."""
    return DIAG_COMMAND if tier == "diag" else f"{CHANGE_COMMAND} --once" if tier == "once" else CHANGE_COMMAND


# `B2672`. A command the change account may run as root through `sudo -n`,
# as the host's setup lists it: an absolute path and fixed words, never a
# wildcard on the program or `ALL`.
_ELEVATE = re.compile(r"^/[A-Za-z0-9/._+-]+(?: [A-Za-z0-9/._:=@%+*,-]+)*$")
CONNECT_SECONDS = 10
RUN_SECONDS = 60
CHANGE_SECONDS = 330
MAX_OUTPUT_CHARS = 20_000
MAX_ANSWER_BYTES = 2_000_000    # past this a machine is not answering, and is not listened to

CA_SETTING = "host_ssh_ca_key"              # sealed: the CA's private key
CA_NEXT_SETTING = "host_ssh_ca_next_key"    # sealed: a second key, during a rollover
CA_RETIRED_SETTING = "host_ssh_ca_retired"  # public keys no longer trusted (in the KRL)
CA_IMPORTED_SETTING = "host_ssh_ca_imported"
REVOKED_SETTING = "host_ssh_revoked_ids"    # certificate key ids revoked (removed hosts)
KRL_TOKEN_SETTING = "host_ssh_krl_token"    # sealed: the path secret hosts fetch the KRL with
SOURCES_SETTING = "host_ssh_source_addresses"
MLKEM_ONLY_SETTING = "host_ssh_mlkem_only"

_KEY_LINE = re.compile(r"^(ssh-ed25519|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|"
                       r"rsa-sha2-512|rsa-sha2-256|ssh-rsa) [A-Za-z0-9+/=]{40,}$")
_CIDR = re.compile(r"^[0-9a-fA-F:.]+(/[0-9]{1,3})?$")


class SSHError(Exception):
    """A sentence for the person or the model: what went wrong, in words."""


# ── this machine's OpenSSH ───────────────────────────────────────────────────

def _bin(name: str) -> Optional[str]:
    return shutil.which(name)


def _clean_env() -> Dict[str, str]:
    """What OpenSSH runs with: a path and a home, and no agent socket, so a
    key the operator loaded into their own agent is never offered."""
    keep = ("PATH", "HOME", "SystemRoot", "SYSTEMROOT", "USERPROFILE", "TEMP", "TMP", "LANG")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _run_sync(argv: Sequence[str], *, timeout: float = 20, input_bytes: Optional[bytes] = None
              ) -> subprocess.CompletedProcess:
    return subprocess.run(list(argv), capture_output=True, timeout=timeout, env=_clean_env(),
                          input=input_bytes, shell=False,
                          stdin=None if input_bytes is not None else subprocess.DEVNULL)


def openssh() -> Dict[str, Any]:
    """What this machine's OpenSSH offers: whether it is here, its version,
    and the hybrid exchanges it knows. Sync."""
    ssh, keygen = _bin("ssh"), _bin("ssh-keygen")
    if not ssh or not keygen:
        return {"present": False, "version": None, "hybrid": [],
                "sentence": "OpenSSH (ssh and ssh-keygen) is not installed on the machine Pantheon runs on."}
    try:
        version = (_run_sync([ssh, "-V"]).stderr or b"").decode(errors="replace").strip()
        kex = (_run_sync([ssh, "-Q", "kex"]).stdout or b"").decode(errors="replace").split()
    except (OSError, subprocess.SubprocessError) as e:
        return {"present": False, "version": None, "hybrid": [],
                "sentence": f"OpenSSH did not answer ({type(e).__name__})."}
    hybrid = [k for k in HYBRID_KEX if k in kex]
    return {"present": True, "version": version, "hybrid": hybrid,
            "sentence": (f"{version}: post-quantum key exchange {', '.join(hybrid)}." if hybrid else
                         f"{version} offers no post-quantum key exchange, so Pantheon will not use it.")}


NO_MLKEM = ("SSH is set to ML-KEM only, and this machine's OpenSSH has no ML-KEM "
            "(it arrived in OpenSSH 9.9).")
NO_HYBRID_KEX = ("This machine's OpenSSH offers no post-quantum key exchange, so Pantheon "
                 "will not connect with it. OpenSSH 9.0 or later has one.")


def offered_kex() -> List[str]:
    """The exchanges a call offers, or `SSHError` when there is none."""
    hybrid = openssh()["hybrid"]
    if _setting(MLKEM_ONLY_SETTING, False) in (True, "true", "1", 1):
        hybrid = [k for k in hybrid if k == MLKEM]
        if not hybrid:
            raise SSHError(NO_MLKEM)
    if not hybrid:
        raise SSHError(NO_HYBRID_KEX)
    # Both spellings of sntrup761 would be offered twice; keep the first.
    out: List[str] = []
    for k in hybrid:
        if k.startswith("sntrup") and any(o.startswith("sntrup") for o in out):
            continue
        out.append(k)
    return out


# ── settings ─────────────────────────────────────────────────────────────────

def _setting(key: str, default: Any = None) -> Any:
    from src.settings import get_setting
    return get_setting(key, default)


def _save(**values: Any) -> None:
    from src.settings import load_settings, save_settings
    settings = load_settings()
    settings.update(values)
    save_settings(settings)


def _sealed(key: str) -> str:
    from src.secret_storage import decrypt
    raw = _setting(key, "") or ""
    return decrypt(raw) if raw else ""


def _seal(value: str) -> str:
    from src.secret_storage import encrypt
    return encrypt(value) if value else ""


# ── the certificate authority ────────────────────────────────────────────────

class _Scratch:
    """A private folder for one operation's files, removed on the way out."""

    def __enter__(self) -> Path:
        self.path = Path(tempfile.mkdtemp(prefix="pantheon-ssh-"))
        os.chmod(self.path, 0o700)
        return self.path

    def __exit__(self, *exc) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text if text.endswith("\n") else text + "\n")


def _keygen(*args: str, input_bytes: Optional[bytes] = None) -> subprocess.CompletedProcess:
    keygen = _bin("ssh-keygen")
    if not keygen:
        raise SSHError("ssh-keygen is not installed on the machine Pantheon runs on.")
    done = _run_sync([keygen, *args], input_bytes=input_bytes)
    if done.returncode != 0:
        said = (done.stderr or b"").decode(errors="replace").strip().splitlines()
        raise SSHError(f"ssh-keygen refused: {said[-1] if said else 'no reason given'}")
    return done


def _public_of(private_text: str, passphrase: str = "") -> Tuple[str, str]:
    """(public key line, fingerprint line) of a private key, or `SSHError`."""
    with _Scratch() as tmp:
        key = tmp / "ca"
        _write_private(key, private_text)
        public = _keygen("-y", "-P", passphrase, "-f", str(key)).stdout.decode().strip()
        (tmp / "ca.pub").write_text(public + "\n")
        finger = _keygen("-l", "-f", str(tmp / "ca.pub")).stdout.decode().strip()
    return public, finger


def _new_private() -> str:
    with _Scratch() as tmp:
        _keygen("-q", "-t", "ed25519", "-N", "", "-C", "pantheon-host-ca", "-f", str(tmp / "ca"))
        return (tmp / "ca").read_text()


def ca_state() -> Dict[str, Any]:
    """The CA as Settings shows it: public keys and fingerprints, never the
    private key."""
    out: Dict[str, Any] = {"present": False, "imported": bool(_setting(CA_IMPORTED_SETTING, False)),
                           "public": "", "fingerprint": "", "next_public": "", "next_fingerprint": "",
                           "retired": list(_setting(CA_RETIRED_SETTING, []) or []),
                           "source_addresses": _setting(SOURCES_SETTING, "") or "",
                           "mlkem_only": bool(_setting(MLKEM_ONLY_SETTING, False))}
    current = _sealed(CA_SETTING)
    if current:
        out["present"] = True
        out["public"], out["fingerprint"] = _public_of(current)
    nxt = _sealed(CA_NEXT_SETTING)
    if nxt:
        out["next_public"], out["next_fingerprint"] = _public_of(nxt)
    return out


def make_ca() -> Dict[str, Any]:
    """A new Ed25519 CA, when there is none."""
    if _sealed(CA_SETTING):
        raise SSHError("A certificate authority is already set up. Start a new CA key to replace it.")
    _save(**{CA_SETTING: _seal(_new_private()), CA_IMPORTED_SETTING: False})
    _krl_token()
    return ca_state()


def import_ca(private_text: str, passphrase: str = "") -> Dict[str, Any]:
    """The owner's own SSH CA, pasted in: an OpenSSH private key, with its
    passphrase when it has one. It is checked by deriving its public half,
    kept without the passphrase (the install's key seals it instead), and
    never shown again. RSA under 3072 bits and DSA are refused."""
    text = str(private_text or "").strip()
    if "PRIVATE KEY" not in text:
        raise SSHError("Paste the CA's private key, from -----BEGIN to -----END.")
    if len(text) > 16_000:
        raise SSHError("That is too long to be an SSH private key.")
    public, finger = _public_of(text, passphrase or "")
    kind = public.split(" ", 1)[0]
    if kind == "ssh-dss":
        raise SSHError("A DSA key cannot be a certificate authority here; use Ed25519, ECDSA or RSA.")
    if kind == "ssh-rsa":
        bits = int(finger.split(" ", 1)[0]) if finger[:1].isdigit() else 0
        if bits < 3072:
            raise SSHError(f"An RSA CA key needs at least 3072 bits; this one has {bits}.")
    with _Scratch() as tmp:
        key = tmp / "ca"
        _write_private(key, text)
        if passphrase:
            _keygen("-p", "-q", "-P", passphrase, "-N", "", "-f", str(key))
        plain = key.read_text()
    replacing = _sealed(CA_SETTING)
    retired = list(_setting(CA_RETIRED_SETTING, []) or [])
    if replacing:
        old_public, _ = _public_of(replacing)
        if old_public != public and old_public not in retired:
            retired.append(old_public)
    _save(**{CA_SETTING: _seal(plain), CA_IMPORTED_SETTING: True, CA_RETIRED_SETTING: retired})
    _krl_token()
    return ca_state()


def start_rollover() -> Dict[str, Any]:
    """A second CA key, trusted beside the first: re-run each host's setup
    (it trusts both), then finish."""
    if not _sealed(CA_SETTING):
        raise SSHError("Set up a certificate authority first.")
    if _sealed(CA_NEXT_SETTING):
        raise SSHError("A new CA key is already waiting. Finish the change, or re-run each host's setup first.")
    _save(**{CA_NEXT_SETTING: _seal(_new_private())})
    return ca_state()


def finish_rollover() -> Dict[str, Any]:
    """The new key signs from now on, and the old one is revoked."""
    nxt = _sealed(CA_NEXT_SETTING)
    if not nxt:
        raise SSHError("No new CA key is waiting.")
    old_public, _ = _public_of(_sealed(CA_SETTING))
    retired = list(_setting(CA_RETIRED_SETTING, []) or [])
    if old_public not in retired:
        retired.append(old_public)
    _save(**{CA_SETTING: _seal(nxt), CA_NEXT_SETTING: "", CA_IMPORTED_SETTING: False,
             CA_RETIRED_SETTING: retired})
    return ca_state()


def set_options(*, source_addresses: Optional[str] = None, mlkem_only: Optional[bool] = None) -> Dict[str, Any]:
    changes: Dict[str, Any] = {}
    if source_addresses is not None:
        items = [s.strip() for s in re.split(r"[,\s]+", str(source_addresses)) if s.strip()]
        for item in items:
            if not _CIDR.match(item):
                raise SSHError(f"“{item}” is not an address or a network, like 203.0.113.7 or 10.0.0.0/24.")
        if len(items) > 16:
            raise SSHError("At most 16 addresses.")
        changes[SOURCES_SETTING] = ",".join(items)
    if mlkem_only is not None:
        changes[MLKEM_ONLY_SETTING] = bool(mlkem_only)
    if changes:
        _save(**changes)
    return ca_state()


def trusted_ca_lines() -> List[str]:
    """What a host's `TrustedUserCAKeys` holds: the CA, and the new key during
    a rollover."""
    lines = []
    for key in (CA_SETTING, CA_NEXT_SETTING):
        private = _sealed(key)
        if private:
            lines.append(_public_of(private)[0])
    return lines


def principal(host: Dict[str, Any], tier: str) -> str:
    """One host, one tier: a certificate for one is refused by every other."""
    return f"pantheon-{tier}-{str(host['id'])[:16]}"


def key_id(host: Dict[str, Any]) -> str:
    return f"pantheon-host-{host['id']}"


def sign(public_line: str, host: Dict[str, Any], tier: str) -> str:
    """A certificate for `public_line`, valid five minutes, for one host and
    one tier. Sync."""
    if tier not in TIERS:
        raise SSHError(f"No certificate tier is called “{tier}”.")
    ca = _sealed(CA_SETTING)
    if not ca:
        raise SSHError("No SSH certificate authority is set up. An admin sets one up in Settings → "
                       "Host access → SSH.")
    # Every certificate forces its tier's program: the diagnose table, or the
    # change gate (`netagent/change.py`: the hold file, the guard, then the
    # one approved command).
    options = ["-O", "clear", "-O", f"force-command={forced(tier)}"]
    sources = _setting(SOURCES_SETTING, "") or ""
    if sources:
        options += ["-O", f"source-address={sources}"]
    with _Scratch() as tmp:
        _write_private(tmp / "ca", ca)
        (tmp / "user.pub").write_text(public_line.strip() + "\n")
        serial = str(secrets.randbits(63))
        _keygen("-q", "-s", str(tmp / "ca"), "-I", key_id(host), "-n", principal(host, tier),
                "-V", f"-1m:+{CERT_MINUTES}m", "-z", serial, *options, str(tmp / "user.pub"))
        return (tmp / "user-cert.pub").read_text().strip()


# ── the revocation list ──────────────────────────────────────────────────────

def _krl_token() -> str:
    token = _sealed(KRL_TOKEN_SETTING)
    if not token:
        token = secrets.token_urlsafe(32)
        _save(**{KRL_TOKEN_SETTING: _seal(token)})
    return token


def krl_token_matches(given: str) -> bool:
    token = _sealed(KRL_TOKEN_SETTING)
    return bool(token) and secrets.compare_digest(str(given or ""), token)


def revoke(host: Dict[str, Any]) -> None:
    """Every certificate for this host, now and later, is refused by the
    hosts that fetch the list."""
    ids = list(_setting(REVOKED_SETTING, []) or [])
    kid = key_id(host)
    if kid not in ids:
        ids.append(kid)
        _save(**{REVOKED_SETTING: ids[-5000:]})


def krl() -> bytes:
    """The OpenSSH key revocation list: revoked hosts' key ids under each CA
    key, and retired CA keys. Sync."""
    ids = list(_setting(REVOKED_SETTING, []) or [])
    retired = list(_setting(CA_RETIRED_SETTING, []) or [])
    keys = trusted_ca_lines()
    with _Scratch() as tmp:
        out = tmp / "revoked.krl"
        spec = tmp / "spec"
        spec.write_text("".join(f"key: {k}\n" for k in retired) + "".join(f"id: {i}\n" for i in ids))
        if not keys:
            _keygen("-k", "-f", str(out), *((str(spec),) if retired else ()))
            return out.read_bytes()
        first = True
        for public in keys:
            (tmp / "ca.pub").write_text(public + "\n")
            _keygen("-k", *(() if first else ("-u",)), "-f", str(out), "-s", str(tmp / "ca.pub"),
                    str(spec))
            first = False
        return out.read_bytes()


# ── a host's key ─────────────────────────────────────────────────────────────

def clean_host_key(raw: str) -> str:
    """A host key as `ssh-keyscan` or `/etc/ssh/ssh_host_*_key.pub` gives it,
    without a host name or comment; or `@cert-authority <key>` for a host CA."""
    text = " ".join(str(raw or "").split())
    ca = text.startswith("@cert-authority ")
    if ca:
        text = text[len("@cert-authority "):]
    parts = text.split(" ")
    # `host ssh-ed25519 AAAA… [comment]` or `ssh-ed25519 AAAA… [comment]`.
    while parts and not _KEY_LINE.match(" ".join(parts[:2])):
        parts = parts[1:]
    line = " ".join(parts[:2])
    if not _KEY_LINE.match(line):
        raise SSHError("Give the host's public key, like the line in /etc/ssh/ssh_host_ed25519_key.pub, "
                       "or press Fetch to read it from the host.")
    return ("@cert-authority " + line) if ca else line


async def _scan_through_proxy(address: str, port: int) -> str:
    """`ssh-keyscan` cannot use a proxy, so through the tailnet's SOCKS proxy
    the key is read by an `ssh` that records it and then fails to log in as
    an account no policy names. Returns the known-hosts text it recorded."""
    ssh = _bin("ssh")
    if not ssh:
        raise SSHError("ssh is not installed on the machine Pantheon runs on.")
    tmp = Path(await asyncio.to_thread(tempfile.mkdtemp, "", "pantheon-scan-"))
    try:
        known = tmp / "known_hosts"
        argv = [ssh, "-F", os.devnull, "-T", "-o", "BatchMode=yes", "-o", "IdentityAgent=none",
                "-o", "PubkeyAuthentication=no", "-o", "IdentityFile=none",
                "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={known}",
                "-o", f"GlobalKnownHostsFile={os.devnull}", "-o", "HashKnownHosts=no",
                "-o", f"KexAlgorithms={','.join(offered_kex())}", "-o", "ConnectTimeout=10",
                *_proxy_option(), "-p", str(int(port)), "-l", "pantheon-keyscan", "--", address, "true"]
        proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.PIPE,
                                                    stdin=asyncio.subprocess.DEVNULL, env=_clean_env())
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=20)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise SSHError(f"{address} did not answer through the tailnet proxy.")
        text = known.read_text() if known.exists() else ""
        if not text.strip():
            said = err.decode(errors="replace").strip().splitlines()
            raise SSHError(said[-1] if said else f"{address} did not answer with a host key.")
        return text
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def scan(address: str, port: int, *, tailnet: bool = False) -> List[Dict[str, str]]:
    """The host's keys as it offers them, with fingerprints, for its owner to
    check and pin. Nothing is trusted by this; saving the host is. `tailnet`
    reads it through the tailscale sidecar's proxy when one is set."""
    if tailnet and socks_proxy() is not None:
        out_text = await _scan_through_proxy(address, port)
        return _fingerprints(out_text)
    keyscan = _bin("ssh-keyscan")
    if not keyscan:
        raise SSHError("ssh-keyscan is not installed on the machine Pantheon runs on.")
    proc = await asyncio.create_subprocess_exec(
        keyscan, "-T", "5", "-p", str(int(port)), "-t", "ed25519,ecdsa,rsa", "--", address,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, env=_clean_env())
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    except asyncio.TimeoutError:
        proc.kill()
        raise SSHError(f"{address} did not answer on port {port}.")
    return _fingerprints(out.decode(errors="replace"), address, port)


def _fingerprints(text: str, address: str = "", port: int = 22) -> List[Dict[str, str]]:
    found = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        try:
            key = clean_host_key(line)
        except SSHError:
            continue
        with _Scratch() as tmp:
            (tmp / "k.pub").write_text(key + "\n")
            finger = _keygen("-l", "-f", str(tmp / "k.pub")).stdout.decode().strip()
        found.append({"key": key, "fingerprint": finger})
    if not found:
        raise SSHError(f"{address or 'The host'} did not answer with a host key on port {port}.")
    return found


# ── a call ───────────────────────────────────────────────────────────────────

def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n… [{len(text) - MAX_OUTPUT_CHARS} more characters]"


def _known_hosts_line(host: Dict[str, Any]) -> str:
    key = str((host.get("options") or {}).get("host_key") or "")
    if not key:
        raise SSHError(f"“{host.get('name')}” has no pinned host key. Its owner fetches and saves it "
                       "in Settings → Host access.")
    alias = f"pantheon-{host['id']}"
    if key.startswith("@cert-authority "):
        return f"@cert-authority {alias} {key[len('@cert-authority '):]}"
    return f"{alias} {key}"


ENV_SOCKS = "PANTHEON_TAILSCALE_SOCKS"


def socks_proxy() -> Optional[Tuple[str, int]]:
    """`PANTHEON_TAILSCALE_SOCKS` as (host, port): the tailscale sidecar's
    proxy, or None when this machine is on the tailnet itself."""
    raw = os.environ.get(ENV_SOCKS, "").strip()
    if not raw:
        return None
    host, _, port = raw.rpartition(":")
    try:
        number = int(port)
    except ValueError:
        number = 0
    if not host or not 0 < number < 65536 or any(c in host for c in " '\"\\%"):
        raise SSHError(f"{ENV_SOCKS} should be host:port, like tailscale:1055.")
    return host.strip("[]"), number


def _proxy_option() -> List[str]:
    proxy = socks_proxy()
    if proxy is None:
        return []
    import sys
    script = Path(__file__).with_name("socks_connect.py")
    return ["-o", f"ProxyCommand={sys.executable} -I {script} {proxy[0]} {proxy[1]} %h %p"]


def login(host: Dict[str, Any], tier: str) -> str:
    """The account a call logs in as: the tier's own account for a
    certificate, the one the tailnet policy maps for Tailscale SSH."""
    if host.get("backend") == "tailscale":
        key = {"diag": "login", "change": "change_login"}.get(tier, "")
        return str((host.get("options") or {}).get(key) or USERS[tier])
    return USERS[tier]


def same_login(host: Dict[str, Any]) -> bool:
    """`B2672`. Whether a Tailscale SSH host's diagnose and change tiers land
    on one account, which makes the split a formality."""
    return host.get("backend") == "tailscale" and login(host, "diag") == login(host, "change")


def any_root(host: Dict[str, Any]) -> bool:
    """`B2731`. Whether this host's owner lets a plan they or theirs approve run
    any command as root there. Off unless they turned it on."""
    return host.get("backend") in ("ssh", "tailscale") and (host.get("options") or {}).get("any_root") is True


def root_reads(host: Dict[str, Any]) -> bool:
    """`B2902`. Whether this host's owner lets its questions read what only root
    can: firewall rules, a disk's health, the memory slots. Off unless they turned
    it on. It widens what is read and nothing else: the one sudo rule runs the
    question table itself, which has no question that changes anything."""
    return host.get("backend") in ("ssh", "tailscale") and (host.get("options") or {}).get("root_reads") is True


def root_line_refusal(line: str) -> None:
    """`SSHError` when `line` is not something the change account may be
    let run as root: a program by full path and fixed words, never a shell."""
    words = line.split(" ")
    if (not _ELEVATE.match(line) or "*" in (words[1] if len(words) > 1 else "")
            or words[0].endswith(("/sh", "/bash", "/su", "/sudo", "/env", "/python3", "/python"))):
        raise SSHError(f"“{line}” cannot be run as root by Pantheon: give a program by its full path "
                       "and fixed words, like /usr/bin/systemctl restart nginx; never a shell, and "
                       "no wildcard in place of what the program does.")


def clean_elevate(raw: Any) -> List[str]:
    """The commands a host's change account may run as root, one per line."""
    items = raw if isinstance(raw, list) else str(raw or "").splitlines()
    out: List[str] = []
    for item in items:
        line = " ".join(str(item or "").split())
        if not line:
            continue
        root_line_refusal(line)
        if line not in out:
            out.append(line)
    if len(out) > 40:
        raise SSHError("At most 40 commands may run as root.")
    return out


def _argv(host: Dict[str, Any], tier: str, tmp: Path, line: str, kex: List[str]) -> List[str]:
    ssh = _bin("ssh")
    if not ssh:
        raise SSHError("ssh is not installed on the machine Pantheon runs on.")
    options = (host.get("options") or {})
    port = int(options.get("port") or 22)
    if host.get("backend") == "tailscale":
        # No key: the tailnet's policy is the credential. The forced command a
        # certificate would carry is sent instead.
        who = ["-o", "PubkeyAuthentication=no", "-o", "IdentityFile=none", *_proxy_option()]
        # A login shell reads this one, so each word is quoted for it.
        line = (" ".join([DIAG_COMMAND, *(shlex.quote(w) for w in line.split())]) if tier == "diag"
                else f"{CHANGE_COMMAND} {shlex.quote(line)}")
    else:
        who = ["-o", "PubkeyAuthentication=yes", "-o", f"IdentityFile={tmp / 'id'}",
               "-o", f"CertificateFile={tmp / 'id-cert.pub'}"]
    return [
        ssh, "-F", os.devnull, "-T",
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", *who,
        "-o", f"UserKnownHostsFile={tmp / 'known_hosts'}", "-o", f"GlobalKnownHostsFile={os.devnull}",
        "-o", f"HostKeyAlias=pantheon-{host['id']}", "-o", "StrictHostKeyChecking=yes",
        "-o", "UpdateHostKeys=no", "-o", "CheckHostIP=no",
        "-o", f"KexAlgorithms={','.join(kex)}",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
        "-o", "ClearAllForwardings=yes", "-o", "RequestTTY=no", "-o", "PermitLocalCommand=no",
        "-o", f"ConnectTimeout={CONNECT_SECONDS}", "-o", "ServerAliveInterval=10",
        "-o", "ServerAliveCountMax=3", "-o", "LogLevel=INFO",  # INFO says "no matching key exchange"; ERROR hides it
        "-p", str(port), "-l", login(host, tier), "--", str(host["address"]),
    ] + ([line] if line else [])


#: What `ssh` says of a connection that broke after it was open, and only then. It says
#: nothing at all when what it ran there was ended by a signal.
_CUT = re.compile(r"client_loop|connection to \S+ closed by remote host|read from remote host|not responding|packet_write|\A\s*\Z", re.I)


def _say_failure(code: int, stderr: str, host: Dict[str, Any], tier: str = "diag") -> str:
    said = stderr.strip()
    low = said.lower()
    if "host key verification failed" in low or "remote host identification has changed" in low:
        return (f"“{host['name']}” answered with a host key that is not the one pinned for it. Nothing "
                "was sent. If its key really changed, its owner fetches and saves the new one.")
    if "no matching key exchange method" in low or "kex" in low and "no match" in low:
        return (f"“{host['name']}” offers no post-quantum key exchange, so Pantheon did not connect. "
                "OpenSSH 9.0 or later on the host has one.")
    if "permission denied" in low and host.get("backend") == "tailscale":
        return (f"“{host['name']}” refused the login {login(host, tier)}. The tailnet policy's ssh rules "
                "need to accept tag:pantheon as that account on this host, with \"action\": \"accept\".")
    if "could not be reached" in low and "tailnet proxy" in low:
        return said.splitlines()[-1]
    if "permission denied" in low and tier == "once":
        return f"What “{host['name']}” allowed for this is over, or was taken back. Ask for it again."
    if "permission denied" in low:
        return (f"“{host['name']}” refused the certificate. Run its setup script there (Settings → Host "
                "access), and check the install's source addresses match where Pantheon connects from.")
    if "connection refused" in low or "timed out" in low or "no route" in low or "could not resolve" in low:
        return f"“{host['name']}” could not be reached: {said.splitlines()[-1] if said else 'no answer'}."
    return f"SSH to “{host['name']}” ended with {code}: {said.splitlines()[-1] if said else 'no reason given'}"


async def _heard(proc: "asyncio.subprocess.Process") -> Tuple[bytes, bytes]:
    """All a program wrote, up to `MAX_ANSWER_BYTES` a stream, once it ended."""
    async def whole(stream: asyncio.StreamReader) -> bytes:
        got = bytearray()
        while some := await stream.read(65536):
            got += some
            if len(got) > MAX_ANSWER_BYTES:
                raise SSHError("The answer was longer than any answer is, so it was not read to its end.")
        return bytes(got)
    out, err = asyncio.ensure_future(whole(proc.stdout)), asyncio.ensure_future(whole(proc.stderr))
    try:
        said = await asyncio.gather(out, err)
        await proc.wait()
        return said[0], said[1]
    finally:
        out.cancel()
        err.cancel()


async def _end(proc: "asyncio.subprocess.Process") -> None:
    """Stop a program and let go of it. What it still had in its pipes is read past:
    it does not count as ended while they are full."""
    async def past(stream: asyncio.StreamReader) -> None:
        while await stream.read(65536):
            pass
    proc.kill()
    try:
        await asyncio.wait_for(asyncio.gather(past(proc.stdout), past(proc.stderr), proc.wait()), timeout=5)
    except asyncio.TimeoutError:
        logger.warning("an ssh that was stopped has not let go of its pipes")


async def run(host: Dict[str, Any], tier: str, line: str, *, timeout: float = RUN_SECONDS) -> Dict[str, Any]:
    """Run `line` on `host` at `tier`, with a certificate made for this one
    call. Never raises: an `error` says why in words."""
    if tier == "root" and not any_root(host):
        return {"error": f"“{host.get('name')}” does not let a plan run any command as root.", "refused": True, "exit_code": 1}
    if tier == "once":
        if host.get("backend") != "ssh" or not host.get("lent"):
            return {"error": f"Nobody let a plan act as root on “{host.get('name')}”.", "refused": True, "exit_code": 1}
        line = f"@plan {host['lent']} {line}"       # the machine holds it to what this plan was lent
    try:
        kex = await asyncio.to_thread(offered_kex)
        known = _known_hosts_line(host)
    except SSHError as no:
        return {"error": str(no), "exit_code": 1}
    tmp = Path(await asyncio.to_thread(tempfile.mkdtemp, "", "pantheon-ssh-"))
    try:
        os.chmod(tmp, 0o700)
        if host.get("backend") != "tailscale":
            await asyncio.to_thread(_keygen, "-q", "-t", "ed25519", "-N", "", "-C", "pantheon-call",
                                    "-f", str(tmp / "id"))
            public = (tmp / "id.pub").read_text().strip()
            cert = await asyncio.to_thread(sign, public, host, tier)
            (tmp / "id-cert.pub").write_text(cert + "\n")
        (tmp / "known_hosts").write_text(known + "\n")
        argv = _argv(host, tier, tmp, line, kex)
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL, env=_clean_env())
        try:
            out, err = await asyncio.wait_for(_heard(proc), timeout=timeout)
        except SSHError:
            await _end(proc)
            raise
        except asyncio.TimeoutError:
            await _end(proc)
            return {"error": f"“{host['name']}” did not finish within {int(timeout)} seconds.",
                    "exit_code": 124, "timed_out": True}
    except SSHError as no:
        return {"error": str(no), "exit_code": 1}
    except OSError as e:
        return {"error": f"SSH could not start ({type(e).__name__}).", "exit_code": 1}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    stdout = out.decode(errors="replace")
    stderr = err.decode(errors="replace")
    code = proc.returncode
    if code == 255:
        # Cut off once it was signed in, the line may have run there.
        return {"error": _say_failure(code, stderr, host, tier), "exit_code": 1,
                **({"unknown": True} if tier != "diag" and _CUT.search(stderr) else {})}
    if tier in TIERS:
        try:
            answer = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
        except ValueError:
            answer = {}
        if isinstance(answer, dict) and answer:
            if answer.get("allowed") is False:
                return {"error": answer.get("error") or "refused by the host", "refused": True,
                        "exit_code": 1}
            return answer
        what = "the diagnose table" if tier == "diag" else "the change gate"
        return {"error": f"“{host['name']}” did not answer as {what} does; run its setup script there "
                         "again.", "exit_code": 1,
                **({"unknown": True} if tier != "diag" and code > 128 else {})}       # its gate was ended while it worked
    return {"exit_code": code, "output": _truncate(stdout), "stderr": _truncate(stderr)}


# ── the host's setup ─────────────────────────────────────────────────────────

def _diag_source() -> str:
    return (Path(__file__).resolve().parents[1] / "netagent" / "diag.py").read_text(encoding="utf-8")


def _account_and_table(user: str, diag: str, root: bool = False) -> str:
    """The shell lines both setups share: an unprivileged account that may
    read the journal, and the diagnose table installed for it. `root` (`B2902`):
    that table, and no other program, may run as root for the questions it marks;
    without it, a setup run again takes that right away."""
    from netagent.diag import ROOT_MARK
    if root:
        rights = f"""install -d -m 0755 {os.path.dirname(ROOT_MARK)}
cat > /etc/sudoers.d/pantheon-questions.tmp <<'PANTHEON_SUDO_END'
# Pantheon host access (B2902): the questions only root can answer, asked by the table itself.
Defaults!{DIAG_COMMAND} env_reset, secure_path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
{user} ALL=(root) NOPASSWD: {DIAG_COMMAND} --root *
PANTHEON_SUDO_END
chmod 0440 /etc/sudoers.d/pantheon-questions.tmp
if command -v visudo >/dev/null 2>&1; then visudo -cf /etc/sudoers.d/pantheon-questions.tmp; fi
mv /etc/sudoers.d/pantheon-questions.tmp /etc/sudoers.d/pantheon-questions
: > {ROOT_MARK}
"""
    else:
        rights = f"rm -f {ROOT_MARK} /etc/sudoers.d/pantheon-questions\n"
    return f"""if ! id {user} >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/{user} --shell /bin/sh {user}
fi
for g in systemd-journal adm; do
  if getent group "$g" >/dev/null; then usermod -aG "$g" {user}; fi
done

cat > {DIAG_COMMAND} <<'PANTHEON_DIAG_END'
#!/usr/bin/env python3
{diag}
PANTHEON_DIAG_END
chmod 0755 {DIAG_COMMAND}
{rights}"""


_ACCOUNT = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def _source(name: str) -> str:
    return (Path(__file__).resolve().parents[1] / "netagent" / name).read_text(encoding="utf-8")


def _jobs_stay(users: Sequence[str]) -> str:
    """`B3060`. An approved command goes on when its connection ends. Where systemd's logind is
    set to end whatever a login started once it closes, these accounts are left out of that,
    beside those that were already."""
    ask = "busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager"
    return f"""if [ "$({ask} KillUserProcesses 2>/dev/null)" = "b true" ]; then
  kept=$({ask} KillExcludeUsers | cut -d' ' -f3- | tr -d '"')
  for who in {' '.join(users)}; do case " $kept " in *" $who "*) ;; *) kept="$kept $who";; esac; done
  install -d -m 0755 /etc/systemd/logind.conf.d
  printf '[Login]\nKillExcludeUsers=%s\n' "$kept" > /etc/systemd/logind.conf.d/60-pantheon.conf
  systemctl kill -s HUP systemd-logind
fi
"""


#: What a host runs as each change account when it starts: a timer that waited to put a
#: change back ended with the machine, and what it was for is still in its file. The
#: clock may be wrong this early, so none waits longer than the longest there is.
RESUME = f"""import importlib.machinery, importlib.util, json, threading, time
from pathlib import Path
loader = importlib.machinery.SourceFileLoader("pantheon_change", "{CHANGE_COMMAND}")
gate = importlib.util.module_from_spec(importlib.util.spec_from_loader("pantheon_change", loader))
loader.exec_module(gate)
for armed in (Path.home() / gate.GUARD_DIR).glob("*.armed"):
    try:
        ask = json.loads(armed.read_text())
        if ask["until"] > time.time() + gate.GUARD_SECONDS[1]:
            armed.write_text(json.dumps({{**ask, "until": time.time() + gate.GUARD_SECONDS[1]}}))
    except (OSError, ValueError, KeyError, TypeError):
        continue        # half written: its change never ran
gate.resume()
for waiting in threading.enumerate():
    if waiting is not threading.current_thread():
        waiting.join()
"""


def _resume_lines(accounts: Tuple[str, ...]) -> str:
    """The way back of a change survives a restart of the machine in the middle of it."""
    return f"""cat > /usr/local/lib/pantheon/resume.py <<'PANTHEON_LIB_END'
{RESUME}PANTHEON_LIB_END
chmod 0644 /usr/local/lib/pantheon/resume.py
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  cat > /etc/systemd/system/pantheon-resume@.service <<'PANTHEON_UNIT_END'
[Unit]
Description=Put back a change Pantheon (%i) could not confirm before this machine restarted
After=network.target
[Service]
User=%i
ExecStart=/usr/bin/env python3 -I /usr/local/lib/pantheon/resume.py
[Install]
WantedBy=multi-user.target
PANTHEON_UNIT_END
  systemctl daemon-reload
  systemctl enable {' '.join(f'pantheon-resume@{who}.service' for who in accounts)}
else
  install -d -m 0755 /etc/cron.d
  printf '%s\\n' {' '.join(f"'@reboot {who} /usr/bin/env python3 -I /usr/local/lib/pantheon/resume.py'" for who in accounts)} > /etc/cron.d/pantheon-resume
fi
"""


def _gate_lines() -> str:
    """The change gate and its guard, as this Pantheon has them."""
    guard_src, change_src = _source("guard.py"), _source("change.py")
    for text in (guard_src, change_src):
        if "PANTHEON_LIB_END" in text:
            raise SSHError("The change gate cannot be embedded as written.")
    return f"""install -d -m 0755 /etc/pantheon /usr/local/lib/pantheon
cat > /usr/local/lib/pantheon/guard.py <<'PANTHEON_LIB_END'
{guard_src}
PANTHEON_LIB_END
cat > {CHANGE_COMMAND}.new <<'PANTHEON_LIB_END'
#!/usr/bin/env python3
{change_src}
PANTHEON_LIB_END
chmod 0644 /usr/local/lib/pantheon/guard.py
chmod 0755 {CHANGE_COMMAND}.new
mv {CHANGE_COMMAND}.new {CHANGE_COMMAND}
"""


def _change_lines(user: str, elevate: List[str], root: bool = False) -> str:
    """`B2672`. The change account, its gate and what it may run as root:
    shared by both setups. The gate refuses everything while
    /etc/pantheon/hold exists. `root` (`B2731`): the account for approved plans
    too, which may run anything as root; without it, a setup run again takes
    that right away."""
    if elevate:
        rules = ", ".join(e.replace(",", "\\,") for e in elevate)
        sudoers = f"{user} ALL=(root) NOPASSWD: {rules}"
    else:
        sudoers = f"# {user} may run nothing as root: no command is listed for this host."
    if root:
        sudoers += f"\n# {ROOT_USER} runs the plans a person approved, and may run anything.\n{ROOT_USER} ALL=(ALL) NOPASSWD: ALL"
    accounts = "".join(f"""if ! id {who} >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/{who} --shell /bin/sh {who}
fi
""" for who in ((user, ROOT_USER) if root else (user,)))
    return f"""{accounts}{_gate_lines()}cat > /etc/sudoers.d/pantheon-change.tmp <<'PANTHEON_SUDO_END'
# Pantheon host access (B2672): what its accounts may run as root, and nothing else.
{sudoers}
PANTHEON_SUDO_END
chmod 0440 /etc/sudoers.d/pantheon-change.tmp
if command -v visudo >/dev/null 2>&1; then visudo -cf /etc/sudoers.d/pantheon-change.tmp; fi
mv /etc/sudoers.d/pantheon-change.tmp /etc/sudoers.d/pantheon-change
{_jobs_stay((user, ROOT_USER) if root else (user,))}{_resume_lines((user, ROOT_USER) if root else (user,))}rm -f /etc/pantheon/once/*.json /etc/sudoers.d/{ONCE_USER} /etc/ssh/pantheon/principals/{ONCE_USER}
"""


def gate_script(host: Dict[str, Any], plan: str = "", commands: Optional[List[List[str]]] = None, minutes: int = 0) -> str:
    """What runs on a host already set up when a person says yes to more on a plan's card.
    It always brings the change gate there up to date (`B3041`). With `commands` (`B3040`) it
    also lets the account `pantheon-once` run them as root for `minutes`, and nothing else: they
    are written where only root writes, the way in is held to the gate and to that time by the
    host's own `sshd`, and `pantheon-once-end` takes all of it away again."""
    head = f"""#!/bin/sh
# Pantheon host access: {host['name']}. Generated by Pantheon (B3040), run once as root
# after a person said yes to it on a plan's card.
set -eu
umask 022
if [ -e /etc/pantheon/hold ]; then
  echo "This host is held by its owner (/etc/pantheon/hold exists), so nothing was let in or changed." >&2
  exit 96
fi

{_gate_lines()}{_jobs_stay([login(host, 'change')] + ([ROOT_USER] if any_root(host) else []) + ([ONCE_USER] if commands else []))}{_resume_lines(tuple([login(host, 'change')] + ([ROOT_USER] if any_root(host) else []) + ([ONCE_USER] if commands else [])))}"""
    if not commands:
        return head
    if not re.fullmatch(r"[0-9a-f]{32}", plan):
        raise SSHError("That is not a plan's name.")
    who, principals = ONCE_USER, "/etc/ssh/pantheon/principals"
    lent = json.dumps({"plan": plan, "until": "UNTIL", "commands": commands}).replace('"UNTIL"', "@UNTIL@")
    return head + f"""if ! id {who} >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/{who} --shell /bin/sh {who}
fi
began=$(date +%s)
until=$(( began + {int(minutes) * 60} ))
# How a job of it ended is asked by the change account, after all of this is gone.
install -d -m 0711 -o {who} -g "$(id -g {who})" /var/lib/{who}
install -d -m 2750 -o {who} -g "$(id -g {login(host, 'change')})" /var/lib/{who}/.pantheon-guard
install -d -m 0755 /etc/pantheon/once
cat > /etc/pantheon/once/{plan}.tmp <<'PANTHEON_ONCE_END'
{lent}
PANTHEON_ONCE_END
sed "1,1s/@UNTIL@/$until/" /etc/pantheon/once/{plan}.tmp > /etc/pantheon/once/{plan}.new
chown "root:$(id -g {who})" /etc/pantheon/once/{plan}.new
chmod 0640 /etc/pantheon/once/{plan}.new
rm -f /etc/pantheon/once/{plan}.tmp
cat > {ONCE_END} <<'PANTHEON_LIB_END'
#!/bin/sh
# Take back what a person lent one plan (Pantheon, B3040). The last one gone takes the account's way in and its rights with it.
set -eu
case "$1" in *[!0-9a-f]*|"") exit 1;; esac
rm -f "/etc/pantheon/once/$1.json"
if ! ls /etc/pantheon/once/*.json >/dev/null 2>&1; then
  rm -f {principals}/{who} /etc/sudoers.d/{who}
fi
PANTHEON_LIB_END
chmod 0700 {ONCE_END}
latest=$until
for f in /etc/pantheon/once/*.json; do
  [ -f "$f" ] || continue
  t=$(sed -n 's/.*"until": \\([0-9][0-9]*\\).*/\\1/p' "$f")
  if [ "${{t:-0}}" -le "$(date +%s)" ]; then rm -f "$f"; elif [ "$t" -gt "$latest" ]; then latest=$t; fi
done
cat > /etc/sudoers.d/{who}.tmp <<PANTHEON_SUDO_END
# Pantheon host access (B3040): there only while a plan a person let act as root runs.
# What it may run is held by {CHANGE_COMMAND} to the lines in /etc/pantheon/once.
{who} ALL=(ALL) NOTAFTER=$(date -u -d "@$latest" +%Y%m%d%H%M%SZ) NOPASSWD: ALL
PANTHEON_SUDO_END
chmod 0440 /etc/sudoers.d/{who}.tmp
if command -v visudo >/dev/null 2>&1 && ! visudo -cqf /etc/sudoers.d/{who}.tmp >/dev/null 2>&1; then
  sed -i 's/ NOTAFTER=[0-9]*Z//' /etc/sudoers.d/{who}.tmp     # a sudo from before 2017: the way in still ends by then
  visudo -cf /etc/sudoers.d/{who}.tmp
fi
if [ $(( $(date +%s) - began )) -gt {SETUP_SECONDS - 30} ]; then
  rm -f /etc/pantheon/once/{plan}.new /etc/sudoers.d/{who}.tmp
  echo "It took too long, and Pantheon has stopped waiting, so nothing was let in." >&2
  exit 97
fi
mv /etc/sudoers.d/{who}.tmp /etc/sudoers.d/{who}
mv /etc/pantheon/once/{plan}.new /etc/pantheon/once/{plan}.json
cat > {principals}/{who} <<PANTHEON_ONCE_END
command="{forced('once')}",restrict,expiry-time="$(date -d "@$latest" +%Y%m%d%H%M%S)" {principal(host, 'once')}
PANTHEON_ONCE_END
"""


def elevate_of(host: Dict[str, Any]) -> List[str]:
    """What the change account may run as root: the owner's own list, then
    (`B2678`) every line the host's playbooks run as root, with every value
    its lists allow."""
    own = clean_elevate((host.get("options") or {}).get("elevate") or [])
    from src import host_playbooks as P
    return own + [line for line in P.root_lines(host) if line not in own]


def _root_words(host: Dict[str, Any]) -> str:
    """What a setup script says of itself where questions may read as root, and
    where plans may run anything as root."""
    reads = ("\n#  - lets that table, and nothing else, run as root for the questions only root can\n"
             "#    answer (firewall rules, disk health, memory slots). None of them changes anything" if root_reads(host) else "")
    return reads + (f"\n#  - makes the account {ROOT_USER}, which may run ANYTHING as root. Only a plan a\n"
            "#    person approved in Pantheon signs in to it, through the same gate" if any_root(host) else "")


def tailscale_setup_script(host: Dict[str, Any]) -> str:
    """For a host reached by Tailscale SSH: the account the tailnet policy
    maps Pantheon to, and the diagnose table. No CA, no sshd change."""
    user = login(host, "diag")
    change_user = login(host, "change")
    for who in (user, change_user):
        if not _ACCOUNT.match(who) or who in ("root", ROOT_USER, ONCE_USER):
            raise SSHError("The login should be an unprivileged account name, like pantheon-diag.")
    diag = _diag_source()
    return f"""#!/bin/sh
# Pantheon host access over Tailscale SSH: {host['name']}. Run as root there.
# Generated by Pantheon (B2669). Read it first; it changes only what it says.
#
#  - makes the account {user}, unprivileged, and installs the diagnose
#    questions as {DIAG_COMMAND} (netagent/diag.py)
#  - makes the account {change_user} for approved changes, its gate
#    {CHANGE_COMMAND} (refuses all while /etc/pantheon/hold exists), and the
#    sudoers drop-in listing what it may run as root{_root_words(host)}
#  - where this machine ends what a login started once it closes (logind), leaves
#    the jobs of these accounts to run to their end
#  - after a restart, puts back a change that Pantheon had not confirmed
#  - the tailnet policy decides that Pantheon (tag:pantheon) may log in as
#    {user} here; this script does not touch sshd or Tailscale
set -eu
umask 022

{_account_and_table(user, diag, root_reads(host))}
{_change_lines(change_user, elevate_of(host), any_root(host))}
echo "Set up for {host['name']}. Allow tag:pantheon as {', '.join((user, change_user) + ((ROOT_USER,) if any_root(host) else ()))} in the tailnet policy, then press Test."
"""


def setup_script(host: Dict[str, Any], origin: str) -> str:
    """The shell script a host's owner runs there as root: the diagnose
    account and its principal, the diagnose table as `pantheon-diag`, the
    CA keys to trust, the revocation list and a timer that keeps it
    current. Nothing here runs on its own; the owner reads it and runs it."""
    ca_lines = trusted_ca_lines()
    if not ca_lines:
        raise SSHError("No SSH certificate authority is set up. An admin sets one up in Settings → "
                       "Host access → SSH first.")
    token = _krl_token()
    krl_url = f"{origin.rstrip('/')}/api/hosts/ssh/krl/{token}"
    krl_b64 = base64.b64encode(krl()).decode()
    diag = _diag_source()
    if "PANTHEON_DIAG_END" in diag:
        raise SSHError("The diagnose table cannot be embedded as written.")
    ca_text = "\n".join(ca_lines)
    root_file = f"/etc/ssh/pantheon/principals/{ROOT_USER}"
    root_principal = (f"printf '%s\\n' '{principal(host, 'root')}' > {root_file}" if any_root(host) else f"rm -f {root_file}")
    return f"""#!/bin/sh
# Pantheon host access: {host['name']}. Run as root on that machine.
# Generated by Pantheon (B2663). Read it first; it changes only what it says.
#
#  - makes the account {DIAG_USER}, which can run nothing but the diagnose
#    questions (the certificate carries force-command={DIAG_COMMAND})
#  - installs those questions as {DIAG_COMMAND} (netagent/diag.py)
#  - trusts Pantheon's SSH certificate authority for that account only,
#    through the principal {principal(host, 'diag')}
#  - makes the account {CHANGE_USER} for changes a person approved, whose
#    certificate forces {CHANGE_COMMAND}: it refuses everything while
#    /etc/pantheon/hold exists, asks the compiled guard, and may run as root
#    only what /etc/sudoers.d/pantheon-change lists{_root_words(host)}
#  - where this machine ends what a login started once it closes (logind), leaves
#    the jobs of these accounts to run to their end
#  - after a restart, puts back a change that Pantheon had not confirmed
#  - installs the revocation list, and a timer that fetches it every 5 minutes
set -eu
umask 022

install -d -m 0755 /etc/ssh/pantheon /etc/ssh/pantheon/principals
cat > /etc/ssh/pantheon/user_ca.pub <<'PANTHEON_CA_END'
{ca_text}
PANTHEON_CA_END

{_account_and_table(DIAG_USER, diag, root_reads(host))}
printf '%s\\n' '{principal(host, 'diag')}' > /etc/ssh/pantheon/principals/{DIAG_USER}
{_change_lines(CHANGE_USER, elevate_of(host), any_root(host))}
printf '%s\\n' '{principal(host, 'change')}' > /etc/ssh/pantheon/principals/{CHANGE_USER}
{root_principal}

printf '%s' '{krl_b64}' | base64 -d > /etc/ssh/pantheon/revoked.krl

cat > /etc/ssh/sshd_config.d/60-pantheon.conf <<'PANTHEON_SSHD_END'
# Pantheon host access (B2663). Certificates from Pantheon's CA, for the
# principals listed per account in /etc/ssh/pantheon/principals, and none
# that the revocation list names.
TrustedUserCAKeys /etc/ssh/pantheon/user_ca.pub
AuthorizedPrincipalsFile /etc/ssh/pantheon/principals/%u
RevokedKeys /etc/ssh/pantheon/revoked.krl
PANTHEON_SSHD_END

cat > /usr/local/sbin/pantheon-krl <<'PANTHEON_KRL_END'
#!/bin/sh
# Fetch Pantheon's SSH revocation list; keep the old one if the fetch fails.
set -eu
tmp=$(mktemp /etc/ssh/pantheon/revoked.krl.XXXXXX)
if curl -fsS --max-time 20 -o "$tmp" '{krl_url}' && [ -s "$tmp" ]; then
  chmod 0644 "$tmp"; mv "$tmp" /etc/ssh/pantheon/revoked.krl
else
  rm -f "$tmp"
fi
PANTHEON_KRL_END
chmod 0700 /usr/local/sbin/pantheon-krl
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  cat > /etc/systemd/system/pantheon-krl.service <<'PANTHEON_UNIT_END'
[Unit]
Description=Fetch Pantheon's SSH revocation list
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/pantheon-krl
PANTHEON_UNIT_END
  cat > /etc/systemd/system/pantheon-krl.timer <<'PANTHEON_TIMER_END'
[Unit]
Description=Fetch Pantheon's SSH revocation list every 5 minutes
[Timer]
OnBootSec=1min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
PANTHEON_TIMER_END
  systemctl daemon-reload
  systemctl enable --now pantheon-krl.timer
else
  install -d -m 0755 /etc/cron.d
  echo '*/5 * * * * root /usr/local/sbin/pantheon-krl' > /etc/cron.d/pantheon-krl
fi

sshd -t
if command -v systemctl >/dev/null 2>&1; then
  systemctl reload ssh 2>/dev/null || systemctl reload sshd
else
  service ssh reload 2>/dev/null || service sshd reload
fi
echo "Pantheon host access is set up for {host['name']}. Press Test in Settings -> Host access."
"""
