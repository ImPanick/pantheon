# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2663`–`B2665` — Apollo reaches a host by SSH certificate (host-access phase H2).

The owner, 2026-12-22: *"Knock them out, and you have my yes on SSH
certificates - imports."* And 2026-12-20: *"All encryption should incorporate
post-quantum"*.

**Measured before this file:** the only way to a host was the network agent
(`B2660`) or `host_shell`, which reads a stored SSH login and runs any command
its denylist lets through. Nothing signed a certificate, nothing pinned a host
key, and nothing refused a connection that would fall back to a classical key
exchange.

Driven: the real `ssh-keygen` for every CA, certificate and revocation list,
and, where this machine has `sshd`, a real `sshd` on loopback that trusts the
CA the way a host's setup script makes it, reached by the real `ssh`.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import host_ssh as S
from src import hosts as H

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(not (shutil.which("ssh") and shutil.which("ssh-keygen")),
                                reason="OpenSSH client tools are not installed")


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The install's settings, as a dict, with a real sealing key."""
    import src.secret_storage as ss
    kept: dict = {}
    monkeypatch.setattr(S, "_setting", lambda key, default=None: kept.get(key, default))
    monkeypatch.setattr(S, "_save", lambda **values: kept.update(values))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    return kept


def _keygen(*args, cwd=None):
    return subprocess.run(["ssh-keygen", *args], capture_output=True, text=True, cwd=cwd)


def _host(hid="abcdef0123456789abcdef", name="lab", port=22, key="ssh-ed25519 AAAA"):
    return {"id": hid, "name": name, "backend": "ssh", "address": "127.0.0.1",
            "options": {"port": port, "host_key": key}}


