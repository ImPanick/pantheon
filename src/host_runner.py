# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2666`–`B2667`. The outbound runner: a host that dials Pantheon.

Host-access phase H3 (`pantheon/host-access/plan.md`). The owner, 2026-12-19,
on the plan's three ways in: *"Why not options for all 3?"*; 2026-12-22:
*"Knock them out"*; 2026-12-20: *"All encryption should incorporate
post-quantum"*.

A host behind NAT, or one whose owner will not open a port to it, runs
`python -m netagent.runner`, which connects out to Pantheon and waits for
questions. Nothing listens on the host.

**Trust.** Pantheon keeps a runner CA, an ML-DSA-65 key (FIPS 204) sealed with
the install key. Enrolling a host issues it a key and certificate (ML-DSA-65,
`CN=runner-<host id>`, one year) in a bundle shown once; its serial is kept on
the host's row, so enrolling again or removing the host refuses the old
certificate at once. The listener's own certificate is issued by the same CA
for the name `pantheon-runner`, and the runner trusts that CA and nothing
else. Both ends need OpenSSL 3.5; both require ML-KEM key exchange, the
listener through `src/host_runner_tls.py` (a process of its own, because
requiring a group needs OpenSSL's process-wide configuration until Python
3.15) and the runner the same way on its side.

**What a runner does.** Only the diagnose table (`netagent/diag.py`), checked
on the host: Pantheon sends a verb and a word, never a command. Its owner can
hold it (`--hold`): it stays connected and refuses every question.

**The queue.** A question is a `host_jobs` row, so any copy of Pantheon can
ask and the copy the runner is connected to answers; `host_runner_links`
says whether a runner is connected now.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

HYBRID_GROUP = "X25519MLKEM768"
SERVER_NAME = "pantheon-runner"
CLIENT_DAYS = 365
SERVER_DAYS = 730
CA_YEARS = 10
ASK_SECONDS = 75          # a question unanswered this long is given up
CHANGE_SECONDS = 330      # a change may run five minutes on the host
SEEN_SECONDS = 60         # a runner not heard from this long is not connected
PING_SECONDS = 20
RECHECK_SECONDS = 5       # how often a connection's host is read again
JOB_DAYS = 1

ENV_PORT = "PANTHEON_RUNNER_PORT"
ENV_ADDRESS = "PANTHEON_RUNNER_ADDRESS"

CA_KEY_SETTING = "host_runner_ca_key"       # sealed PEM
CA_CERT_SETTING = "host_runner_ca_cert"     # PEM
SERVER_SETTING = "host_runner_server"       # sealed PEM: key then certificate

_CN = re.compile(r"^runner-([A-Za-z0-9_-]{1,64})$")


class RunnerError(Exception):
    """A refusal, in words a person reads."""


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


# ── certificates ─────────────────────────────────────────────────────────────

def _x509():
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import mldsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    return x509, serialization, mldsa, ExtendedKeyUsageOID, NameOID


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _name(cn: str):
    x509, _, _, _, NameOID = _x509()
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Pantheon"),
                      x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _key_pem(key) -> str:
    _, serialization, _, _, _ = _x509()
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def _cert_pem(cert) -> str:
    _, serialization, _, _, _ = _x509()
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def _key_usage(*, ca: bool):
    x509, *_ = _x509()
    return x509.KeyUsage(digital_signature=True, key_cert_sign=ca, crl_sign=ca, content_commitment=False,
                         key_encipherment=False, data_encipherment=False, key_agreement=False,
                         encipher_only=False, decipher_only=False)


