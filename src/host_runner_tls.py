# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2666`. The TLS end of the outbound runner, in a process of its own.

Host-access phase H3. A runner on a host dials Pantheon; this process takes
that connection, holds it to mutual TLS 1.3 with ML-DSA-65 certificates issued
by Pantheon's runner CA, and passes the bytes to Pantheon on loopback with
the certificate's name and serial in front. It knows nothing else: no
database, no settings, no secret but the server key it is handed.

**Why a process of its own.** The owner, 2026-12-20: *"All encryption should
incorporate post-quantum"*. Python 3.14's `ssl` cannot choose key-exchange
groups (`SSLContext.set_groups` arrives in 3.15), and OpenSSL 3.5 offers
X25519MLKEM768 first but still accepts plain X25519. The only way to *require*
the hybrid group today is OpenSSL's own configuration, which is process-wide.
Pantheon's process makes other TLS connections that must not be narrowed, so
this one runs apart with `OPENSSL_CONF` naming `Groups = X25519MLKEM768`,
written by `src/host_runner.py`, and refuses to start without it. A runner
that cannot agree to ML-KEM fails the handshake; it is never reached over a
classical exchange. On 3.15 `set_groups` is used as well.

Stdlib only, run with `python -I`. Its standard input carries one line, the
relay's secret, so nothing secret is in its arguments or environment.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import ssl
import sys

HYBRID_GROUP = "X25519MLKEM768"
HEADER_LIMIT = 4096
IDLE_SECONDS = 120


def _context(cert: str, ca: str) -> ssl.SSLContext:
    if ssl.OPENSSL_VERSION_INFO < (3, 5):
        raise SystemExit(f"{ssl.OPENSSL_VERSION} has no ML-KEM or ML-DSA; the runner listener needs OpenSSL 3.5.")
    if not os.environ.get("OPENSSL_CONF"):
        raise SystemExit("OPENSSL_CONF is not set, so ML-KEM cannot be required; not listening.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(cert)
    ctx.load_verify_locations(ca)
    if hasattr(ctx, "set_groups"):  # Python 3.15
        ctx.set_groups([HYBRID_GROUP])
    return ctx


def _peer(writer: asyncio.StreamWriter) -> dict:
    cert = writer.get_extra_info("peercert") or {}
    cn = ""
    for rdn in cert.get("subject") or ():
        for key, value in rdn:
            if key == "commonName":
                cn = value
    return {"cn": cn, "serial": str(cert.get("serialNumber") or "")}


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await asyncio.wait_for(reader.read(65536), timeout=IDLE_SECONDS)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError, ssl.SSLError):
        # One side closed, went quiet or broke TLS: closing the other is the
        # whole of what this pipe can do about it, and Pantheon logs the end.
        pass
    finally:
        try:
            writer.close()
        except Exception:  # noqa: BLE001 — closing a closed stream
            pass


def _handler(relay_host: str, relay_port: int, secret: str):
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = _peer(writer)
        if not peer["cn"] or not peer["serial"]:
            writer.close()
            return
        try:
            up_reader, up_writer = await asyncio.open_connection(relay_host, relay_port)
        except OSError:
            writer.close()
            return
        header = dict(peer, secret=secret, address=str((writer.get_extra_info("peername") or ("",))[0]))
        up_writer.write(json.dumps(header).encode() + b"\n")
        await up_writer.drain()
        await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
    return handle


async def _serve(args, secret: str) -> None:
    ctx = _context(args.cert, args.ca)
    server = await asyncio.start_server(_handler(args.relay_host, args.relay_port, secret),
                                        args.bind, args.port, ssl=ctx,
                                        ssl_handshake_timeout=15, limit=HEADER_LIMIT * 16)
    print(json.dumps({"listening": [s.getsockname()[:2] for s in server.sockets],
                      "library": ssl.OPENSSL_VERSION}), flush=True)
    async with server:
        await server.serve_forever()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="host_runner_tls")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--ca", required=True)
    parser.add_argument("--relay-host", default="127.0.0.1")
    parser.add_argument("--relay-port", type=int, required=True)
    args = parser.parse_args(argv)
    secret = sys.stdin.readline().strip()
    if not secret:
        raise SystemExit("no relay secret on standard input")
    asyncio.run(_serve(args, secret))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
