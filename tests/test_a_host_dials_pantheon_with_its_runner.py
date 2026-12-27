# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2666`–`B2668` — a host reached by an outbound runner (host-access phase H3).

The owner, 2026-12-19: *"Why not options for all 3?"*; 2026-12-22: *"Knock
them out"*; 2026-12-20: *"All encryption should incorporate post-quantum"*.

**Measured before this file:** every way in needed Pantheon to reach the host
(the network agent's port, or SSH). A host behind NAT, or one whose owner
would not open a port, could not be asked anything.

Driven: the real listener (its TLS process with the OpenSSL configuration
that requires X25519MLKEM768), the real `python3 -m netagent.runner` enrolled
from a real bundle, real ML-DSA-65 certificates, and a real SQLite queue.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from netagent import diag as D
from netagent import runner as NR
from src import host_runner as R
from src import hosts as H

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(ssl.OPENSSL_VERSION_INFO < (3, 5),
                                reason="ML-KEM and ML-DSA need OpenSSL 3.5")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    kept: dict = {}
    monkeypatch.setattr(R, "_setting", lambda key, default=None: kept.get(key, default))
    monkeypatch.setattr(R, "_save", lambda **values: kept.update(values))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__, cdb.HostJob.__table__,
                                                 cdb.HostRunnerLink.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: user in ("ada", "root"))
    port = _free_port()
    monkeypatch.setenv(R.ENV_PORT, str(port))
    monkeypatch.delenv(R.ENV_ADDRESS, raising=False)
    kept["port"] = port
    return kept


