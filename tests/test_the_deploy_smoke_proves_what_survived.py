# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2751`. The script CI's boot jobs trust says yes to a working install and no
to one that lost something.

A smoke test that cannot fail is worse than none, so the script is driven here
against the real app served over real HTTP: a first day, a restart, a
verification; then the same install with its key replaced, with its chat gone,
and a second first day on top of the first, each of which it has to refuse.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "deploy-smoke.py"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Install:
    def __init__(self, home: Path):
        self.home, self.port, self.model_port = home, _free_port(), _free_port()
        self.url, self.app = f"http://127.0.0.1:{self.port}", None
        self.model = subprocess.Popen([sys.executable, str(SCRIPT), "model", "--bind", "127.0.0.1",
                                       "--port", str(self.model_port)],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def start(self):
        env = {**os.environ, "PANTHEON_DATA_DIR": str(self.home), "PANTHEON_DISABLE_MCP": "1",
               "DATABASE_URL": f"sqlite:///{self.home / 'app.db'}", "PYTHON_DOTENV_DISABLED": "1",
               "CHROMADB_HOST": "127.0.0.1", "CHROMADB_PORT": "9",
               "CHROMADB_CONNECT_TIMEOUT": "0.01", "PYTHONPATH": str(ROOT)}
        self.log = open(self.home.parent / "app.log", "ab")
        self.app = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port",
             str(self.port)], cwd=ROOT, env=env, stdout=self.log, stderr=self.log)

    def stop(self):
        if self.app:
            self.app.terminate()
            self.app.wait(timeout=60)
            self.app = None
            self.log.close()

    def smoke(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPT), args[0], "--timeout", "180", "--url",
                               self.url, "--state", str(self.home.parent / "state.json"), *args[1:]],
                              capture_output=True, text=True, timeout=400)


@pytest.fixture(scope="module")
def install(tmp_path_factory):
    home = tmp_path_factory.mktemp("install") / "data"
    home.mkdir()
    it = _Install(home)
    it.start()
    try:
        yield it
    finally:
        it.stop()
        it.model.terminate()


def test_a_first_day_then_a_restart(install):
    seeded = install.smoke("seed", "--model-url", f"http://127.0.0.1:{install.model_port}/v1",
                           "--copy", install.url)
    assert seeded.returncode == 0, seeded.stdout + seeded.stderr
    assert "the model answered in it with the saved key" in seeded.stdout
    state = install.home.parent / "state.json"
    if os.name == "posix":
        assert state.stat().st_mode & 0o077 == 0, "the state file holds credentials"
    install.stop()
    install.start()
    kept = install.smoke("verify", "--copy", install.url)
    assert kept.returncode == 0, kept.stdout + kept.stderr
    # The endpoint's key, and the chat's own copy of it (`B2945`).
    assert "every saved secret opens (2 tried)" in kept.stdout


def test_it_refuses_an_install_somebody_already_has(install):
    again = install.smoke("seed")
    assert again.returncode == 1
    assert "already has an account" in again.stdout


def test_it_says_so_when_the_chat_is_gone(install):
    chat = json.loads((install.home.parent / "state.json").read_text(encoding="utf-8"))["chat_id"]
    install.stop()
    with sqlite3.connect(install.home / "app.db") as db:
        db.execute("DELETE FROM chat_messages WHERE session_id = ?", (chat,))
    db.close()
    install.start()
    found = install.smoke("verify")
    assert found.returncode == 1
    assert "FAILED  check_chat" in found.stdout, found.stdout
    assert "FAILED 1" in found.stdout, found.stdout


def test_it_says_so_when_the_key_was_replaced(install):
    """*"Secrets failing after rebuild"*: the app is up, and what it saved is not."""
    install.stop()
    (install.home / ".app_key").unlink()
    install.start()
    found = install.smoke("verify", "--timeout", "45")
    assert found.returncode == 1, found.stdout
    assert "did not say ready" in found.stdout or "FAILED  check_secrets" in found.stdout, found.stdout
