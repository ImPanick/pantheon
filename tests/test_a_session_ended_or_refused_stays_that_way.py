# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing out holds after a restart, and a password change ends the sign-ins
made with the old one, the one still under way included."""
import json
import threading

import pytest

import core.auth as auth

OLD, NEW = "the old password", "the new password"


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    made = auth.AuthManager(str(tmp_path / "auth.json"))
    assert made.setup("ada", OLD)
    return made


def test_a_sign_out_during_another_save_is_what_is_on_disk(manager, monkeypatch):
    leaving = manager.create_session_trusted("ada")
    real, held, go = auth._atomic_write_json, threading.Event(), threading.Event()

    def slow_once(path, data, **kwargs):
        if path == manager._sessions_path and not held.is_set():
            held.set()
            go.wait(1)          # a slow disk under the first of two saves
        return real(path, data, **kwargs)

    monkeypatch.setattr(auth, "_atomic_write_json", slow_once)
    arriving = threading.Thread(target=manager.create_session_trusted, args=("ada",))
    arriving.start()
    assert held.wait(5)
    signing_out = threading.Thread(target=lambda: (manager.revoke_token(leaving), go.set()))
    signing_out.start()
    arriving.join(10)
    signing_out.join(10)
    with open(manager._sessions_path, encoding="utf-8") as f:
        assert len(json.load(f)) == 1
    assert not auth.AuthManager(manager.auth_path).validate_token(leaving)


def test_a_sign_in_begun_with_the_old_password_ends_with_it(manager, monkeypatch):
    real = auth._verify_password

    def changed_meanwhile(password, hashed):
        ok = real(password, hashed)
        monkeypatch.setattr(auth, "_verify_password", real)
        assert manager.change_password("ada", OLD, NEW)
        manager.revoke_user_sessions("ada")
        return ok

    monkeypatch.setattr(auth, "_verify_password", changed_meanwhile)
    assert manager.create_session("ada", OLD) is None
    assert manager._sessions == {}
    assert manager.create_session("ada", NEW)


def test_two_password_changes_at_once_are_one_change(manager, monkeypatch):
    real = auth._verify_password

    def changed_meanwhile(password, hashed):
        ok = real(password, hashed)
        monkeypatch.setattr(auth, "_verify_password", real)
        assert manager.change_password("ada", OLD, NEW)
        return ok

    monkeypatch.setattr(auth, "_verify_password", changed_meanwhile)
    assert manager.change_password("ada", OLD, "a third password") is False
    assert manager.verify_password("ada", NEW)