def _cert_for(tmp_path, host, tier="diag"):
    _keygen("-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "id"))
    cert = S.sign((tmp_path / "id.pub").read_text().strip(), host, tier)
    (tmp_path / "id-cert.pub").write_text(cert + "\n")
    return tmp_path / "id-cert.pub"


# ── the certificate authority ────────────────────────────────────────────────

def test_a_new_ca_shows_its_public_half_and_keeps_the_private_one_sealed(store):
    state = S.make_ca()
    assert state["present"] and not state["imported"]
    assert state["public"].startswith("ssh-ed25519 ") and "ED25519" in state["fingerprint"]
    assert "PRIVATE" not in json.dumps(state)
    assert store[S.CA_SETTING].startswith("enc:") and "PRIVATE" not in store[S.CA_SETTING]
    with pytest.raises(S.SSHError, match="already set up"):
        S.make_ca()


def test_a_certificate_lasts_minutes_names_one_host_and_runs_only_the_questions(store, tmp_path):
    S.make_ca()
    S.set_options(source_addresses="10.0.0.2, 10.0.1.0/24")
    host = _host()
    said = _keygen("-L", "-f", str(_cert_for(tmp_path, host))).stdout
    assert f"Key ID: \"{S.key_id(host)}\"" in said
    assert S.principal(host, "diag") in said and "pantheon-diag-abcdef0123456789\n" in said + "\n"
    assert f"force-command {S.DIAG_COMMAND}" in said
    assert "source-address 10.0.0.2,10.0.1.0/24" in said
    for never in ("permit-pty", "permit-port-forwarding", "permit-agent-forwarding",
                  "permit-X11-forwarding", "permit-user-rc"):
        assert never not in said, never
    valid = re.search(r"Valid: from (\S+) to (\S+)", said)
    start, end = (time.mktime(time.strptime(v, "%Y-%m-%dT%H:%M:%S")) for v in valid.groups())
    assert 5 * 60 <= end - start <= 7 * 60, said


def test_the_principal_is_the_host_so_one_hosts_certificate_names_no_other(store):
    a, b = _host("a" * 20), _host("b" * 20)
    assert S.principal(a, "diag") != S.principal(b, "diag")
    assert S.key_id(a) != S.key_id(b)


@pytest.mark.parametrize("bad,words", [
    ("10.0.0.2; rm", "not an address"), ("host.example", "not an address"),
    (",".join(["10.0.0.1"] * 17), "At most 16"),
])
def test_source_addresses_are_addresses(store, bad, words):
    with pytest.raises(S.SSHError, match=words):
        S.set_options(source_addresses=bad)


def test_the_owners_own_ca_imports_with_its_passphrase_and_is_kept_without_it(store, tmp_path):
    S.make_ca()
    first = S.ca_state()["public"]
    _keygen("-q", "-t", "ed25519", "-N", "correct horse", "-C", "ops-ca", "-f", str(tmp_path / "ca"))
    text = (tmp_path / "ca").read_text()
    with pytest.raises(S.SSHError):
        S.import_ca(text, "wrong")
    with pytest.raises(S.SSHError):
        S.import_ca(text, "")
    state = S.import_ca(text, "correct horse")
    assert state["imported"] and state["public"].split()[:2] == (tmp_path / "ca.pub").read_text().split()[:2]
    # The replaced CA is refused from now on, and the stored copy opens with no passphrase.
    assert first in state["retired"]
    _keygen("-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "id"))
    assert S.sign((tmp_path / "id.pub").read_text().strip(), _host(), "diag").startswith("ssh-ed25519-cert")


def test_a_weak_or_wrong_ca_is_refused_in_words(store, tmp_path):
    _keygen("-q", "-t", "rsa", "-b", "2048", "-N", "", "-f", str(tmp_path / "rsa"))
    with pytest.raises(S.SSHError, match="at least 3072 bits; this one has 2048"):
        S.import_ca((tmp_path / "rsa").read_text())
    with pytest.raises(S.SSHError, match="from -----BEGIN"):
        S.import_ca("ssh-ed25519 AAAA a public key")


def test_a_rollover_trusts_both_keys_then_refuses_the_old_one(store, tmp_path):
    S.make_ca()
    old = S.ca_state()["public"]
    S.start_rollover()
    assert len(S.trusted_ca_lines()) == 2
    with pytest.raises(S.SSHError, match="already waiting"):
        S.start_rollover()
    state = S.finish_rollover()
    assert S.trusted_ca_lines() == [state["public"]] and old in state["retired"]
    (tmp_path / "revoked.krl").write_bytes(S.krl())
    (tmp_path / "old.pub").write_text(old + "\n")
    asked = _keygen("-Q", "-f", str(tmp_path / "revoked.krl"), str(tmp_path / "old.pub"))
    assert "REVOKED" in asked.stdout, asked


def test_a_removed_hosts_certificates_are_revoked_and_no_other_hosts(store, tmp_path):
    S.make_ca()
    a, b = _host("a" * 20), _host("b" * 20)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    cert_a, cert_b = _cert_for(tmp_path / "a", a), _cert_for(tmp_path / "b", b)
    S.revoke(a)
    (tmp_path / "revoked.krl").write_bytes(S.krl())
    said_a = _keygen("-Q", "-f", str(tmp_path / "revoked.krl"), str(cert_a))
    said_b = _keygen("-Q", "-f", str(tmp_path / "revoked.krl"), str(cert_b))
    assert "REVOKED" in said_a.stdout and said_a.returncode != 0
    assert "ok" in said_b.stdout and said_b.returncode == 0


def test_a_call_offers_only_hybrid_post_quantum_key_exchange(store, monkeypatch):
    offered = S.offered_kex()
    assert offered and all(k in S.HYBRID_KEX for k in offered)
    argv = S._argv(_host(), "diag", Path("/tmp/x"), "os", offered)
    kex = argv[argv.index(f"KexAlgorithms={','.join(offered)}") - 1:][:2]
    assert kex[0] == "-o"
    assert "curve25519-sha256" not in " ".join(argv) and "diffie-hellman" not in " ".join(argv)
    for pinned in ("StrictHostKeyChecking=yes", "BatchMode=yes", "IdentityAgent=none",
                   "ClearAllForwardings=yes", "RequestTTY=no", "ForwardAgent=no"):
        assert pinned in argv, pinned
    # ML-KEM only: honoured where this OpenSSH has it, refused in words where it does not.
    S.set_options(mlkem_only=True)
    if S.MLKEM in S.openssh()["hybrid"]:
        assert S.offered_kex() == [S.MLKEM]
    else:
        with pytest.raises(S.SSHError, match="OpenSSH 9.9"):
            S.offered_kex()


def test_no_agent_or_inherited_credential_reaches_the_call(monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    monkeypatch.setenv("PANTHEON_SECRET_KEY", "x")
    env = S._clean_env()
    assert "SSH_AUTH_SOCK" not in env and "PANTHEON_SECRET_KEY" not in env


def test_a_host_with_no_pinned_key_is_not_called(store):
    S.make_ca()
    out = _run(S.run(dict(_host(), options={"port": 22}), "diag", "os"))
    assert out["exit_code"] == 1 and "no pinned host key" in out["error"]


# ── the host's setup ─────────────────────────────────────────────────────────

def test_the_setup_script_is_sh_and_installs_exactly_the_diagnose_table(store, tmp_path):
    host = _host()
    with pytest.raises(S.SSHError, match="No SSH certificate authority"):
        S.setup_script(host, "https://pantheon.example")
    S.make_ca()
    script = S.setup_script(host, "https://pantheon.example/")
    path = tmp_path / "setup.sh"
    path.write_text(script)
    assert subprocess.run(["sh", "-n", str(path)], capture_output=True).returncode == 0
    assert "PRIVATE KEY" not in script
    assert S.ca_state()["public"] in script
    assert S.principal(host, "diag") in script
    token = S._sealed(S.KRL_TOKEN_SETTING)
    assert f"https://pantheon.example/api/hosts/ssh/krl/{token}" in script
    diag = (ROOT / "netagent" / "diag.py").read_text()
    body = script.split("<<'PANTHEON_DIAG_END'\n", 1)[1].split("\nPANTHEON_DIAG_END", 1)[0]
    assert body.startswith("#!/usr/bin/env python3\n") and body.strip().endswith(diag.strip())
    assert len(body.strip()) - len(diag.strip()) < 40
    for line in ("TrustedUserCAKeys /etc/ssh/pantheon/user_ca.pub",
                 "AuthorizedPrincipalsFile /etc/ssh/pantheon/principals/%u",
                 "RevokedKeys /etc/ssh/pantheon/revoked.krl", "sshd -t"):
        assert line in script, line


def test_the_revocation_list_answers_its_token_and_nothing_else(store):
    S.make_ca()
    token = S._krl_token()
    assert S.krl_token_matches(token)
    assert not S.krl_token_matches("") and not S.krl_token_matches(token[:-1] + "x")


def test_only_the_revocation_list_is_exempt_from_a_sign_in(monkeypatch):
    from tests.helpers.fresh_import import import_app_in_this_test
    app_module = import_app_in_this_test(monkeypatch)
    assert app_module._is_auth_exempt("/api/hosts/ssh/krl/abc", "GET")
    for path in ("/api/hosts", "/api/hosts/ssh", "/api/hosts/ssh/ca", "/api/hosts/x/setup",
                 "/api/hosts/ssh/krl/abc/x", "/api/hosts/ssh/krl/"):
        assert not app_module._is_auth_exempt(path, "GET"), path


# ── the hosts table and its routes ───────────────────────────────────────────

@pytest.fixture
def world(tmp_path, monkeypatch, store):
    import core.database as cdb
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    monkeypatch.setattr(H, "may_use", lambda user: user in ("ada", "root"))
    return store


KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB7m9d6m8lQ3ZpQ0v1F1qk6o7rYwqjV3d9gq1n0rH2sT"


@pytest.mark.parametrize("data,words", [
    ({"address": "ada@10.0.0.5"}, "no user"), ({"address": "10.0.0.5/24"}, "no user"),
    ({"address": "-oProxyCommand=x"}, "no user"), ({"address": "10.0.0.5", "port": 70000}, "1 to 65535"),
    ({"address": "10.0.0.5", "host_key": "not a key"}, "public key"),
    ({"address": "10.0.0.5", "host_key": ""}, "public key"),
])
def test_an_ssh_host_is_refused_in_words_when_it_is_not_one(world, data, words):
    with pytest.raises(H.HostError, match=words):
        H.save_host({"name": "r430", "backend": "ssh", "host_key": KEY, **data})


def test_an_ssh_host_keeps_no_secret_and_moving_one_to_ssh_drops_its_token(world):
    saved = H.save_host({"name": "r430", "backend": "netagent", "address": "http://10.0.0.5:7010",
                         "secret": "tok", "owner": "ada"})
    assert saved["has_secret"]
    moved = H.save_host({"backend": "ssh", "address": "10.0.0.5", "port": 2222,
                         "host_key": "r430 " + KEY + " root@r430"}, saved["id"])
    assert not moved["has_secret"] and moved["options"] == {"port": 2222, "host_key": KEY}


def test_removing_an_ssh_host_revokes_it(world):
    S.make_ca()
    saved = H.save_host({"name": "r430", "backend": "ssh", "address": "10.0.0.5", "host_key": KEY,
                         "owner": "ada"})
    H.delete_host(saved["id"])
    assert S.key_id(saved) in world[S.REVOKED_SETTING]


@pytest.fixture
def client(world, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.host_routes as R
    import src.auth_helpers as AH

    def admin_only(request):
        if request.headers.get("x-user") != "root":
            raise HTTPException(403, "Admin only")
    monkeypatch.setattr(R, "require_admin", admin_only)
    monkeypatch.setattr(AH, "get_current_user", lambda request: request.headers.get("x-user"))
    app = FastAPI()
    app.include_router(R.setup_host_routes())
    return TestClient(app)


def test_only_an_admin_sets_up_the_ca_and_nobody_reads_it_back(client, tmp_path):
    ada, root = {"x-user": "ada"}, {"x-user": "root"}
    assert client.post("/api/hosts/ssh/ca", headers=ada, json={"action": "generate"}).status_code == 403
    assert client.post("/api/hosts/ssh/options", headers=ada, json={"mlkem_only": True}).status_code == 403
    made = client.post("/api/hosts/ssh/ca", headers=root, json={"action": "generate"})
    assert made.status_code == 200 and made.json()["ca"]["present"]
    _keygen("-q", "-t", "ed25519", "-N", "pp", "-f", str(tmp_path / "ca"))
    imported = client.post("/api/hosts/ssh/ca", headers=root, json={
        "action": "import", "private_key": (tmp_path / "ca").read_text(), "passphrase": "pp"})
    assert imported.status_code == 200, imported.text
    seen = client.get("/api/hosts/ssh", headers=ada).json()
    assert seen["ca"]["imported"] and seen["admin"] is False
    assert "PRIVATE" not in json.dumps(seen)
    assert client.post("/api/hosts/ssh/ca", headers=root, json={"action": "x"}).status_code == 400


def test_a_host_owner_gets_the_setup_script_and_a_stranger_the_revocation_list_only(client):
    ada, root = {"x-user": "ada"}, {"x-user": "root"}
    client.post("/api/hosts/ssh/ca", headers=root, json={"action": "generate"})
    host = client.post("/api/hosts", headers=ada, json={
        "name": "r430", "backend": "ssh", "address": "10.0.0.5", "host_key": KEY}).json()["host"]
    script = client.get(f"/api/hosts/{host['id']}/setup", headers=ada)
    assert script.status_code == 200 and script.text.startswith("#!/bin/sh")
    assert script.headers["cache-control"] == "no-store"
    token = S._krl_token()
    assert f"/api/hosts/ssh/krl/{token}" in script.text
    krl = client.get(f"/api/hosts/ssh/krl/{token}")
    assert krl.status_code == 200 and krl.content.startswith(b"SSHKRL")
    assert client.get("/api/hosts/ssh/krl/guess").status_code == 404
    agent = client.post("/api/hosts", headers=ada, json={
        "name": "nas", "address": "http://10.0.0.6:7010", "secret": "t"}).json()["host"]
    assert client.get(f"/api/hosts/{agent['id']}/setup", headers=ada).status_code == 400


def test_the_key_fetch_takes_only_an_address(client):
    ada = {"x-user": "ada"}
    for address in ("-oProxyCommand=id", "a@b", "10.0.0.5/x"):
        r = client.post("/api/hosts/ssh/scan", headers=ada, json={"address": address})
        assert r.status_code == 400 and "no user" in r.json()["detail"], address


# ── a real sshd ──────────────────────────────────────────────────────────────

SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def sshd(tmp_path, store, monkeypatch):
    """A real sshd on loopback, set up the way a host's setup script sets one
    up: the CA trusted, principals by account, the revocation list read. It
    runs as this user, so the diagnose account is this user."""
    if not SSHD:
        pytest.skip("sshd is not installed")
    os.makedirs("/run/sshd", exist_ok=True) if os.geteuid() == 0 else None
    S.make_ca()
    me = getpass.getuser()
    monkeypatch.setitem(S.USERS, "diag", me)
    wrapper = tmp_path / "pantheon-diag"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} -I {ROOT / 'netagent' / 'diag.py'}\n")
    wrapper.chmod(0o755)
    monkeypatch.setattr(S, "DIAG_COMMAND", str(wrapper))
    _keygen("-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "hostkey"))
    host_key = " ".join((tmp_path / "hostkey.pub").read_text().split()[:2])
    (tmp_path / "principals").mkdir()
    procs = []

    def start(host, *, kex=None):
        (tmp_path / "principals" / me).write_text(S.principal(host, "diag") + "\n")
        (tmp_path / "ca.pub").write_text("\n".join(S.trusted_ca_lines()) + "\n")
        (tmp_path / "revoked.krl").write_bytes(S.krl())
        port = _free_port()
        cfg = tmp_path / f"sshd_config_{port}"
        cfg.write_text("\n".join([
            f"Port {port}", "ListenAddress 127.0.0.1", f"HostKey {tmp_path / 'hostkey'}",
            f"PidFile {tmp_path / f'sshd_{port}.pid'}", f"TrustedUserCAKeys {tmp_path / 'ca.pub'}",
            f"AuthorizedPrincipalsFile {tmp_path / 'principals'}/%u", "AuthorizedKeysFile none",
            f"RevokedKeys {tmp_path / 'revoked.krl'}", "PasswordAuthentication no",
            "KbdInteractiveAuthentication no", "UsePAM no", "StrictModes no", "PermitRootLogin yes",
            *([f"KexAlgorithms {kex}"] if kex else []), ""]))
        proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(cfg)], stderr=subprocess.DEVNULL)
        procs.append(proc)
        for _ in range(50):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        return dict(host, options={"port": port, "host_key": host_key})

    start.krl = lambda: (tmp_path / "revoked.krl").write_bytes(S.krl())
    yield start
    for p in procs:
        p.terminate()
        p.wait(5)


def test_a_host_answers_a_question_through_a_five_minute_certificate(sshd):
    host = sshd(_host())
    listed = _run(H.verbs(host))
    assert len(listed.get("verbs") or []) >= 20, listed
    out = _run(H.diagnose(host, "os"))
    assert out.get("exit_code") == 0 and out.get("output"), out
    refused = _run(H.diagnose(host, "service", "x;id"))
    assert refused["exit_code"] == 1 and "not a service name" in refused["error"]


def test_a_certificate_for_one_host_does_not_open_another(sshd):
    serving = sshd(_host("a" * 20, name="a"))
    other = dict(_host("b" * 20, name="b"), options=serving["options"])
    out = _run(H.diagnose(other, "os"))
    assert out["exit_code"] == 1 and "refused the certificate" in out["error"]


def test_a_removed_host_is_refused_once_its_list_is_fetched(sshd):
    host = sshd(_host())
    assert _run(H.diagnose(host, "os")).get("exit_code") == 0
    S.revoke(host)
    sshd.krl()
    out = _run(H.diagnose(host, "os"))
    assert out["exit_code"] == 1 and "refused the certificate" in out["error"]


def test_a_host_answering_with_another_key_is_never_sent_anything(sshd):
    host = sshd(_host())
    out = _run(H.diagnose(dict(host, options=dict(host["options"], host_key=KEY)), "os"))
    assert out["exit_code"] == 1 and "not the one pinned" in out["error"]


def test_a_host_with_only_classical_key_exchange_is_refused_not_downgraded(sshd):
    host = sshd(_host(), kex="curve25519-sha256")
    out = _run(H.diagnose(host, "os"))
    assert out["exit_code"] == 1 and "no post-quantum key exchange" in out["error"]
