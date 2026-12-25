# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2669`–`B2671` — a host reached by Tailscale SSH (host-access phase H4).

The owner, 2026-12-19, on the three ways in: *"Why not options for all 3?"*;
2026-12-22: *"Knock them out"*.

**Measured before this file:** a host on the owner's tailnet could be reached
only by giving Pantheon a key for it (SSH certificates) or a port (the
network agent). Pantheon could not use the tailnet's own policy as the
credential.

Driven: the real `ssh` with the argv Pantheon builds, the real
`src/socks_connect.py` as its `ProxyCommand` through a SOCKS5 proxy on
loopback, and, where this machine can, a real `sshd` that lets an account in
with no key, the way Tailscale SSH does once the tailnet policy accepts it.
"""

from __future__ import annotations

import asyncio
import os
import pwd
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from src import host_ssh as S
from src import hosts as H
from src import socks_connect as SC

ROOT = Path(__file__).resolve().parents[1]
SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class Socks5:
    """A SOCKS5 proxy on loopback, as the tailscale sidecar offers one."""

    def __init__(self):
        self.asked = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            conn.recv(3)
            conn.sendall(b"\x05\x00")
            head = conn.recv(4)
            name = conn.recv(conn.recv(1)[0]).decode()
            port = struct.unpack(">H", conn.recv(2))[0]
            self.asked.append((head[3], name, port))
            try:
                up = socket.create_connection((name, port), timeout=5)
            except OSError:
                conn.sendall(b"\x05\x05\x00\x01" + b"\x00" * 6)
                return
            conn.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)

            def pipe(a, b):
                try:
                    while (data := a.recv(65536)):
                        b.sendall(data)
                except OSError:
                    pass
                finally:
                    try:
                        b.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
            threading.Thread(target=pipe, args=(up, conn), daemon=True).start()
            pipe(conn, up)
        except (OSError, IndexError):
            conn.close()

    def close(self):
        self.server.close()


@pytest.fixture
def proxy(monkeypatch):
    p = Socks5()
    monkeypatch.setenv(S.ENV_SOCKS, f"127.0.0.1:{p.port}")
    yield p
    p.close()


def _host(port=22, key="ssh-ed25519 AAAA", login="pantheon-ts"):
    return {"id": "t" * 20, "name": "r430", "backend": "tailscale", "address": "127.0.0.1",
            "options": {"port": port, "host_key": key, "login": login}}


# ── the connector ────────────────────────────────────────────────────────────

def test_the_connector_asks_for_the_host_by_name_and_says_why_it_failed(proxy):
    sock = SC.connect("127.0.0.1", proxy.port, "localhost", proxy.port)
    sock.close()
    assert proxy.asked[-1] == (3, "localhost", proxy.port)
    done = subprocess.run([sys.executable, "-I", str(ROOT / "src" / "socks_connect.py"), "127.0.0.1",
                           str(proxy.port), "127.0.0.1", "1"], capture_output=True, text=True, timeout=20)
    assert done.returncode == 255 and "refused the connection" in done.stderr


def test_the_connector_imports_only_the_standard_library():
    source = (ROOT / "src" / "socks_connect.py").read_text()
    for banned in ("from src", "import src", "from core", "import core"):
        assert banned not in source


# ── the call ─────────────────────────────────────────────────────────────────

def test_a_tailscale_call_carries_no_key_and_sends_only_the_diagnose_table(proxy):
    argv = S._argv(_host(), "diag", Path("/tmp/x"), "disk", ["mlkem768x25519-sha256"])
    joined = " ".join(argv)
    assert "PubkeyAuthentication=no" in argv and "IdentityFile=none" in argv
    assert "CertificateFile" not in joined and "/tmp/x/id" not in joined
    assert f"socks_connect.py 127.0.0.1 {proxy.port} %h %p" in joined
    assert argv[argv.index("-l") + 1] == "pantheon-ts"
    assert argv[-1] == f"{S.DIAG_COMMAND} disk"
    assert "StrictHostKeyChecking=yes" in argv and "KexAlgorithms=mlkem768x25519-sha256" in argv


def test_a_native_install_on_the_tailnet_connects_directly(monkeypatch):
    monkeypatch.delenv(S.ENV_SOCKS, raising=False)
    argv = S._argv(_host(), "diag", Path("/tmp/x"), "", ["sntrup761x25519-sha512@openssh.com"])
    assert not any("ProxyCommand" in a for a in argv)
    assert argv[-1] == S.DIAG_COMMAND


@pytest.mark.parametrize("bad", ["tailscale", "a b:1", "host:x", "x:'1", ":1055"])
def test_a_proxy_address_that_is_not_one_is_refused(monkeypatch, bad):
    monkeypatch.setenv(S.ENV_SOCKS, bad)
    with pytest.raises(S.SSHError, match="host:port"):
        S.socks_proxy()


def test_the_setup_script_makes_an_unprivileged_account_and_installs_the_table(tmp_path):
    script = S.tailscale_setup_script(_host(login="pantheon-diag"))
    (tmp_path / "s.sh").write_text(script)
    assert subprocess.run(["sh", "-n", str(tmp_path / "s.sh")]).returncode == 0
    assert "useradd --system" in script and S.DIAG_COMMAND in script
    for never in ("sshd_config", "TrustedUserCAKeys", "tailscale up"):
        assert never not in script, never
    # `B2672`: the only root rights in it are the change account's drop-in,
    # and with nothing listed for the host that drop-in grants nothing.
    assert "pantheon-diag ALL" not in script
    assert "pantheon-change may run nothing as root" in script and "NOPASSWD" not in script
    with pytest.raises(S.SSHError, match="unprivileged"):
        S.tailscale_setup_script(_host(login="root"))


@pytest.fixture
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)


KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB7m9d6m8lQ3ZpQ0v1F1qk6o7rYwqjV3d9gq1n0rH2sT"


def test_a_tailscale_host_keeps_its_login_and_never_root(world):
    saved = H.save_host({"name": "r430", "backend": "tailscale", "address": "r430", "host_key": KEY,
                         "owner": "ada"})
    assert saved["options"] == {"port": 22, "host_key": KEY, "login": S.DIAG_USER,
                                "change_login": S.CHANGE_USER}
    assert not saved["has_secret"]
    for bad in ("root", "a b", "Admin"):
        with pytest.raises(H.HostError, match="never root"):
            H.save_host({"login": bad}, saved["id"])


# ── a real sshd that lets the account in with no key ─────────────────────────

USER = "pantheon-ts"


def _account():
    """An account with no password, which sshd lets in with no key when told
    to — the stand-in for a tailnet policy's `accept`. Only made as root."""
    try:
        pwd.getpwnam(USER)
        return True
    except KeyError:
        pass
    if os.geteuid() != 0 or not shutil.which("useradd"):
        return False
    made = subprocess.run(["useradd", "-M", "-s", "/bin/sh", USER], capture_output=True)
    cleared = subprocess.run(["passwd", "-d", USER], capture_output=True)
    return made.returncode == 0 and cleared.returncode == 0


