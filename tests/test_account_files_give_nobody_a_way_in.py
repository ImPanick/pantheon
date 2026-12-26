# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2452`: a copy of the account files is not a way in.

`auth.json` held every two-factor secret and backup code as text, and
`sessions.json` every live session token, so one stray copy of the data
directory's JSON signed its reader in as anybody. The secrets are sealed with
the data key now and a session is filed under its token's digest. Nobody notices
the upgrade: whoever was signed in stays in, and the same authenticator works.
A code also signs in once, where the same six digits used to work for ninety
seconds, whoever else had seen them.
"""
import concurrent.futures
import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pyotp
import pytest

from core import auth as auth_module
from src import secret_storage
from tests.helpers.signed_in import ADMIN, MEMBER, PASSWORD, people

ROOT = Path(__file__).resolve().parents[1]
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
CODES = ["aaaa1111", "bbbb2222"]
# Taken as the file is collected: a dozen test files swap these two for a stand-in
# and never put them back, and a script's own process hashes for real.
_REAL = {name: getattr(auth_module, name) for name in ("_hash_password", "_verify_password")}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """Accounts and a data key of their own."""
    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    secret_storage.reset_cache()
    for name, real in _REAL.items():
        # The module as it is now: some of those files load it again.
        monkeypatch.setattr(importlib.import_module("core.auth"), name, real)
    yield tmp_path
    secret_storage.reset_cache()


def _auth(box):
    from core.auth import AuthManager
    return AuthManager(auth_path=str(box / "auth.json"))


def _as_it_was_written_before(box, tokens=("tok-ada", "tok-bob")):
    """The two files as the version before this one wrote them: the second
    factor in plain text, sessions keyed by the tokens themselves, no
    `last_active`. Made from real accounts, so the hashes and ids are real."""
    manager = people(box)
    config = json.loads((box / "auth.json").read_text())
    config["users"][ADMIN].update(totp_secret=SECRET, totp_enabled=True, totp_backup_codes=list(CODES))
    config["users"][ADMIN].pop("totp_last_step", None)
    config["users"][MEMBER]["totp_secret_pending"] = SECRET
    (box / "auth.json").write_text(json.dumps(config))
    ids = {name: manager.users[name].get("id") for name in (ADMIN, MEMBER)}
    (box / "sessions.json").write_text(json.dumps({
        token: {"username": name, "uid": ids[name], "expiry": time.time() + 86400}
        for token, name in zip(tokens, (ADMIN, MEMBER))}))
    return config


def _both(box):
    return (box / "auth.json").read_text() + (box / "sessions.json").read_text()


def test_an_upgrade_seals_what_was_plain_and_signs_nobody_out(box):
    _as_it_was_written_before(box)
    auth = _auth(box)

    assert auth.get_username_for_token("tok-ada") == ADMIN
    assert auth.get_username_for_token("tok-bob") == MEMBER
    held = _both(box)
    for secret in (SECRET, *CODES, "tok-ada", "tok-bob"):
        assert secret not in held, secret
    assert auth.totp_check(ADMIN, pyotp.TOTP(SECRET).now()) == "ok"
    assert auth.totp_check(ADMIN, CODES[0]) == "ok" and auth.totp_check(ADMIN, CODES[0]) == "invalid"
    assert auth.totp_pending_secret(MEMBER) == SECRET

    # A second start changes nothing, and everything still works from disk.
    before = _both(box)
    again = _auth(box)
    assert _both(box) == before
    assert again.get_username_for_token("tok-ada") == ADMIN and again.totp_backup_codes(ADMIN) == CODES[1:]


def test_what_the_file_shows_is_not_a_session(box):
    auth = people(box)
    for key in json.loads((box / "sessions.json").read_text()):
        assert key.startswith("sha256:")
        assert auth.get_username_for_token(key) is None
        assert auth.get_username_for_token(key.removeprefix("sha256:")) is None


def test_two_factor_set_up_from_new_is_never_on_disk_in_the_clear(box):
    auth = people(box)
    secret = auth.totp_generate_secret(ADMIN)
    assert secret not in _both(box)
    assert auth.totp_confirm_enable(ADMIN, pyotp.TOTP(secret).now())
    codes = auth.totp_backup_codes(ADMIN)
    assert len(codes) == 8
    held = _both(box)
    assert secret not in held and not any(c in held for c in codes)


def test_a_code_signs_in_once_even_when_two_ask_at_once(box):
    _as_it_was_written_before(box)
    auth = _auth(box)
    code = pyotp.TOTP(SECRET).now()
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        answers = sorted(pool.map(lambda _: auth.totp_check(ADMIN, code), range(8)))
    assert answers == ["ok"] + ["used"] * 7
    # Known across a restart, and an older code does not come back either.
    after = _auth(box)
    assert after.totp_check(ADMIN, code) == "used"
    assert after.totp_check(ADMIN, pyotp.TOTP(SECRET).at(time.time() - 30)) in ("used", "invalid")
    # The next one the authenticator shows works.
    assert after.totp_check(ADMIN, pyotp.TOTP(SECRET).at(time.time() + 30)) == "ok"


def test_without_the_key_that_sealed_it_the_second_factor_stays_shut(box):
    _as_it_was_written_before(box)
    _auth(box)
    (box / ".app_key").unlink()
    secret_storage.reset_cache()
    auth = _auth(box)
    assert auth.totp_check(ADMIN, pyotp.TOTP(SECRET).now()) == "unreadable"
    assert auth.totp_check(ADMIN, CODES[1]) == "unreadable"
    assert auth.second_factors_unreadable() == [ADMIN]
    from src.readiness import check_secrets
    answer = check_secrets(fresh=True, auth_manager=auth)
    assert not answer["ok"] and "auth.json (two-factor)" in json.dumps(answer)


def _client(auth):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routes.auth_routes import setup_auth_routes
    app = FastAPI()
    app.include_router(setup_auth_routes(auth))
    app.state.auth_manager = auth
    return TestClient(app)


def test_the_sign_in_page_says_a_used_code_only_to_whoever_has_the_password(box, monkeypatch):
    _as_it_was_written_before(box)
    auth = _auth(box)
    client = _client(auth)
    code = pyotp.TOTP(SECRET).now()
    ask = {"username": ADMIN, "password": PASSWORD, "totp_code": code}
    assert client.post("/api/auth/login", json=ask).json()["ok"] is True
    again = client.post("/api/auth/login", json=ask)
    assert again.status_code == 401 and "already used" in again.json()["detail"]
    wrong = client.post("/api/auth/login", json={**ask, "password": "not the password"})
    assert wrong.status_code == 401 and "already used" not in wrong.text


def test_a_rotation_seals_the_second_factor_under_the_new_key_and_a_later_save_keeps_it(box, monkeypatch):
    import core.auth
    import core.database as cdb
    import src.constants as constants
    from src import label_crypto
    from src.key_rotation import rotate_app_key
    from tests.helpers.sqlite_db import make_temp_sqlite

    _as_it_was_written_before(box)
    auth = _auth(box)
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", auth)
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    for name in ("SETTINGS_FILE", "USER_PREFS_FILE", "INTEGRATIONS_FILE", "EMBEDDING_ENDPOINT_FILE",
                 "COOKBOOK_STATE_FILE"):
        monkeypatch.setattr(constants, name, str(box / f"{name.lower()}.json"))
    old = (box / ".app_key").read_bytes()
    label_crypto.forget_cached_keys()
    try:
        report = rotate_app_key(str(box))
    finally:
        engine.dispose()
    assert report["ok"] and report["finished"], report
    new = (box / ".app_key").read_bytes()
    assert new != old and secret_storage.key_ring() == [new]
    # The running copy saves over the file: what it saves is under the new key.
    auth.session_idle_minutes = 60
    secret_storage.reset_cache()
    after = _auth(box)
    assert after.totp_check(ADMIN, pyotp.TOTP(SECRET).now()) == "ok"
    assert after.totp_backup_codes(ADMIN) == CODES and after.second_factors_unreadable() == []


def test_the_reset_script_still_lets_a_locked_out_person_back_in(box):
    _as_it_was_written_before(box)
    _auth(box)
    env = {**os.environ, "PANTHEON_DATA_DIR": str(box), "PYTHONPATH": str(ROOT), "PYTHON_DOTENV_DISABLED": "1"}
    done = subprocess.run([sys.executable, "scripts/reset_password.py", ADMIN, "--disable-2fa", "--password-stdin"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, input="a-new-password-1\n")
    assert done.returncode == 0, done.stdout + done.stderr
    auth = _auth(box)
    assert auth.verify_password(ADMIN, "a-new-password-1")
    assert not auth.users[ADMIN].get("totp_enabled")
    assert auth.totp_check(ADMIN, "anything") == "ok"   # no second factor to ask for


@pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX")
def test_the_account_files_are_for_the_app_alone(box):
    """They were made readable by every account on the machine. One an earlier
    version left that way is closed at the next start, and a save keeps it so."""
    _as_it_was_written_before(box)
    files = [box / "auth.json", box / "sessions.json"]
    for path in files:
        path.chmod(0o644)
    auth = _auth(box)
    assert [oct(p.stat().st_mode & 0o777) for p in files] == ["0o600"] * 2
    auth.create_session_trusted(ADMIN)
    auth.signup_enabled = True
    assert [oct(p.stat().st_mode & 0o777) for p in files] == ["0o600"] * 2


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="only root can give a file away")
def test_a_script_run_as_root_leaves_the_accounts_to_the_app(box):
    """`docker compose exec` is root: a password reset there must not leave a
    file the app's own user can no longer open."""
    people(box)
    files = [box / "auth.json", box / "sessions.json"]
    for path in files:
        os.chown(path, 1000, 1000)
    _auth(box).reset_password(MEMBER, "a new long password")
    assert [(p.stat().st_uid, p.stat().st_mode & 0o777) for p in files] == [(1000, 0o600)] * 2
