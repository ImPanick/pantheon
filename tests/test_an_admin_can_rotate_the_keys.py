# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2454`: an admin rotates the instance's keys and nothing saved is lost.

Every secret sealed with `.app_key` (a column the models seal, a column a
caller seals by hand, a JSON store, a simple label's key) opens with the new
key alone afterwards and reads the same; the old key is retired, not deleted;
a rotation that stops part way leaves both keys working and finishes when run
again; a value no key opened before is left as it was. The webhook key moves
the same way. Session tokens have no key, so "sign everyone out" is their
rotation, and it keeps the admin's own session.
"""
import json
import os
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from src import pq_tls
from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def inst(monkeypatch, tmp_path):
    import core.database as cdb
    import src.constants as constants
    from src import label_crypto, secret_storage
    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    secret_storage.reset_cache()
    label_crypto.forget_cached_keys()
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    for name, fname in (("SETTINGS_FILE", "settings.json"), ("USER_PREFS_FILE", "user_prefs.json"),
                        ("INTEGRATIONS_FILE", "integrations.json"),
                        ("EMBEDDING_ENDPOINT_FILE", "embedding_endpoint.json"),
                        ("COOKBOOK_STATE_FILE", "cookbook_state.json")):
        monkeypatch.setattr(constants, name, str(tmp_path / fname))
    # A test that ran before this one may have left a kept terminal or an unsaved
    # file in the data folder they share, sealed with a key that is gone.
    from src import code_hot_exit, code_term_keep
    for kept in (code_hot_exit, code_term_keep):
        monkeypatch.setattr(kept, "_folder_for_tests", str(tmp_path / kept.FOLDER))
    yield SimpleNamespace(SessionLocal=SessionLocal, tmp=tmp_path)
    secret_storage.reset_cache()
    label_crypto.forget_cached_keys()
    engine.dispose()


def _seed(inst):
    from sqlalchemy import text
    from core.database import EmailAccount, ModelEndpoint
    from src import label_crypto as lc
    from src.secret_storage import encrypt
    db = inst.SessionLocal()
    db.add(ModelEndpoint(id="ep1", name="lm", base_url="http://x", api_key="sk-model", owner="alice"))
    db.add(EmailAccount(id="m1", owner="alice", name="Mail", imap_password=encrypt("imap-pw")))
    raw = os.urandom(32)
    kek = lc._kek("simple:g1", "conf", None)
    db.execute(text("INSERT INTO label_keys (owner, label, kek_id, wrapped_key) VALUES "
                    "('alice', 'conf', 'simple:g1', :w)"),
               {"w": lc._b64(lc._encrypt(kek, raw, lc._label_key_aad("alice", "conf")))})
    db.commit()
    db.close()
    (inst.tmp / "settings.json").write_text(json.dumps({"carddav_password": encrypt("dav-pw"), "x": 1}))
    (inst.tmp / "user_prefs.json").write_text(json.dumps(
        {"_users": {"alice": {"caldav_accounts": [{"password": encrypt("cal-pw")}]}}}))
    return raw


def _plain(inst):
    from sqlalchemy import text
    from core.database import ModelEndpoint
    from src.secret_storage import decrypt
    db = inst.SessionLocal()
    try:
        return {
            "model": db.query(ModelEndpoint).get("ep1").api_key,
            "imap": decrypt(db.execute(text("SELECT imap_password FROM email_accounts")).scalar()),
            "dav": decrypt(json.loads((inst.tmp / "settings.json").read_text())["carddav_password"]),
            "cal": decrypt(json.loads((inst.tmp / "user_prefs.json").read_text())
                           ["_users"]["alice"]["caldav_accounts"][0]["password"]),
        }
    finally:
        db.close()


def _label_key(inst):
    from sqlalchemy import text
    from src import label_crypto as lc
    lc.forget_cached_keys()
    db = inst.SessionLocal()
    try:
        w, k = db.execute(text("SELECT wrapped_key, kek_id FROM label_keys")).first()
        return lc._open_label_key(w, k, "alice", "conf", None)
    finally:
        db.close()


EXPECTED = {"model": "sk-model", "imap": "imap-pw", "dav": "dav-pw", "cal": "cal-pw"}


def test_rotating_the_data_key_keeps_every_secret_and_retires_the_old_key(inst):
    from src import secret_storage
    from src.key_rotation import rotate_app_key
    from src.retired_stores import list_retired
    raw = _seed(inst)
    old = (inst.tmp / ".app_key").read_bytes()

    report = rotate_app_key(str(inst.tmp))

    assert report["ok"] and report["finished"] and report["label_keys"] == 1
    new = (inst.tmp / ".app_key").read_bytes()
    assert new != old and not (inst.tmp / ".app_key.next").exists()
    assert secret_storage.key_ring() == [new]          # the new key alone opens it all
    assert _plain(inst) == EXPECTED and _label_key(inst) == raw
    retired = list_retired(str(inst.tmp))
    assert [r["files"] for r in retired] == [[".app_key"]]
    assert (inst.tmp / "retired" / retired[0]["name"] / ".app_key").read_bytes() == old
    assert json.loads((inst.tmp / "settings.json").read_text())["x"] == 1


def test_a_rotation_that_stopped_part_way_still_opens_everything_and_finishes(inst, monkeypatch):
    import src.key_rotation as kr
    from src import secret_storage
    raw = _seed(inst)
    old = (inst.tmp / ".app_key").read_bytes()
    with monkeypatch.context() as m:
        m.setattr(kr, "_json_pass", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
        with pytest.raises(OSError):
            kr.rotate_app_key(str(inst.tmp))
    assert (inst.tmp / ".app_key.next").exists() and (inst.tmp / ".app_key").read_bytes() == old
    secret_storage.reset_cache()
    assert _plain(inst) == EXPECTED and _label_key(inst) == raw   # both keys open

    report = kr.rotate_app_key(str(inst.tmp))
    assert report["finished"] and report["resumed"]
    assert not (inst.tmp / ".app_key.next").exists()
    assert _plain(inst) == EXPECTED and _label_key(inst) == raw


def test_a_secret_no_key_opened_is_left_as_it_was(inst):
    from sqlalchemy import text
    from src.key_rotation import rotate_app_key
    _seed(inst)
    stranger = "enc:" + Fernet(Fernet.generate_key()).encrypt(b"lost").decode()
    db = inst.SessionLocal()
    db.execute(text("UPDATE email_accounts SET smtp_password = :p"), {"p": stranger})
    db.commit()
    report = rotate_app_key(str(inst.tmp))
    assert report["finished"] and report["unreadable"] == 1
    assert db.execute(text("SELECT smtp_password FROM email_accounts")).scalar() == stranger
    db.close()


def test_the_webhook_key_moves_with_its_secrets(inst):
    from sqlalchemy import text
    from src.api_key_manager import APIKeyManager
    from src.key_rotation import rotate_webhook_key
    akm = APIKeyManager(str(inst.tmp))
    from core.database import Webhook
    db = inst.SessionLocal()
    db.add(Webhook(id="w1", name="a", url="http://h", secret=akm.encrypt_api_key("hook-secret"), events="x"))
    db.add(Webhook(id="w2", name="b", url="http://h", secret="legacy-plain", events="x"))
    db.commit()
    akm.save("brave", "brave-key")
    old = (inst.tmp / ".key").read_bytes()

    report = rotate_webhook_key(str(inst.tmp))

    assert report["ok"] and report["webhooks"] == 2 and report["api_keys"] == 1
    assert (inst.tmp / ".key").read_bytes() != old and report["retired"]
    rows = dict(db.execute(text("SELECT id, secret FROM webhooks")).all())
    assert akm.decrypt_api_key(rows["w1"]) == "hook-secret"
    assert akm.decrypt_api_key(rows["w2"]) == "legacy-plain"   # the same signing secret, sealed now
    assert akm.load() == {"brave": "brave-key"}
    db.close()


def _client(am, name):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.auth_routes import setup_auth_routes
    from tests.helpers.signed_in import as_person
    app = FastAPI()
    app.include_router(setup_auth_routes(am))
    as_person(app, name, auth_manager=am)
    return TestClient(app)


@pytest.fixture
def am(monkeypatch, inst):
    import core.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_hash_password", lambda p: f"hash:{p}")
    monkeypatch.setattr(auth_mod, "_verify_password", lambda p, h: h == f"hash:{p}")
    manager = auth_mod.AuthManager(str(inst.tmp / "auth.json"))
    assert manager.create_user("root", "password1", is_admin=True)
    assert manager.create_user("bob", "password1")
    monkeypatch.setattr(auth_mod, "_SHARED_AUTH_MANAGER", manager)
    return manager


def test_only_an_admin_with_their_password_rotates_and_signs_everyone_out(inst, am):
    _seed(inst)
    assert _client(am, "bob").post("/api/auth/keys/rotate", json={"password": "password1"}).status_code == 403
    assert _client(am, "root").post("/api/auth/keys/rotate", json={"password": "nope"}).status_code == 403
    r = _client(am, "root").post("/api/auth/keys/rotate", json={"password": "password1", "which": "data"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["finished"] and _plain(inst) == EXPECTED
    # `B2625`: and every value the rotation touched is AES-256-GCM now.
    assert _client(am, "root").get("/api/auth/keys").json() == {
        "app_key_rotation_open": False, "webhook_key_rotation_open": False,
        "at_rest": {"cipher": "AES-256-GCM", "older_cipher": "AES-128-CBC (Fernet)",
                    "older_format": 0},
        "key_exchange": pq_tls.report()}

    t1 = am.create_session_trusted("bob")
    t2 = am.create_session_trusted("root")
    assert _client(am, "bob").post("/api/auth/sessions/revoke-all").status_code == 403
    c = _client(am, "root")
    c.cookies.set("pantheon_session", t2)
    assert c.post("/api/auth/sessions/revoke-all").json()["ok"]
    assert am.validate_token(t1) is False and am.validate_token(t2)