@pytest.fixture
def tailnet_host(monkeypatch, proxy):
    if not SSHD or not _account():
        pytest.skip("needs sshd and an account it can let in with no key (root only)")
    os.makedirs("/run/sshd", exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="pantheon-ts-"))
    os.chmod(work, 0o755)
    shutil.copy(ROOT / "netagent" / "diag.py", work / "diag.py")
    wrapper = work / "pantheon-diag"
    # The account is not this one, so the host's own python3, as on a real host.
    python = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable
    wrapper.write_text(f"#!/bin/sh\nexec {python} -I {work / 'diag.py'} \"$@\"\n")
    wrapper.chmod(0o755)
    (work / "diag.py").chmod(0o644)
    monkeypatch.setattr(S, "DIAG_COMMAND", str(wrapper))
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(work / "hostkey")], check=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = work / "sshd_config"
    cfg.write_text("\n".join([
        f"Port {port}", "ListenAddress 127.0.0.1", f"HostKey {work / 'hostkey'}", f"PidFile {work / 'pid'}",
        "PasswordAuthentication yes", "PermitEmptyPasswords yes", "KbdInteractiveAuthentication no",
        "PubkeyAuthentication no", "UsePAM no", "StrictModes no", f"AllowUsers {USER}", ""]))
    proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(cfg)], stderr=subprocess.DEVNULL)
    for _ in range(50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    host_key = " ".join((work / "hostkey.pub").read_text().split()[:2])
    yield _host(port=port, key=host_key, login=USER)
    proc.terminate()
    proc.wait(5)
    shutil.rmtree(work, ignore_errors=True)


def test_a_tailnet_host_answers_through_the_proxy(tailnet_host, proxy):
    listed = _run(H.verbs(tailnet_host))
    assert len(listed.get("verbs") or []) >= 20, listed
    out = _run(H.diagnose(tailnet_host, "os"))
    assert out.get("exit_code") == 0 and out.get("output"), out
    assert ("127.0.0.1", tailnet_host["options"]["port"]) in [(n, p) for _, n, p in proxy.asked]


def test_its_key_is_fetched_through_the_proxy_without_logging_in(tailnet_host, proxy):
    keys = _run(S.scan("127.0.0.1", tailnet_host["options"]["port"], tailnet=True))
    assert keys[0]["key"] == tailnet_host["options"]["host_key"]


def test_an_account_the_policy_does_not_allow_is_refused_in_words(tailnet_host):
    out = _run(H.diagnose(dict(tailnet_host, options=dict(tailnet_host["options"], login="nobody")), "os"))
    assert out["exit_code"] == 1 and "tag:pantheon" in out["error"], out


def test_a_tailnet_host_answering_with_another_key_is_sent_nothing(tailnet_host):
    out = _run(H.diagnose(dict(tailnet_host, options=dict(tailnet_host["options"], host_key=KEY)), "os"))
    assert out["exit_code"] == 1 and "not the one pinned" in out["error"]