class Loop:
    """An event loop on a thread of its own, as the app's is."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def __call__(self, coro, timeout=120):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


@pytest.fixture
def listening(world):
    loop = Loop()
    listener = R.Listener(world["port"], bind="127.0.0.1")
    loop(listener.start())
    for _ in range(100):
        if listener.running and listener.listening:
            break
        time.sleep(0.1)
    assert listener.running, listener.problem
    yield loop
    loop(listener.stop())
    loop.close()


@pytest.fixture
def runners(tmp_path):
    procs = []

    def start(state, *extra):
        p = subprocess.Popen([sys.executable, "-m", "netagent.runner", "--state-dir", str(state), *extra],
                             cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        procs.append(p)
        return p
    yield start
    for p in procs:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def _enrolled(tmp_path, name="r430", owner="ada"):
    host = H.save_host({"name": name, "backend": "runner", "owner": owner})
    text = R.enroll(host, "127.0.0.1")
    bundle = tmp_path / f"{name}.txt"
    bundle.write_text(text)
    state = tmp_path / f"state-{name}"
    done = subprocess.run([sys.executable, "-m", "netagent.runner", "--enroll", str(bundle),
                           "--state-dir", str(state)], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return H.load(host["id"]), text, state


def _wait_connected(host_id, connected=True, seconds=20):
    for _ in range(int(seconds * 10)):
        if R.link(host_id)["connected"] is connected:
            return True
        time.sleep(0.1)
    return False


# ── the certificates ─────────────────────────────────────────────────────────

def test_the_ca_and_every_certificate_are_ml_dsa_65(world, tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import mldsa
    host = H.save_host({"name": "r430", "backend": "runner", "owner": "ada"})
    text = R.enroll(host, "pantheon.lan")
    blocks = [b for b in text.split("-----END") if "BEGIN CERTIFICATE" in b]
    assert len(blocks) == 2
    client = x509.load_pem_x509_certificate(text[text.index("-----BEGIN CERTIFICATE"):].encode())
    assert isinstance(client.public_key(), mldsa.MLDSA65PublicKey)
    assert client.subject.rfc4514_string().endswith(f"CN=runner-{host['id']}") or \
        f"CN=runner-{host['id']}" in client.subject.rfc4514_string()
    assert format(client.serial_number, "x") == H.load(host["id"])["options"]["serial"]
    assert (client.not_valid_after_utc - client.not_valid_before_utc).days <= R.CLIENT_DAYS + 1
    ca = x509.load_pem_x509_certificate(str(world[R.CA_CERT_SETTING]).encode())
    assert isinstance(ca.public_key(), mldsa.MLDSA65PublicKey)
    assert f"PANTHEON-RUNNER-ENDPOINT: pantheon.lan:{world['port']}" in text
    assert world[R.CA_KEY_SETTING].startswith("enc:") and world[R.SERVER_SETTING].startswith("enc:")
    assert "PRIVATE KEY" not in world[R.CA_KEY_SETTING]


def test_enrolling_again_makes_the_old_certificate_worthless(world):
    host = H.save_host({"name": "r430", "backend": "runner", "owner": "ada"})
    R.enroll(host, "x")
    first = H.load(host["id"])["options"]["serial"]
    R.enroll(host, "x")
    second = H.load(host["id"])["options"]["serial"]
    assert first != second
    assert R._host_for(f"runner-{host['id']}", first) is None
    assert R._host_for(f"runner-{host['id']}", second.upper())["id"] == host["id"]
    assert R._host_for("runner-someone-else", second) is None
    H.save_host({"enabled": False}, host["id"])
    assert R._host_for(f"runner-{host['id']}", second) is None


def test_with_the_listener_off_enrolling_says_how_to_turn_it_on(world, monkeypatch):
    monkeypatch.delenv(R.ENV_PORT)
    host = H.save_host({"name": "r430", "backend": "runner", "owner": "ada"})
    with pytest.raises(R.RunnerError, match="PANTHEON_RUNNER_PORT"):
        R.enroll(host, "x")
    monkeypatch.setenv(R.ENV_ADDRESS, "203.0.113.9:443")
    assert "PANTHEON-RUNNER-ENDPOINT: 203.0.113.9:443" in R.enroll(host, "x")


def test_a_runner_host_keeps_no_address_or_secret(world):
    saved = H.save_host({"name": "r430", "backend": "netagent", "address": "http://10.0.0.5:7010",
                         "secret": "tok", "owner": "ada"})
    moved = H.save_host({"backend": "runner"}, saved["id"])
    assert moved["address"] == "" and not moved["has_secret"] and moved["options"] == {}


def test_the_listener_process_requires_ml_kem_by_openssl_configuration(tmp_path):
    conf = R.openssl_conf(tmp_path / "openssl.cnf").read_text()
    assert "Groups = X25519MLKEM768" in conf and "MinProtocol = TLSv1.3" in conf
    done = subprocess.run([sys.executable, "-I", str(ROOT / "src" / "host_runner_tls.py"), "--port", "1",
                           "--cert", "x", "--ca", "x", "--relay-port", "1"], input="s\n",
                          capture_output=True, text=True, env={"PATH": os.environ.get("PATH", "")})
    assert done.returncode != 0 and "OPENSSL_CONF is not set" in done.stderr


# ── the runner on the host ───────────────────────────────────────────────────

def test_an_enrollment_file_that_is_not_one_is_refused(tmp_path):
    bad = tmp_path / "b.txt"
    bad.write_text("PANTHEON-RUNNER-ENDPOINT: a:1\n")
    with pytest.raises(NR.RunnerExit, match="not a Pantheon runner enrollment file"):
        NR.enroll(bad, tmp_path / "s")


def test_a_held_runner_answers_nothing_and_an_open_one_only_the_table():
    assert "held by its owner" in NR.answer({"verb": "os"}, held=True)["error"]
    assert NR.answer({"verb": ""}, held=False)["verbs"] == D.verbs()
    refused = NR.answer({"verb": "exec", "arg": "id"}, held=False)
    assert refused["allowed"] is False and "not a diagnose verb" in refused["error"]


def test_the_runner_imports_only_the_standard_library():
    source = (ROOT / "netagent" / "runner.py").read_text()
    for banned in ("import src", "from src", "import core", "from core", "requests", "httpx"):
        assert banned not in source, banned


# ── end to end ───────────────────────────────────────────────────────────────

def test_a_host_behind_nat_answers_through_its_runner(world, listening, runners, tmp_path):
    host, _, state = _enrolled(tmp_path)
    runner = runners(state)
    assert _wait_connected(host["id"]), runner.stderr.read() if runner.poll() is not None else "no link"
    about = R.link(host["id"])["about"]
    assert "OpenSSL 3." in about["library"] and about["held"] is False
    listed = listening(H.verbs(host))
    assert len(listed.get("verbs") or []) == len(D.VERBS), listed
    out = listening(H.diagnose(host, "os"))
    assert out.get("exit_code") == 0 and out.get("output"), out
    refused = listening(H.diagnose(host, "service", "x;id"))
    assert refused["exit_code"] == 1 and refused["refused"] and "not a service name" in refused["error"]


def test_a_held_runner_stays_connected_and_refuses(world, listening, runners, tmp_path):
    host, _, state = _enrolled(tmp_path)
    runners(state, "--hold")
    assert _wait_connected(host["id"])
    assert R.link(host["id"])["about"]["held"] is True
    out = listening(H.diagnose(host, "os"))
    assert out["exit_code"] == 1 and "held by its owner" in out["error"]


def test_an_old_certificate_is_cut_off_and_refused(world, listening, runners, tmp_path):
    host, _, state = _enrolled(tmp_path)
    runners(state)
    assert _wait_connected(host["id"])
    R.enroll(host, "127.0.0.1")       # a new certificate; the running one is the old
    assert _wait_connected(host["id"], connected=False, seconds=R.RECHECK_SECONDS + 10)
    again = subprocess.run([sys.executable, "-m", "netagent.runner", "--state-dir", str(state), "--once"],
                           cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert again.returncode != 0 and "not honoured" in again.stderr + again.stdout


def test_a_host_whose_runner_is_not_running_says_so(world, listening, tmp_path):
    host, _, _ = _enrolled(tmp_path)
    out = listening(H.diagnose(host, "os"))
    assert out["exit_code"] == 1 and "runner is not connected" in out["error"]


def test_removing_a_host_cuts_its_runner_off(world, listening, runners, tmp_path):
    host, _, state = _enrolled(tmp_path)
    runners(state)
    assert _wait_connected(host["id"])
    H.delete_host(host["id"])
    assert _wait_connected(host["id"], connected=False, seconds=R.RECHECK_SECONDS + 10)


def _client_context(state: Path, *, curve=None, ca=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_verify_locations(str(ca or state / "ca.pem"))
    ctx.load_cert_chain(str(state / "runner.pem"))
    if curve:
        ctx.set_ecdh_curve(curve)
    return ctx


def test_a_classical_key_exchange_is_refused_at_the_handshake(world, listening, tmp_path):
    _, _, state = _enrolled(tmp_path)
    ctx = _client_context(state, curve="X25519")
    with pytest.raises(ssl.SSLError):
        with socket.create_connection(("127.0.0.1", world["port"]), timeout=10) as raw:
            with ctx.wrap_socket(raw, server_hostname=R.SERVER_NAME) as tls:
                tls.recv(1)


def test_a_certificate_from_another_ca_is_refused_at_the_handshake(world, listening, tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import mldsa
    import datetime as dt
    _, _, state = _enrolled(tmp_path)
    key = mldsa.MLDSA65PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "runner-x")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1)).sign(key, None))
    forged = tmp_path / "forged"
    forged.mkdir()
    (forged / "runner.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption())
                                        + cert.public_bytes(serialization.Encoding.PEM))
    ctx = _client_context(forged, ca=state / "ca.pem")
    with pytest.raises((ssl.SSLError, ConnectionError, OSError)):
        with socket.create_connection(("127.0.0.1", world["port"]), timeout=10) as raw:
            with ctx.wrap_socket(raw, server_hostname=R.SERVER_NAME) as tls:
                tls.sendall(b"{}\n")
                if not tls.recv(1):
                    raise ConnectionError("closed")


def test_the_runner_will_not_trust_a_listener_its_ca_did_not_sign(world, tmp_path):
    _, text, state = _enrolled(tmp_path)
    ctx = NR._context(state)
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.minimum_version == ssl.TLSVersion.TLSv1_3
    assert ctx.check_hostname is True
    assert json.loads((state / "runner.json").read_text())["endpoint"] == f"127.0.0.1:{world['port']}"
    assert oct((state / "runner.pem").stat().st_mode)[-3:] == "600"


# ── the routes ───────────────────────────────────────────────────────────────

@pytest.fixture
def client(world, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.host_routes as RR
    import src.auth_helpers as AH

    def admin_only(request):
        if request.headers.get("x-user") != "root":
            raise HTTPException(403, "Admin only")
    monkeypatch.setattr(RR, "require_admin", admin_only)
    monkeypatch.setattr(AH, "get_current_user", lambda request: request.headers.get("x-user"))
    app = FastAPI()
    app.include_router(RR.setup_host_routes())
    return TestClient(app)


def test_an_owner_enrolls_their_own_runner_host_and_sees_whether_it_is_connected(client, world):
    ada, root = {"x-user": "ada"}, {"x-user": "root"}
    host = client.post("/api/hosts", headers=ada, json={"name": "r430", "backend": "runner"}).json()["host"]
    listed = client.get("/api/hosts", headers=ada).json()["hosts"][0]
    assert listed["enrolled"] is False and listed["runner"]["connected"] is False
    other = client.post("/api/hosts", headers=root, json={"name": "nas", "backend": "runner"}).json()["host"]
    assert client.post(f"/api/hosts/{other['id']}/enroll", headers=ada).status_code == 404
    got = client.post(f"/api/hosts/{host['id']}/enroll", headers=ada)
    assert got.status_code == 200 and got.headers["cache-control"] == "no-store"
    assert "PANTHEON-RUNNER-HOST: " + host["id"] in got.text and "PRIVATE KEY" in got.text
    assert client.get("/api/hosts", headers=ada).json()["hosts"][0]["enrolled"] is True
    state = client.get("/api/hosts/runner", headers=ada).json()["runner"]
    assert state["port"] == world["port"] and state["group"] == "X25519MLKEM768" and state["ca_fingerprint"]
