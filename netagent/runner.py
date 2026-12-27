# SPDX-License-Identifier: AGPL-3.0-or-later
"""The runner: a host that dials Pantheon and answers its diagnose questions.

`B2667`, host-access phase H3. For a host behind NAT, or one whose owner will
not open a port to it: nothing listens here. It connects out to Pantheon's
runner listener, proves who it is with the certificate Pantheon issued when
the host was enrolled, and answers questions from the diagnose table
(`netagent/diag.py`), which this host checks itself. Pantheon sends a verb
and at most one word, never a command.

    python3 -m netagent.runner --enroll pantheon-runner-r430.txt   # once
    python3 -m netagent.runner                                     # then keep it running
    python3 -m netagent.runner --hold                              # connected, refusing everything

**Post-quantum or nothing.** The owner, 2026-12-20: *"All encryption should
incorporate post-quantum"*. The certificates are ML-DSA-65 and the key
exchange must be X25519MLKEM768, so this needs OpenSSL 3.5 (Debian 13, Ubuntu
26.04, RHEL 10, Homebrew's python@3.14 and later). Python 3.14 cannot choose
the key-exchange group, so the runner starts itself again with an OpenSSL
configuration that allows that group and no other; a Pantheon that cannot
agree to it fails the handshake instead of being reached classically. A host
with an older OpenSSL is told so and pointed at the SSH way in.

Standard library only, like the rest of this package.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional

from netagent import change, diag

VERSION = "1"
SERVER_NAME = "pantheon-runner"
HYBRID_GROUP = "X25519MLKEM768"
MARK = "PANTHEON_RUNNER_PQ"
DEFAULT_STATE = Path.home() / ".pantheon-runner"
READ_SECONDS = 90

_PEM = re.compile(r"-----BEGIN ([A-Z ]+)-----\s.*?-----END \1-----\s*", re.S)


class RunnerExit(SystemExit):
    pass


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def enroll(bundle_path: Path, state: Path) -> Dict[str, str]:
    """Keep what the enrollment file holds in `state`, readable only by this
    account. The file itself is the owner's to delete."""
    text = Path(bundle_path).read_text(encoding="utf-8")
    fields = dict(re.findall(r"^PANTHEON-RUNNER-([A-Z]+):\s*(\S+)\s*$", text, re.M))
    blocks = [m.group(0).strip() + "\n" for m in _PEM.finditer(text)]
    keys = [b for b in blocks if "PRIVATE KEY" in b.splitlines()[0]]
    certs = [b for b in blocks if "CERTIFICATE" in b.splitlines()[0]]
    if not fields.get("ENDPOINT") or not fields.get("HOST") or len(keys) != 1 or len(certs) != 2:
        raise RunnerExit("That is not a Pantheon runner enrollment file. Enroll the host again in "
                         "Settings → Host access and copy the whole file.")
    state.mkdir(parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    _write_private(state / "runner.pem", keys[0] + certs[0])
    _write_private(state / "ca.pem", certs[1])
    _write_private(state / "runner.json", json.dumps({"endpoint": fields["ENDPOINT"],
                                                      "host": fields["HOST"]}))
    return {"endpoint": fields["ENDPOINT"], "host": fields["HOST"]}


def _openssl_conf(state: Path) -> Path:
    path = state / "openssl.cnf"
    _write_private(path, "openssl_conf = pantheon_init\n\n[pantheon_init]\nssl_conf = pantheon_ssl\n\n"
                         "[pantheon_ssl]\nsystem_default = pantheon_tls\n\n[pantheon_tls]\n"
                         f"MinProtocol = TLSv1.3\nGroups = {HYBRID_GROUP}\n")
    return path


def check_library() -> None:
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        raise RunnerExit(f"This Python uses {ssl.OPENSSL_VERSION}, which has no ML-KEM or ML-DSA. The "
                         "runner needs OpenSSL 3.5 or later; on this host, reach it by SSH instead "
                         "(Settings → Host access).")


def _context(state: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_verify_locations(str(state / "ca.pem"))
    ctx.load_cert_chain(str(state / "runner.pem"))
    if hasattr(ctx, "set_groups"):  # Python 3.15
        ctx.set_groups([HYBRID_GROUP])
    return ctx


def _split(endpoint: str):
    host, _, port = endpoint.rpartition(":")
    return host.strip("[]"), int(port)


def answer(job: Dict[str, str], *, held: bool, allow_change: bool = False) -> Dict[str, object]:
    """One question, answered from the table on this host; or, started with
    `--allow-change`, one change a person approved, through the change gate
    (`netagent/change.py`: the hold file, the guard, then the command)."""
    if held:
        return {"allowed": False, "error": "This host's runner is held by its owner; it answers nothing."}
    if job.get("tier") == "change":
        if not allow_change:
            return {"allowed": False, "error": "This host's runner was not started with --allow-change, "
                                               "so it makes no change; it only answers diagnose questions."}
        return change.run(str(job.get("arg") or ""))
    verb = str(job.get("verb") or "")
    if not verb:
        return {"verbs": diag.verbs()}
    return diag.run(verb, str(job.get("arg") or ""))


def session(state: Path, *, held: bool, allow_change: bool = False, log=print) -> None:
    """One connection, until it closes."""
    about = json.loads((state / "runner.json").read_text())
    host, port = _split(about["endpoint"])
    raw = socket.create_connection((host, port), timeout=20)
    sock = _context(state).wrap_socket(raw, server_hostname=SERVER_NAME)
    sock.settimeout(READ_SECONDS)
    stream = sock.makefile("rwb")
    try:
        hello = {"hello": VERSION, "system": platform.system(), "version": platform.release(),
                 "library": ssl.OPENSSL_VERSION, "held": held, "changes": allow_change}
        stream.write(json.dumps(hello).encode() + b"\n")
        stream.flush()
        for raw_line in stream:
            message = json.loads(raw_line.decode("utf-8", "replace"))
            if "refused" in message:
                raise RunnerExit(f"Pantheon refused this runner: {message['refused']}")
            if "welcome" in message:
                log(f"connected to Pantheon as “{message['welcome']}”" + (" (held)" if held else ""))
                continue
            if "ping" in message:
                reply = {"pong": 1}
            elif "job" in message and isinstance(message["job"], dict):
                job = message["job"]
                reply = {"job": job.get("id"), "result": answer(job, held=held, allow_change=allow_change)}
            else:
                continue
            stream.write(json.dumps(reply).encode() + b"\n")
            stream.flush()
            if (reply.get("result") or {}).get("seconds"):
                # `B2728`. A change that is waiting to be kept: dial again, so
                # keeping it proves a new connection still gets out, not that
                # this old one was left standing.
                return
    finally:
        try:
            stream.close()
            sock.close()
        except OSError:
            pass  # already closed by the other end; the caller dials again


def serve(state: Path, *, held: bool, allow_change: bool = False, once: bool = False) -> int:
    wait = 1.0
    if allow_change:
        change.resume()
    while True:
        started = time.monotonic()
        try:
            session(state, held=held, allow_change=allow_change)
            print("Pantheon closed the connection", file=sys.stderr, flush=True)
        except RunnerExit:
            raise
        except ssl.SSLError as e:
            print(f"TLS refused: {e.reason or e}. Both ends need OpenSSL 3.5 and ML-KEM; "
                  "if this host was enrolled again, enroll this runner with the new file.",
                  file=sys.stderr, flush=True)
        except (OSError, ValueError) as e:
            print(f"Pantheon did not answer: {e}", file=sys.stderr, flush=True)
        if once:
            return 1
        if time.monotonic() - started > 60:
            wait = 1.0
        time.sleep(wait)
        wait = min(wait * 2, 60)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m netagent.runner",
                                     description="Answer Pantheon's diagnose questions over a connection out.")
    parser.add_argument("--enroll", metavar="FILE", help="the enrollment file from Settings → Host access")
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE))
    parser.add_argument("--hold", action="store_true", help="stay connected and refuse every question")
    parser.add_argument("--allow-change", action="store_true",
                        help="run changes a person approved in Pantheon, through the change gate "
                             "(refused while /etc/pantheon/hold exists)")
    parser.add_argument("--once", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    state = Path(args.state_dir).expanduser()
    check_library()
    if args.enroll:
        about = enroll(Path(args.enroll), state)
        print(f"Enrolled as host {about['host']}, dialling {about['endpoint']}. Delete {args.enroll} now, "
              "then run python3 -m netagent.runner.")
        return 0
    if not (state / "runner.json").exists():
        raise RunnerExit("This host is not enrolled. Run python3 -m netagent.runner --enroll FILE first.")
    if os.environ.get(MARK) != "1":  # env-spelling: our own marker, set to "1" just below
        # Start again with OpenSSL configured to allow only the hybrid group.
        env = dict(os.environ, OPENSSL_CONF=str(_openssl_conf(state)), **{MARK: "1"})
        return subprocess.call([sys.executable, "-m", "netagent.runner", *(argv if argv is not None
                                                                         else sys.argv[1:])], env=env)
    return serve(state, held=args.hold, allow_change=args.allow_change, once=args.once)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
