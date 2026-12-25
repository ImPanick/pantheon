# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2628`: Pantheon's TLS connections offer post-quantum key exchange.

The owner, 2026-12-20: *"All encryption should incorporate post-quantum btw...
since pantheon will be able to process confidential/HIPAA."*

The proof is a server that accepts nothing but the hybrid group
X25519MLKEM768 (OpenSSL's own configuration, `Groups`, set for that process
alone): a client that completes a handshake with it offered ML-KEM. A client
held to X25519 fails against the same server, so the test can fail. Both ends
of the workstation link are checked, and nothing in the product may narrow
the groups OpenSSL offers by default.

The handshakes need OpenSSL 3.5 or later in this interpreter, which the image
has. An interpreter on an older OpenSSL skips them and says so; Admin > Keys
says the same thing to the person running it.
"""
from __future__ import annotations

import os
import re
import socket
import ssl
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from src import pq_tls
from workstation import install
from workstation import protocol as P

ROOT = Path(__file__).resolve().parents[1]

needs_ml_kem = pytest.mark.skipif(
    not P.hybrid_key_exchange(),
    reason=f"{ssl.OPENSSL_VERSION} offers no ML-KEM; the image's OpenSSL 3.5 does")

_ONLY_HYBRID = textwrap.dedent("""\
    openssl_conf = openssl_init
    [openssl_init]
    ssl_conf = ssl_sect
    [ssl_sect]
    system_default = system_default_sect
    [system_default_sect]
    Groups = X25519MLKEM768
    """)

_SERVER = textwrap.dedent("""\
    import socket, ssl, sys
    sys.path.insert(0, sys.argv[1])
    cert, key, port_file, kind = sys.argv[2:6]
    if kind == "agentd":
        from workstation.agentd import server_context
        ctx = server_context(cert, key)
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(4)
    open(port_file, "w").write(str(s.getsockname()[1]))
    while True:
        c, _ = s.accept()
        try:
            t = ctx.wrap_socket(c, server_side=True)
            t.sendall(b"ok")
            t.close()
        except (ssl.SSLError, OSError):
            c.close()
    """)


@pytest.fixture(scope="module")
def cert(tmp_path_factory):
    root = tmp_path_factory.mktemp("pq-cert")
    plan = install.Plan(dry_run=False, root=root)
    pin = install.make_certificate(plan, ["127.0.0.1"])
    return (plan.path(install.TLS_DIR / "cert.pem"), plan.path(install.TLS_DIR / "key.pem"), pin)


def _serve(tmp: Path, cert, kind: str, only_hybrid: bool):
    script = tmp / f"serve_{kind}_{int(only_hybrid)}.py"
    script.write_text(_SERVER)
    port_file = tmp / f"port_{kind}_{int(only_hybrid)}"
    env = dict(os.environ)
    if only_hybrid:
        conf = tmp / "only_hybrid.cnf"
        conf.write_text(_ONLY_HYBRID)
        env["OPENSSL_CONF"] = str(conf)
    proc = subprocess.Popen([sys.executable, str(script), str(ROOT), str(cert[0]), str(cert[1]),
                             str(port_file), kind], env=env)
    for _ in range(100):
        if port_file.exists() and port_file.read_text():
            return proc, int(port_file.read_text())
        time.sleep(0.05)
    proc.kill()
    raise AssertionError("the test server did not start")


def _handshake(ctx: ssl.SSLContext, port: int) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as raw:
        with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as t:
            return t.recv(2)


@pytest.fixture
def hybrid_only_server(tmp_path, cert):
    proc, port = _serve(tmp_path, cert, "plain", only_hybrid=True)
    yield port
    proc.kill()
    proc.wait()


@needs_ml_kem
def test_a_default_client_offers_ml_kem(hybrid_only_server, cert):
    ctx = ssl.create_default_context(cafile=str(cert[0]))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    assert _handshake(ctx, hybrid_only_server) == b"ok"


@needs_ml_kem
def test_a_client_held_to_x25519_is_refused_so_this_test_can_fail(hybrid_only_server, cert):
    ctx = ssl.create_default_context(cafile=str(cert[0]))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ecdh_curve("X25519")
    with pytest.raises(ssl.SSLError):
        _handshake(ctx, hybrid_only_server)


@needs_ml_kem
def test_the_shared_outbound_context_offers_ml_kem(hybrid_only_server, cert, monkeypatch):
    """`tls_overrides` is the context model, mail and fetch clients share when
    an extra CA bundle is set; with none, httpx builds the default, above."""
    from src import tls_overrides
    monkeypatch.setattr(tls_overrides, "_extra_bundle_path", str(cert[0]), raising=False)
    ctx = tls_overrides._build_ssl_context()
    assert ctx is not None
    assert _handshake(ctx, hybrid_only_server) == b"ok"


@needs_ml_kem
def test_the_pinned_workstation_client_offers_ml_kem(hybrid_only_server, cert):
    from src import workstation_client as wc
    ctx = wc._pinned_context(wc.normalise_pin(cert[2]))
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_3
    assert _handshake(ctx, hybrid_only_server) == b"ok"


@needs_ml_kem
def test_the_workstation_daemon_accepts_ml_kem_and_only_tls_1_3(tmp_path, cert, monkeypatch):
    proc, port = _serve(tmp_path, cert, "agentd", only_hybrid=False)
    try:
        conf = tmp_path / "client_only_hybrid.cnf"
        conf.write_text(_ONLY_HYBRID)
        probe = textwrap.dedent(f"""\
            import socket, ssl
            ctx = ssl.create_default_context(cafile={str(cert[0])!r})
            with socket.create_connection(("127.0.0.1", {port}), timeout=5) as raw:
                with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as t:
                    print(t.recv(2).decode(), t.version())
            """)
        out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                             env={**os.environ, "OPENSSL_CONF": str(conf)}, timeout=30)
        assert out.stdout.split() == ["ok", "TLSv1.3"], out.stderr
        old = ssl.create_default_context(cafile=str(cert[0]))
        old.minimum_version = ssl.TLSVersion.TLSv1_2
        old.maximum_version = ssl.TLSVersion.TLSv1_2
        with pytest.raises(ssl.SSLError):
            _handshake(old, port)
    finally:
        proc.kill()
        proc.wait()


def test_nothing_in_the_product_narrows_the_groups_openssl_offers():
    """A group list set anywhere would take ML-KEM off the table for that
    connection. The whole tree is read: its presence anywhere would be wrong —
    except a list that is ML-KEM alone. `B2666`: the runner listener and the
    runner *require* X25519MLKEM768, so every group list they set names that
    group and nothing else, through a constant spelled exactly so."""
    narrowing = re.compile(r"\.set_ecdh_curve\(|\.set_groups\(|^\s*Groups\s*=|ssl_ecdh_curve",
                           re.MULTILINE)
    hits = []
    for top in ("src", "routes", "core", "workstation", "netagent", "companion", "docker",
                "deploy", "app.py", "launcher.py", "Dockerfile"):
        base = ROOT / top
        paths = [base] if base.is_file() else [p for p in base.rglob("*")
                                                if p.is_file() and p.suffix in
                                                {".py", ".sh", ".cnf", ".conf", ".yml", ".yaml", ""}]
        for p in paths:
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            lines = [text[m.start():text.find("\n", m.start())] for m in narrowing.finditer(text)]
            only_ml_kem = ('HYBRID_GROUP = "X25519MLKEM768"' in text
                           and all("HYBRID_GROUP" in line for line in lines))
            if lines and not only_ml_kem:
                hits.append(str(p.relative_to(ROOT)))
    assert hits == []


def test_admin_keys_reports_the_key_exchange_this_interpreter_offers():
    r = pq_tls.report()
    assert r["library"] == ssl.OPENSSL_VERSION
    assert r["hybrid"] is P.hybrid_key_exchange()
    assert r["group"] == ("X25519MLKEM768" if r["hybrid"] else None)


def test_an_openssl_before_3_5_is_not_claimed(monkeypatch):
    monkeypatch.setattr(ssl, "OPENSSL_VERSION", "OpenSSL 3.0.13 30 Jan 2024")
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", (3, 0, 0, 13, 0))
    monkeypatch.delattr(ssl.SSLContext, "get_groups", raising=False)
    assert P.hybrid_key_exchange() is False
    monkeypatch.setattr(ssl, "OPENSSL_VERSION", "LibreSSL 4.1.0")
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", (4, 1, 0, 0, 0))
    assert P.hybrid_key_exchange() is False
