# SPDX-License-Identifier: AGPL-3.0-or-later
"""The files that hold everybody's service connections, notification devices,
skill groups and sent servers are each changed by one writer at a time.

Each is one list for everyone, changed by its own module and, when an account
is renamed or deleted, by `src/named_stores.py`. Both hold the same lock file
from the read to the write, so a change made meanwhile, here or by another copy
of Pantheon on the same data, waits its turn instead of being written over."""
import json
import os
import threading

import pytest

from src import integrations, named_stores, web_push, workstation_mcp

fcntl = pytest.importorskip("fcntl")
KEY = ("BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQtUbVlUls0VJXg7A8u-"
       "Ts1XbjhazAkj7I99e8QcYP7DkM")


def _held(path):
    """Whether another copy of Pantheon would have to wait for this file."""
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


@pytest.fixture
def files(tmp_path, monkeypatch):
    from services.memory.skill_collections import COLLECTIONS_FILENAME
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("src.constants.SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setattr(integrations, "DATA_FILE", str(tmp_path / "integrations.json"))
    monkeypatch.setattr(web_push, "SUBSCRIPTIONS_FILE", str(tmp_path / "push.json"))
    monkeypatch.setattr(named_stores, "_mail_db", lambda: None)
    monkeypatch.setattr(named_stores, "_folders", lambda key: [])
    return {"service connections": tmp_path / "integrations.json",
            "notification devices": tmp_path / "push.json",
            "skill groups": tmp_path / "skills" / COLLECTIONS_FILENAME,
            "servers sent to an admin": tmp_path / workstation_mcp.SENT_FILE}


def _group(files, owner):
    from services.memory.skill_collections import SkillCollections
    SkillCollections(str(files["skill groups"].parent)).create_group(owner, "Mine")


#: Each store: what its own module does to it, and the read that starts it.
CHANGES = {
    "service connections": (integrations, "load_integrations", lambda files: integrations.add_integration(
        {"name": "a", "base_url": "http://a.example"}, owner="ada")),
    "notification devices": (web_push, "_load_subscriptions", lambda files: web_push.subscribe("ada", {
        "endpoint": "https://fcm.googleapis.com/fcm/send/a",
        "keys": {"p256dh": KEY, "auth": "A" * 22}})),
    "skill groups": (None, "_load", lambda files: _group(files, "ada")),
    "servers sent to an admin": (workstation_mcp, "_sent_load", lambda files: workstation_mcp.sent_remove(
        "s1", by="ada", is_admin=True)),
}


@pytest.mark.parametrize("label", CHANGES)
def test_a_store_is_held_from_the_read_to_the_write(files, monkeypatch, label):
    where, name, change = CHANGES[label]
    if where is None:
        from services.memory.skill_collections import SkillCollections as where
    path, real, seen = files[label], getattr(where, name), []
    path.parent.mkdir(exist_ok=True)
    if label == "servers sent to an admin":
        path.write_text(json.dumps([{"id": "s1", "owner": "ada", "owner_word": "ada", "server": "x"}]))

    def read(*a, **kw):
        seen.append(_held(path))
        return real(*a, **kw)
    monkeypatch.setattr(where, name, read)
    change(files)
    assert seen and all(seen)


def test_a_rename_and_a_deletion_hold_every_store_the_same_way(files, monkeypatch):
    seen, real = [], named_stores._read
    files["skill groups"].parent.mkdir()

    def read(store):
        seen.append((store.label, _held(store.path)))
        return real(store)
    monkeypatch.setattr(named_stores, "_read", read)
    for call in (lambda: named_stores.rename("ada", "ann"), lambda: named_stores.erase(["ada"])):
        seen.clear()
        call()
        assert dict(seen) == dict.fromkeys(files, True)


def test_a_connection_added_while_an_account_is_renamed_is_kept(files, monkeypatch):
    integrations.add_integration({"name": "a", "base_url": "http://a.example"}, owner="ada")
    added, real = [], named_stores._read

    def read(store):
        data = real(store)
        if store.label == "service connections":
            added.append(threading.Thread(target=integrations.add_integration, args=(
                {"name": "b", "base_url": "http://b.example"},), kwargs={"owner": "bo"}))
            added[0].start()
            added[0].join(0.5)
        return data
    monkeypatch.setattr(named_stores, "_read", read)
    named_stores.rename("ada", "ann")
    added[0].join(10)
    assert sorted(r["owner"] for r in json.loads(files["service connections"].read_text())) == ["ann", "bo"]
