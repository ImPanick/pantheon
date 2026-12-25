# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2451`, `B2452`, `B2740`, `B2741` together, on an install from before them.

A data directory as the version before these rows left it (two-factor secrets
in plain text, sessions filed by token, tokens with no end date, a plain backup
of all of it) is opened by the real app. Whoever was signed in still is, the
same authenticator and the same API token work, the keys rotate, and the old
backup and a new sealed one each restore into an install that signs in.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from tests.helpers.gated_app import gated_app_probe
from tests.helpers.signed_in import ADMIN, MEMBER, PASSWORD

ROOT = Path(__file__).resolve().parents[1]
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
COOKIE = "session-from-before"
PASS = "a passphrase of some length"

# What each probe asks: the old cookie, the old token, and a sign-in with the
# authenticator (a code from the next step, since this account signs in more
# than once a half minute here).
_ASK = f'''
    import pyotp, time
    from tests.helpers.signed_in import PASSWORD
    old = TestClient(app_module.app); old.cookies.set(SESSION_COOKIE, {COOKIE!r})
    RESULT["who"] = old.get("/api/auth/status").json().get("username")
    raw = open(os.path.join(os.environ["PANTHEON_DATA_DIR"], "raw-token")).read()
    RESULT["token"] = client(None).get("/api/companion/ping", headers={{"Authorization": "Bearer " + raw}}).status_code
    def sign_in(step):
        code = pyotp.TOTP({SECRET!r}).at(time.time() + step * 30)
        r = client(None).post("/api/auth/login", json={{"username": ADMIN, "password": PASSWORD, "totp_code": code}})
        return r.status_code
'''


@pytest.fixture
def before(tmp_path):
    """An install made by the real app, then taken back to how the version
    before these rows wrote it."""
    data = tmp_path / "old" / "data"
    data.mkdir(parents=True)
    gated_app_probe(data, '''
        made = client(ADMIN).post("/api/tokens", data={"name": "script", "scopes": "chat"}).json()
        open(os.path.join(os.environ["PANTHEON_DATA_DIR"], "raw-token"), "w").write(made["token"])
    ''')
    config = json.loads((data / "auth.json").read_text())
    config["users"][ADMIN].update(totp_secret=SECRET, totp_enabled=True, totp_backup_codes=["aaaa1111"])
    (data / "auth.json").write_text(json.dumps(config))
    (data / "sessions.json").write_text(json.dumps({COOKIE: {
        "username": ADMIN, "uid": config["users"][ADMIN].get("id"), "expiry": time.time() + 5 * 86400}}))
    con = sqlite3.connect(data / "app.db")
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("ALTER TABLE api_tokens DROP COLUMN expires_at")
    con.commit()
    con.close()
    for left in ("app.db-wal", "app.db-shm"):
        (data / left).unlink(missing_ok=True)
    backup = tmp_path / "before.tar.gz"
    with tarfile.open(backup, "w:gz") as tar:
        for p in sorted(data.rglob("*")):
            if p.is_file():
                tar.add(p, arcname=str(p.relative_to(data.parent)))
    return data, backup


def _command(home, *args, passphrase=None):
    (home / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "scripts" / "_lib", home / "scripts" / "_lib", dirs_exist_ok=True)
    shutil.copy(ROOT / "scripts" / "pantheon-backup", home / "scripts" / "pantheon-backup")
    env = {k: v for k, v in os.environ.items() if k != "PANTHEON_BACKUP_PASSPHRASE"}
    if passphrase:
        env["PANTHEON_BACKUP_PASSPHRASE"] = passphrase
    done = subprocess.run([sys.executable, "scripts/pantheon-backup", *args], cwd=home, env=env,
                          capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_upgrade_the_rotation_and_both_kinds_of_backup(before, tmp_path):
    data, old_backup = before

    out = gated_app_probe(data, _ASK + '''
    RESULT["signed_in"] = sign_in(0)
    RESULT["same_code"] = sign_in(0)
    rows = old.get("/api/tokens").json()
    RESULT["tokens"] = [(t["name"], t["expires_at"], t["expired"]) for t in rows]
    r = old.post("/api/auth/keys/rotate", json={"which": "both", "password": PASSWORD})
    RESULT["rotated"] = [r.status_code, r.text[:400]]
    RESULT["after_rotation"] = sign_in(1)
    RESULT["still_who"] = old.get("/api/auth/status").json().get("username")
    ''', accounts=False)
    assert out["who"] == ADMIN and out["token"] == 200
    assert out["signed_in"] == 200 and out["same_code"] == 401
    assert out["tokens"] == [["script", None, False]]
    assert out["rotated"][0] == 200, out["rotated"]
    assert out["after_rotation"] == 200 and out["still_who"] == ADMIN
    held = (data / "auth.json").read_text() + (data / "sessions.json").read_text()
    assert SECRET not in held and "aaaa1111" not in held and COOKIE not in held

    sealed = _command(data.parent, "snapshot", passphrase=PASS)
    assert sealed["sealed"] is True and sealed["path"].endswith(".pbk")

    for name, backup, phrase in (("plain", str(old_backup), None), ("sealed", sealed["path"], PASS)):
        home = tmp_path / name
        home.mkdir()
        _command(home, "restore", backup, "--yes", passphrase=phrase)
        back = gated_app_probe(home / "data", _ASK + '''
    RESULT["signed_in"] = sign_in(1)
    if RESULT["signed_in"] == 401:      # the sealed one remembers the code used above
        RESULT["signed_in"] = client(None).post("/api/auth/login", json={
            "username": ADMIN, "password": PASSWORD, "totp_code": "aaaa1111"}).status_code
    ''', accounts=False)
        assert (back["who"], back["token"], back["signed_in"]) == (ADMIN, 200, 200), name
