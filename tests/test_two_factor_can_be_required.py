# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2455`: an admin can require a second factor for everyone, off by default.

Off, nothing changes: a password alone signs in. On, a person without a
second factor gets no session from their password; the sign-in answer carries
a set-up code instead, and the six digits from it turn two-factor on and sign
them in, with their backup codes. Turning it on needs the admin's password and
the admin's own second factor, and ends the sessions of everyone without one.
While it is on, nobody can turn their own second factor off.
"""
import pyotp
import pytest

from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def am(monkeypatch, tmp_path):
    import core.auth as auth_mod
    import core.database as cdb
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(auth_mod, "_hash_password", lambda p: f"hash:{p}")
    monkeypatch.setattr(auth_mod, "_verify_password", lambda p, h: h == f"hash:{p}")
    manager = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert manager.create_user("root", "password1", is_admin=True)
    assert manager.create_user("bob", "password1")
    monkeypatch.setattr(auth_mod, "_SHARED_AUTH_MANAGER", manager)
    yield manager
    engine.dispose()


def _app(am):
    from fastapi import FastAPI
    from routes.auth_routes import setup_auth_routes
    app = FastAPI()
    app.include_router(setup_auth_routes(am))
    return app


def _as(am, name):
    from fastapi.testclient import TestClient
    from tests.helpers.signed_in import as_person
    app = _app(am)
    as_person(app, name, auth_manager=am)
    return TestClient(app)


def _anon(am):
    from fastapi.testclient import TestClient
    return TestClient(_app(am))


def _enrol(am, name):
    secret = am.totp_generate_secret(name)
    assert am.totp_confirm_enable(name, pyotp.TOTP(secret).now())
    return secret


def test_it_is_off_on_a_new_install_and_a_password_alone_signs_in(am):
    assert am.require_2fa is False
    assert am.policy()["require_2fa"] is False
    r = _anon(am).post("/api/auth/login", json={"username": "bob", "password": "password1"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_turning_it_on_needs_the_password_and_the_admins_own_second_factor(am):
    assert _as(am, "bob").put("/api/auth/require-2fa",
                              json={"enabled": True, "password": "password1"}).status_code == 403
    root = _as(am, "root")
    assert root.put("/api/auth/require-2fa", json={"enabled": True, "password": "nope"}).status_code == 403
    r = root.put("/api/auth/require-2fa", json={"enabled": True, "password": "password1"})
    assert r.status_code == 409 and "your own account first" in r.json()["detail"]
    assert am.require_2fa is False

    _enrol(am, "root")
    bob_session = am.create_session_trusted("bob")
    root_session = am.create_session_trusted("root")
    r = root.put("/api/auth/require-2fa", json={"enabled": True, "password": "password1"})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "enabled": True, "sessions_ended": 1}
    assert am.validate_token(bob_session) is False and am.validate_token(root_session)
    assert root.get("/api/auth/require-2fa").json() == {"enabled": True, "without_2fa": ["bob"]}


def test_someone_without_a_second_factor_sets_one_up_at_sign_in(am):
    am.require_2fa = True
    c = _anon(am)
    first = c.post("/api/auth/login", json={"username": "bob", "password": "password1"})
    body = first.json()
    assert first.status_code == 200 and body["ok"] is False and body["requires_totp_setup"] is True
    assert body["qr_code"].startswith("data:image/png;base64,")
    assert "pantheon_session" not in first.cookies
    # A second look shows the same secret, so a phone that already scanned it still works.
    again = c.post("/api/auth/login", json={"username": "bob", "password": "password1"}).json()
    assert again["secret"] == body["secret"]

    wrong = c.post("/api/auth/login", json={"username": "bob", "password": "password1", "totp_code": "000000"})
    assert wrong.status_code == 401 and am.totp_enabled("bob") is False

    ok = c.post("/api/auth/login", json={"username": "bob", "password": "password1",
                                         "totp_code": pyotp.TOTP(body["secret"]).now()})
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True and len(ok.json()["backup_codes"]) > 0
    assert am.totp_enabled("bob")
    assert am.validate_token(ok.cookies.get("pantheon_session"))


def test_a_wrong_password_never_sees_a_set_up_code(am):
    am.require_2fa = True
    r = _anon(am).post("/api/auth/login", json={"username": "bob", "password": "wrong"})
    assert r.status_code == 401 and "secret" not in r.text
    assert am.totp_pending_secret("bob") is None


def test_nobody_turns_their_own_second_factor_off_while_it_is_required(am):
    _enrol(am, "bob")
    am.require_2fa = True
    c = _anon(am)
    c.cookies.set("pantheon_session", am.create_session_trusted("bob"))
    r = c.post("/api/auth/2fa/disable", json={"password": "password1"})
    assert r.status_code == 409 and am.totp_enabled("bob")
    am.require_2fa = False
    assert c.post("/api/auth/2fa/disable", json={"password": "password1"}).status_code == 200
    assert am.totp_enabled("bob") is False


def test_turning_it_off_ends_no_session(am):
    _enrol(am, "root")
    am.require_2fa = True
    t = am.create_session_trusted("root")
    r = _as(am, "root").put("/api/auth/require-2fa", json={"enabled": False, "password": "password1"})
    assert r.json() == {"ok": True, "enabled": False, "sessions_ended": 0}
    assert am.validate_token(t) and am.require_2fa is False


def test_the_choice_survives_a_restart(am, tmp_path):
    import core.auth as auth_mod
    am.require_2fa = True
    again = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert again.require_2fa is True