def ensure_ca() -> None:
    """The runner CA and the listener's certificate, made once. Sync."""
    x509, _, mldsa, EKU, _ = _x509()
    if _sealed(CA_KEY_SETTING) and _setting(CA_CERT_SETTING) and _sealed(SERVER_SETTING):
        return
    now = _now()
    ca_key = mldsa.MLDSA65PrivateKey.generate()
    ca = (x509.CertificateBuilder().subject_name(_name("Pantheon runner CA"))
          .issuer_name(_name("Pantheon runner CA")).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number())
          .not_valid_before(now - _dt.timedelta(minutes=5))
          .not_valid_after(now + _dt.timedelta(days=365 * CA_YEARS))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(_key_usage(ca=True), critical=True)
          .sign(ca_key, None))
    server_key = mldsa.MLDSA65PrivateKey.generate()
    server = (x509.CertificateBuilder().subject_name(_name(SERVER_NAME)).issuer_name(ca.subject)
              .public_key(server_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - _dt.timedelta(minutes=5))
              .not_valid_after(now + _dt.timedelta(days=SERVER_DAYS))
              .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(_key_usage(ca=False), critical=True)
              .add_extension(x509.ExtendedKeyUsage([EKU.SERVER_AUTH]), critical=False)
              .add_extension(x509.SubjectAlternativeName([x509.DNSName(SERVER_NAME)]), critical=False)
              .sign(ca_key, None))
    _save(**{CA_KEY_SETTING: _seal(_key_pem(ca_key)), CA_CERT_SETTING: _cert_pem(ca),
             SERVER_SETTING: _seal(_key_pem(server_key) + _cert_pem(server))})


def _ca() -> Tuple[Any, Any]:
    x509, serialization, _, _, _ = _x509()
    ensure_ca()
    key = serialization.load_pem_private_key(_sealed(CA_KEY_SETTING).encode(), password=None)
    cert = x509.load_pem_x509_certificate(str(_setting(CA_CERT_SETTING)).encode())
    return key, cert


def ca_fingerprint() -> str:
    """SHA-256 of the runner CA's certificate, for Settings. Sync."""
    from cryptography.hazmat.primitives import hashes
    _, cert = _ca()
    return cert.fingerprint(hashes.SHA256()).hex(":").upper()


