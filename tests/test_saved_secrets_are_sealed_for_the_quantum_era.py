# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2625`: every secret Pantheon saves is sealed with AES-256-GCM.

The owner, 2026-12-20: *"All encryption should incorporate post-quantum btw...
since pantheon will be able to process confidential/HIPAA."* Fernet's
AES-128 falls to about 64 bits against a quantum search; AES-256 keeps about
128. The key files stay as they are, values sealed before still open, a key
rotation seals them again in the new format, and Admin > Keys counts what is
left.
"""
import json
import os
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tests.helpers.sqlite_db import make_temp_sqlite


# ── the ring itself ──────────────────────────────────────────────────────────

def test_a_value_is_aes_256_gcm_and_opens_again():
    from src import sealing
    key = sealing.new_key()
    ring = sealing.Ring([key], "test")
    token = ring.seal(b"hipaa")
    assert token.startswith("v2:") and not token.startswith("gAAAA")
    assert ring.open(token) == b"hipaa"
    assert ring.state(token) == "current"
    # 12-byte nonce + 5 bytes + 16-byte tag, nothing else
    assert len(sealing._unb64(token[3:])) == 12 + 5 + 16


def test_the_aes_key_is_256_bits_from_the_whole_key_file():
    from src import sealing
    key = sealing.new_key()
    assert len(sealing._aead_key(key, "test")) == 32
    # one byte of the key file changed is another AES key
    other = bytearray(sealing._raw(key))
    other[-1] ^= 1
    import base64
    assert sealing._aead_key(base64.urlsafe_b64encode(bytes(other)), "test") != sealing._aead_key(key, "test")


def test_a_value_sealed_for_one_store_does_not_open_as_anothers():
    from src import sealing
    key = sealing.new_key()
    token = sealing.Ring([key], "vault-item").seal(b"x")
    with pytest.raises(sealing.Unsealable):
        sealing.Ring([key], "app-secret").open(token)


def test_a_changed_byte_does_not_open():
    from src import sealing
    ring = sealing.Ring([sealing.new_key()], "test")
    token = ring.seal(b"secret")
    flipped = token[:-2] + ("A" if token[-2] != "A" else "B") + token[-1]
    with pytest.raises(sealing.Unsealable):
        ring.open(flipped)


def test_a_fernet_value_from_before_still_opens_and_reads_as_stale():
    from src import sealing
    key = Fernet.generate_key()
    old = Fernet(key).encrypt(b"from-before").decode()
    ring = sealing.Ring([key], "test")
    assert ring.open(old) == b"from-before"
    assert ring.state(old) == "stale"
    new = ring.reseal(old)
    assert new.startswith("v2:") and ring.open(new) == b"from-before"
    assert ring.reseal(new) is None


def test_an_older_key_in_the_ring_opens_and_reads_as_stale():
    from src import sealing
    old_key, new_key = sealing.new_key(), sealing.new_key()
    token = sealing.Ring([old_key], "test").seal(b"v")
    ring = sealing.Ring([new_key, old_key], "test")
    assert ring.state(token) == "stale"
    assert sealing.Ring([new_key], "test").state(ring.reseal(token)) == "current"
    assert sealing.Ring([new_key], "test").state(token) == "unreadable"


# ── where it is used ─────────────────────────────────────────────────────────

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
    yield SimpleNamespace(SessionLocal=SessionLocal, tmp=tmp_path)
    secret_storage.reset_cache()
    label_crypto.forget_cached_keys()
    engine.dispose()


def test_a_saved_secret_is_sealed_in_the_new_format(inst):
    from src import secret_storage
    sealed = secret_storage.encrypt("sk-live")
    assert sealed.startswith("enc:v2:")
    assert secret_storage.decrypt(sealed) == "sk-live"


def test_a_key_file_made_now_is_still_a_fernet_key(inst):
    """So a value sealed before the move and a key made after it live in one
    ring, and the key files' form never changes."""
    from src import secret_storage
    secret_storage.encrypt("x")
    Fernet((inst.tmp / ".app_key").read_bytes())


