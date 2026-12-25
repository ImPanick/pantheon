# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two copies of Pantheon on one data directory share accounts and sign-ins (`B2462`).

More than one copy of the app shares one database and one data directory (an
NFS share or a `ReadWriteMany` volume). Accounts live in `auth.json` and
sign-in sessions in `sessions.json`, which each copy reads into memory once.
So an account made on one copy could not sign in on the next, and a sign-out
on one left the session alive on the others until they restarted.

Each `AuthManager` here stands for one copy: two of them on one directory are
two copies. The shared mode is on where the database is not SQLite, which is
what more than one copy needs; with SQLite one copy is all there is, and that
behaviour is held unchanged by the last test.
"""
from __future__ import annotations

import importlib
import json
import sys
import threading
import types
from pathlib import Path

import pytest

from tests.helpers.import_state import clear_module

SHARED_DB = "postgresql://pantheon@db.invalid/pantheon"


def _auth_module():
    root = Path(__file__).resolve().parent.parent
    core = sys.modules.get("core")
    if core is None:
        core = types.ModuleType("core")
        sys.modules["core"] = core
    core.__path__ = [str(root / "core")]
    clear_module("core.auth")
    mod = importlib.import_module("core.auth")
    mod._hash_password = lambda password: f"hash:{password}"
    mod._verify_password = lambda password, hashed: hashed == f"hash:{password}"
    return mod


@pytest.fixture
def two_copies(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", SHARED_DB)
    mod = _auth_module()
    path = str(tmp_path / "auth.json")
    first = mod.AuthManager(path)
    assert first.create_user("alice", "alice-password", is_admin=True)
    second = mod.AuthManager(path)
    return first, second


def test_an_account_made_on_one_copy_signs_in_on_the_other(two_copies):
    first, second = two_copies
    assert first.create_user("bob", "bob-password")
    assert "bob" in second.users
    token = second.create_session("bob", "bob-password")
    assert token
    assert first.validate_token(token)
    assert first.get_username_for_token(token) == "bob"


def test_a_sign_out_on_one_copy_ends_the_session_on_the_other(two_copies):
    first, second = two_copies
    token = first.create_session("alice", "alice-password")
    assert second.validate_token(token)
    second.revoke_token(token)
    assert not first.validate_token(token)
    assert not second.validate_token(token)


def test_sign_ins_on_both_copies_are_both_kept(two_copies):
    first, second = two_copies
    on_first = first.create_session("alice", "alice-password")
    on_second = second.create_session("alice", "alice-password")
    on_first_again = first.create_session("alice", "alice-password")
    stored = json.loads(Path(first._sessions_path).read_text(encoding="utf-8"))
    # `B2452`: the file holds each token's digest, never the token.
    from core.auth import _session_key
    assert {_session_key(t) for t in (on_first, on_second, on_first_again)} <= set(stored)
    for copy in (first, second):
        for token in (on_first, on_second, on_first_again):
            assert copy.validate_token(token)


def test_signing_out_everywhere_on_one_copy_reaches_the_other(two_copies):
    first, second = two_copies
    keep = first.create_session("alice", "alice-password")
    other = second.create_session("alice", "alice-password")
    first.revoke_user_sessions("alice", except_token=keep)
    assert second.validate_token(keep)
    assert not second.validate_token(other)


def test_a_change_on_one_copy_is_made_to_the_other_copys_newest_accounts(two_copies):
    first, second = two_copies
    assert first.create_user("bob", "bob-password")
    # `second` has not read since; its change must not write bob away.
    assert second.create_user("carol", "carol-password")
    on_disk = json.loads(Path(first.auth_path).read_text(encoding="utf-8"))["users"]
    assert {"alice", "bob", "carol"} <= set(on_disk)
    assert second.change_password("bob", "bob-password", "bob-new-password") is not False
    assert first.create_session("bob", "bob-new-password")


def test_changes_from_both_copies_at_once_all_land(two_copies):
    first, second = two_copies
    names = [f"user{i}" for i in range(12)]

    def make(copy, chunk):
        for name in chunk:
            assert copy.create_user(name, f"{name}-password")

    threads = [threading.Thread(target=make, args=(first, names[0::2])),
               threading.Thread(target=make, args=(second, names[1::2]))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    on_disk = json.loads(Path(first.auth_path).read_text(encoding="utf-8"))["users"]
    assert set(names) <= set(on_disk)
    assert set(names) <= set(first.users) and set(names) <= set(second.users)


def test_an_unreadable_file_on_disk_keeps_the_accounts_already_read(two_copies):
    first, second = two_copies
    assert "alice" in second.users
    Path(first.auth_path).write_text("{ not json", encoding="utf-8")
    assert "alice" in second.users
    assert second.load_error is None
    assert second.is_configured


def test_one_copy_on_sqlite_reads_its_files_once_as_before(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    mod = _auth_module()
    path = str(tmp_path / "auth.json")
    first = mod.AuthManager(path)
    assert first.create_user("alice", "alice-password", is_admin=True)
    second = mod.AuthManager(path)
    assert first.create_user("bob", "bob-password")
    assert "bob" not in second.users
    assert not Path(path + ".lock").exists()


def test_a_rename_on_one_copy_follows_the_sign_ins_made_on_the_other(two_copies):
    first, second = two_copies
    assert first.create_user("bob", "bob-password")
    token = second.create_session("bob", "bob-password")
    first.rename_user("bob", "robert", "alice")
    assert second.get_username_for_token(token) == "robert"


def test_deleting_an_account_on_one_copy_ends_its_sign_ins_on_the_other(two_copies):
    first, second = two_copies
    assert first.create_user("bob", "bob-password")
    token = second.create_session("bob", "bob-password")
    assert first.delete_user("bob", "alice")
    assert not second.validate_token(token)