def issue(host: Dict[str, Any]) -> Tuple[str, str, str]:
    """A new key and certificate for `host`: (key PEM, certificate PEM,
    serial as hex). Sync. Saving the serial on the host is what makes it the
    only one honoured."""
    x509, _, mldsa, EKU, _ = _x509()
    ca_key, ca = _ca()
    key = mldsa.MLDSA65PrivateKey.generate()
    serial = x509.random_serial_number()
    now = _now()
    cert = (x509.CertificateBuilder().subject_name(_name(f"runner-{host['id']}")).issuer_name(ca.subject)
            .public_key(key.public_key()).serial_number(serial)
            .not_valid_before(now - _dt.timedelta(minutes=5))
            .not_valid_after(now + _dt.timedelta(days=CLIENT_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_key_usage(ca=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([EKU.CLIENT_AUTH]), critical=False)
            .sign(ca_key, None))
    return _key_pem(key), _cert_pem(cert), format(serial, "x")


def endpoint(origin_host: str) -> str:
    """Where a runner dials: `PANTHEON_RUNNER_ADDRESS` when set (Pantheon as
    the host sees it), else this server's public name and the listener port."""
    explicit = os.environ.get(ENV_ADDRESS, "").strip()
    if explicit:
        return explicit
    port = listen_port()
    if not port:
        raise RunnerError("The runner listener is off. Set PANTHEON_RUNNER_PORT (and publish that port) "
                          "and restart Pantheon.")
    host = (origin_host or "").strip() or "localhost"
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def bundle(host: Dict[str, Any], key_pem: str, cert_pem: str, where: str) -> str:
    """The enrollment file a host's owner copies to the host once."""
    return (f"# Pantheon runner enrollment for “{host['name']}”. It holds this host's private key:\n"
            f"# copy it to the host, run `python3 -m netagent.runner --enroll <this file>`, then\n"
            f"# delete it. Enrolling again replaces it and refuses this one.\n"
            f"PANTHEON-RUNNER-ENDPOINT: {where}\n"
            f"PANTHEON-RUNNER-HOST: {host['id']}\n"
            f"{key_pem}{cert_pem}{_setting(CA_CERT_SETTING)}")


def enroll(host: Dict[str, Any], origin_host: str) -> str:
    """Issue `host` a new certificate, make it the only one honoured, and
    return its bundle. Sync."""
    from src import hosts as H
    if host.get("backend") != "runner":
        raise RunnerError("Only a host reached by the runner is enrolled.")
    where = endpoint(origin_host)
    key_pem, cert_pem, serial = issue(host)
    H.set_options(host["id"], {"serial": serial})
    return bundle(host, key_pem, cert_pem, where)


# ── the queue ────────────────────────────────────────────────────────────────

def _db():
    from core.database import SessionLocal
    return SessionLocal()


def _naive_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)


def link(host_id: str) -> Dict[str, Any]:
    """Whether `host_id`'s runner is connected now, and what it said of itself."""
    from core.database import HostRunnerLink
    with _db() as db:
        row = db.get(HostRunnerLink, host_id)
        if row is None:
            return {"connected": False, "seen_at": None, "about": {}}
        fresh = bool(row.seen_at and (_naive_now() - row.seen_at).total_seconds() < SEEN_SECONDS)
        try:
            about = json.loads(row.about or "{}")
        except ValueError:
            about = {}
        return {"connected": bool(row.connected and fresh),
                "seen_at": row.seen_at.isoformat() + "Z" if row.seen_at else None, "about": about}


def _mark(host_id: str, connected: bool, about: Optional[Dict[str, Any]] = None) -> None:
    from core.database import HostRunnerLink
    with _db() as db:
        row = db.get(HostRunnerLink, host_id)
        if row is None:
            row = HostRunnerLink(host_id=host_id)
            db.add(row)
        row.connected = connected
        row.seen_at = _naive_now()
        if about is not None:
            row.about = json.dumps(about)[:4000]
        db.commit()


def _queue(host_id: str, verb: str, arg: str, tier: str = "diag") -> str:
    from core.database import HostJob
    job_id = uuid.uuid4().hex
    with _db() as db:
        cutoff = _naive_now() - _dt.timedelta(days=JOB_DAYS)
        db.query(HostJob).filter(HostJob.created_at < cutoff).delete(synchronize_session=False)
        db.add(HostJob(id=job_id, host_id=host_id, tier=tier, verb=verb, arg=arg, status="queued"))
        db.commit()
    return job_id


def _claim(host_id: str) -> Optional[Dict[str, str]]:
    """The oldest queued question for `host_id`, marked sent, or None. One older
    than its asker waits is left: whoever asked it is gone (a Pantheon that
    stopped), and a change is not made for nobody."""
    from sqlalchemy import and_, or_
    from core.database import HostJob
    since = {tier: _naive_now() - _dt.timedelta(seconds=s) for tier, s in (("diag", ASK_SECONDS), ("change", CHANGE_SECONDS))}
    with _db() as db:
        row = (db.query(HostJob).filter(HostJob.host_id == host_id, HostJob.status == "queued",
                                        or_(HostJob.created_at >= since["diag"],
                                            and_(HostJob.tier == "change", HostJob.created_at >= since["change"])))
               .order_by(HostJob.created_at).first())
        if row is None:
            return None
        taken = (db.query(HostJob).filter(HostJob.id == row.id, HostJob.status == "queued")
                 .update({"status": "sent"}, synchronize_session=False))
        db.commit()
        return {"id": row.id, "tier": row.tier or "diag", "verb": row.verb, "arg": row.arg} if taken else None


def _finish(job_id: str, result: Dict[str, Any]) -> None:
    from core.database import HostJob
    with _db() as db:
        db.query(HostJob).filter(HostJob.id == job_id, HostJob.status != "done").update(
            {"status": "done", "result": json.dumps(result)[:200_000], "finished_at": _naive_now()},
            synchronize_session=False)
        db.commit()


def _result(job_id: str) -> Optional[Dict[str, Any]]:
    from core.database import HostJob
    with _db() as db:
        row = db.get(HostJob, job_id)
        if row is None or row.status != "done":
            return None
        try:
            return json.loads(row.result or "{}")
        except ValueError:
            return {"error": "the runner's answer could not be read", "exit_code": 1}


def _shape(answer: Any) -> Dict[str, Any]:
    """A runner's answer in the shape every backend returns."""
    if not isinstance(answer, dict):
        return {"error": "the runner answered with something that is not an answer", "exit_code": 1}
    if answer.get("allowed") is False:
        return {"error": answer.get("error") or "refused by the host", "refused": True, "exit_code": 1}
    return answer


def _forget(job_id: str) -> None:
    from core.database import HostJob
    with _db() as db:
        db.query(HostJob).filter(HostJob.id == job_id).delete(synchronize_session=False)
        db.commit()


async def run_change(host: Dict[str, Any], command: str, *, timeout: float = CHANGE_SECONDS) -> Dict[str, Any]:
    """`B2672`. One approved change, run by `host`'s runner through its change
    gate (`netagent/change.py`), which it answers only when started with
    `--allow-change`. Never raises."""
    return await run(host, "", command, tier="change", timeout=timeout)


async def run(host: Dict[str, Any], verb: str, arg: str = "", *,
              timeout: float = ASK_SECONDS, tier: str = "diag") -> Dict[str, Any]:
    """Ask `host`'s runner one diagnose question (no verb: its list). Never raises."""
    state = await asyncio.to_thread(link, host["id"])
    if not state["connected"]:
        return {"error": f"“{host['name']}”'s runner is not connected. Start it there with "
                         "`python3 -m netagent.runner`.", "exit_code": 1}
    queued = asyncio.ensure_future(asyncio.to_thread(_queue, host["id"], str(verb or ""), str(arg or ""), tier))
    try:
        job_id = await asyncio.shield(queued)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            answer = await asyncio.to_thread(_result, job_id)
            if answer is not None:
                if tier == "change" and arg.startswith("@"):     # `B3060`: a question about a job, asked for as long as it runs
                    await asyncio.to_thread(_forget, job_id)
                return _shape(answer)
            await asyncio.sleep(0.25)
    except asyncio.CancelledError:
        # Whoever asked stopped waiting: what the runner has not taken yet is
        # withdrawn, so it does not run when a runner comes back.
        await asyncio.shield(asyncio.to_thread(_finish, await queued, {"error": "withdrawn", "exit_code": 1}))
        raise
    await asyncio.to_thread(_finish, job_id, {"error": "no answer", "exit_code": 124})
    return {"error": f"“{host['name']}”'s runner did not answer within {int(timeout)} seconds.",
            "exit_code": 124, "timed_out": True}


# ── a connected runner ───────────────────────────────────────────────────────

def _host_for(cn: str, serial: str) -> Optional[Dict[str, Any]]:
    """The host this certificate is for, if it is still the one honoured."""
    from src import hosts as H
    match = _CN.match(cn or "")
    if not match:
        return None
    host = H.load(match.group(1))
    if not host or host.get("backend") != "runner" or not host.get("enabled"):
        return None
    want = str((host.get("options") or {}).get("serial") or "")
    try:
        return host if want and int(want, 16) == int(serial, 16) else None
    except ValueError:
        return None


async def _line(reader: asyncio.StreamReader, timeout: float) -> Dict[str, Any]:
    raw = await asyncio.wait_for(reader.readline(), timeout=timeout)
    if not raw:
        raise ConnectionError("closed")
    value = json.loads(raw.decode("utf-8", "replace"))
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


async def _send(writer: asyncio.StreamWriter, value: Dict[str, Any]) -> None:
    writer.write(json.dumps(value).encode() + b"\n")
    await writer.drain()


#: The connections open here for each host, oldest first. A runner dials again
#: before the end of its last connection is noticed; the newest one is the one
#: that is asked.
_open: Dict[str, List[object]] = {}
_saying = threading.Lock()


def _say_open(host_id: str, about: Optional[Dict[str, Any]] = None) -> None:
    """Write down whether the host's runner is connected, as it is when this is
    written: one at a time, so a connection that ended a moment ago can't have
    the last word over the one that replaced it."""
    with _saying:
        _mark(host_id, bool(_open.get(host_id)), about)


async def _ask_runner(job: Dict[str, str], reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Any:
    """The runner's answer to `job`; a connection that ends first is said to
    whoever waits, at once: what a change did there is not known."""
    try:
        await _send(writer, {"job": job})
        while True:
            answer = await _line(reader, CHANGE_SECONDS if job.get("tier") == "change" else ASK_SECONDS)
            if answer.get("job") == job["id"]:
                return answer.get("result")
    except (asyncio.TimeoutError, ConnectionError, OSError, ValueError):
        await asyncio.to_thread(_finish, job["id"], {
            "error": "the runner's connection ended before it answered", "exit_code": 1,
            **({"unknown": True} if job.get("tier") == "change" else {})})
        raise


async def _converse(host: Dict[str, Any], peer: Dict[str, str], me: object,
                    reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    hello = await _line(reader, 30)
    about = {k: str(hello.get(k) or "")[:200] for k in ("system", "version", "library")}
    about["held"] = bool(hello.get("held"))
    about["changes"] = bool(hello.get("changes"))
    about["address"] = peer.get("address", "")
    await asyncio.to_thread(_say_open, host["id"], about)
    await _send(writer, {"welcome": host["name"]})
    logger.info("runner for host %r connected from %s", host["name"], about["address"])
    checked = pinged = time.monotonic()
    while True:
        now = time.monotonic()
        if now - checked >= RECHECK_SECONDS:
            if await asyncio.to_thread(_host_for, peer["cn"], peer["serial"]) is None:
                logger.info("runner for host %r: its certificate is no longer honoured", host["name"])
                return
            checked = now
        if reader.at_eof():
            raise ConnectionError("closed")
        job = await asyncio.to_thread(_claim, host["id"]) if _open[host["id"]][-1] is me else None
        if job:
            await asyncio.to_thread(_finish, job["id"], await _ask_runner(job, reader, writer))
            await asyncio.to_thread(_say_open, host["id"])
            continue
        if now - pinged >= PING_SECONDS:
            await _send(writer, {"ping": 1})
            await _line(reader, 15)
            await asyncio.to_thread(_say_open, host["id"])
            pinged = now
        await asyncio.sleep(0.5)


def _relay_handler(secret: str):
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host, me = None, object()
        try:
            header = await _line(reader, 10)
            if not secrets.compare_digest(str(header.get("secret") or ""), secret):
                return
            peer = {k: str(header.get(k) or "") for k in ("cn", "serial", "address")}
            host = await asyncio.to_thread(_host_for, peer["cn"], peer["serial"])
            if host is None:
                logger.info("runner refused: %s (serial %s) is not an enrolled host's current certificate",
                            peer["cn"], peer["serial"][:16])
                await _send(writer, {"refused": "This certificate is not honoured. Enroll the host again."})
                return
            _open.setdefault(host["id"], []).append(me)
            await _converse(host, peer, me, reader, writer)
        except (asyncio.TimeoutError, ConnectionError, OSError, ValueError) as e:
            # The runner went away or spoke out of turn: the connection ends,
            # its link is marked closed below, and it dials again.
            logger.info("runner connection ended: %s", type(e).__name__)
        finally:
            if host is not None:
                left = _open[host["id"]] = [c for c in _open.get(host["id"], ()) if c is not me]
                try:
                    if not left:
                        _open.pop(host["id"])
                        await asyncio.to_thread(_say_open, host["id"])
                except Exception:  # noqa: BLE001 — a closing connection
                    logger.debug("runner link not marked closed", exc_info=True)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass
    return handle


# ── the listener ─────────────────────────────────────────────────────────────

def listen_port() -> int:
    raw = os.environ.get(ENV_PORT, "").strip()
    try:
        port = int(raw) if raw else 0
    except ValueError:
        port = 0
    return port if 0 < port < 65536 else 0


def openssl_conf(path: Path) -> Path:
    """The OpenSSL configuration that requires the hybrid group: TLS 1.3 and
    `Groups = X25519MLKEM768` for every context in the process that reads it."""
    path.write_text("openssl_conf = pantheon_init\n\n[pantheon_init]\nssl_conf = pantheon_ssl\n\n"
                    "[pantheon_ssl]\nsystem_default = pantheon_tls\n\n[pantheon_tls]\n"
                    f"MinProtocol = TLSv1.3\nGroups = {HYBRID_GROUP}\n")
    return path


class Listener:
    """The relay on loopback and the TLS process in front of it, kept running."""

    def __init__(self, port: int, bind: str = "0.0.0.0"):
        self.port, self.bind = port, bind
        self.problem = ""
        self.listening: List[Any] = []
        self._task: Optional[asyncio.Task] = None
        self._relay = None
        self._proc = None
        self._dir: Optional[Path] = None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._keep())

    async def _spawn(self) -> None:
        await asyncio.to_thread(ensure_ca)
        secret = secrets.token_urlsafe(32)
        self._relay = await asyncio.start_server(_relay_handler(secret), "127.0.0.1", 0, limit=1 << 20)
        relay_port = self._relay.sockets[0].getsockname()[1]
        self._dir = Path(tempfile.mkdtemp(prefix="pantheon-runner-"))
        os.chmod(self._dir, 0o700)
        cert = self._dir / "server.pem"
        fd = os.open(cert, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(_sealed(SERVER_SETTING))
        (self._dir / "ca.pem").write_text(str(_setting(CA_CERT_SETTING)))
        conf = openssl_conf(self._dir / "openssl.cnf")
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TZ")}
        env["OPENSSL_CONF"] = str(conf)
        self._proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(Path(__file__).with_name("host_runner_tls.py")),
            "--bind", self.bind, "--port", str(self.port), "--cert", str(cert),
            "--ca", str(self._dir / "ca.pem"), "--relay-port", str(relay_port),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env)
        self._proc.stdin.write(secret.encode() + b"\n")
        await self._proc.stdin.drain()
        self._proc.stdin.close()
        line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=20)
        if not line:
            err = (await self._proc.stderr.read()).decode(errors="replace").strip()
            raise RunnerError(err.splitlines()[-1] if err else "the runner listener stopped as it started")
        self.listening = json.loads(line.decode()).get("listening") or []
        self.problem = ""
        logger.info("runner listener on %s, ML-KEM required", self.listening)

    async def _cleanup(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                self._proc.kill()
        if self._relay is not None:
            self._relay.close()
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
        self._proc = self._relay = self._dir = None

    async def _keep(self) -> None:
        wait = 1.0
        while True:
            try:
                await self._spawn()
                wait = 1.0
                await self._proc.wait()
                err = (await self._proc.stderr.read()).decode(errors="replace").strip()
                self.problem = err.splitlines()[-1] if err else "the runner listener stopped"
            except asyncio.CancelledError:
                await self._cleanup()
                raise
            except Exception as e:  # noqa: BLE001 — say why, wait, try again
                self.problem = str(e) or type(e).__name__
            logger.warning("runner listener: %s; starting again in %.0fs", self.problem, wait)
            await self._cleanup()
            await asyncio.sleep(wait)
            wait = min(wait * 2, 300)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self._cleanup()


_listener: Optional[Listener] = None


async def start() -> Optional[Listener]:
    """At startup: the listener, when `PANTHEON_RUNNER_PORT` names a port."""
    global _listener
    port = listen_port()
    if not port or _listener is not None:
        return _listener
    _listener = Listener(port)
    await _listener.start()
    return _listener


async def stop() -> None:
    global _listener
    if _listener is not None:
        await _listener.stop()
        _listener = None


def state() -> Dict[str, Any]:
    """For Settings → Host access."""
    import ssl
    port = listen_port()
    out = {"port": port, "address": os.environ.get(ENV_ADDRESS, "").strip(),
           "running": bool(_listener and _listener.running),
           "problem": _listener.problem if _listener else "",
           "library": ssl.OPENSSL_VERSION, "library_ok": ssl.OPENSSL_VERSION_INFO >= (3, 5),
           "group": HYBRID_GROUP, "ca_fingerprint": ""}
    if _setting(CA_CERT_SETTING):
        try:
            out["ca_fingerprint"] = ca_fingerprint()
        except Exception:  # noqa: BLE001 — shown, not raised
            out["ca_fingerprint"] = ""
    return out