def _seed_old(inst):
    """Values exactly as a build before `src.sealing` saved them."""
    from sqlalchemy import text
    from core.database import ModelEndpoint, VaultItem, VaultKey
    from src import secret_storage
    key = secret_storage._load_or_create_key()
    f = Fernet(key)
    old = lambda v: "enc:" + f.encrypt(v.encode()).decode()  # noqa: E731
    vault_key = Fernet.generate_key()
    db = inst.SessionLocal()
    db.add(ModelEndpoint(id="ep1", name="lm", base_url="http://x", owner="alice"))
    db.flush()
    db.execute(text("UPDATE model_endpoints SET api_key = :v WHERE id = 'ep1'"), {"v": old("sk-model")})
    db.add(VaultKey(account="alice", wrapped=old(vault_key.decode()), idle_minutes=0))
    db.add(VaultItem(id="v1", account="alice", kind="login", label="Bank", addresses="[]",
                     sealed=Fernet(vault_key).encrypt(json.dumps({"password": "pw"}).encode()).decode()))
    db.commit()
    db.close()
    (inst.tmp / "settings.json").write_text(json.dumps({"carddav_password": old("dav-pw")}))
    secret_storage.reset_cache()


def test_values_from_before_still_open(inst):
    from core.database import ModelEndpoint
    from src import vault
    _seed_old(inst)
    db = inst.SessionLocal()
    assert db.query(ModelEndpoint).get("ep1").api_key == "sk-model"
    ring = vault._vault_ring(db, "alice", create=False)
    from core.database import VaultItem
    assert vault._open(ring, db.query(VaultItem).get("v1").sealed) == {"password": "pw"}
    db.close()


def test_the_keys_card_counts_the_older_format_and_a_rotation_clears_it(inst):
    from core.database import ModelEndpoint, VaultItem
    from src import key_rotation, vault
    _seed_old(inst)
    before = key_rotation.status(str(inst.tmp))["at_rest"]
    assert before["cipher"] == "AES-256-GCM"
    assert before["older_format"] == 4    # endpoint key, vault key, vault item, settings
    report = key_rotation.rotate_app_key(str(inst.tmp))
    assert report["finished"] and report["vault_items"] == 1
    assert key_rotation.status(str(inst.tmp))["at_rest"]["older_format"] == 0
    db = inst.SessionLocal()
    assert db.query(ModelEndpoint).get("ep1").api_key == "sk-model"
    item = db.query(VaultItem).get("v1")
    assert item.sealed.startswith("v2:")
    assert vault._open(vault._vault_ring(db, "alice", create=False), item.sealed) == {"password": "pw"}
    db.close()
    from src import secret_storage
    stored = json.loads((inst.tmp / "settings.json").read_text())["carddav_password"]
    assert stored.startswith("enc:v2:") and secret_storage.decrypt(stored) == "dav-pw"


def test_provider_keys_are_sealed_in_the_new_format_and_old_ones_open(tmp_path):
    from src import sealing
    from src.api_key_manager import APIKeyManager
    m = APIKeyManager(str(tmp_path))
    old = Fernet(m.get_or_create_key()).encrypt(b"sk-old").decode()
    (tmp_path / "api_keys.json").write_text(json.dumps({"openai": old}))
    assert m.load() == {"openai": "sk-old"}
    m.save("anthropic", "sk-new")
    stored = json.loads((tmp_path / "api_keys.json").read_text())
    assert stored["anthropic"].startswith(sealing.V2)
    assert m.load() == {"openai": "sk-old", "anthropic": "sk-new"}


def test_a_strict_label_key_under_32_bytes_is_flagged_short(tmp_path, monkeypatch):
    from src import label_crypto
    monkeypatch.setenv("PQ_SHORT", "a" * 16)
    monkeypatch.setenv("PQ_FULL", "b" * 32)
    assert label_crypto.strict_kek_status("env:PQ_SHORT")["short"] is True
    assert label_crypto.strict_kek_status("env:PQ_FULL")["short"] is False
