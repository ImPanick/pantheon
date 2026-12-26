# SPDX-License-Identifier: AGPL-3.0-or-later
"""The smaller stores one file holds for everybody: two changes at once, or two
copies of Pantheon on one data directory, and both changes are there after."""
import json
import threading
import time

import pytest


def at_once(*calls):
    """Run each call on a thread of its own, started together."""
    start, failed = threading.Barrier(len(calls)), []

    def run(call):
        start.wait()
        try:
            call()
        except BaseException as e:  # noqa: BLE001 — shown by the assert below
            failed.append(e)

    threads = [threading.Thread(target=run, args=(c,)) for c in calls]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert failed == []


@pytest.fixture
def slow_reads(monkeypatch):
    """Widen the time between a store's read and its write."""
    def slow(owner, name):
        real = getattr(owner, name)

        def read(*args, **kwargs):
            out = real(*args, **kwargs)
            time.sleep(0.05)
            return out
        monkeypatch.setattr(owner, name, read)
    return slow


def test_the_address_book(tmp_path, monkeypatch, slow_reads):
    import routes.contacts.contacts_routes as contacts
    monkeypatch.setattr(contacts, "LOCAL_CONTACTS_FILE", tmp_path / "contacts.json")
    monkeypatch.setattr(contacts, "DATA_DIR", tmp_path)
    monkeypatch.setattr(contacts, "_contact_cache", {"contacts": [], "fetched_at": None})
    monkeypatch.setattr(contacts, "_get_carddav_config", lambda: {"url": ""})
    slow_reads(contacts, "_load_local_contacts")
    at_once(*(lambda n=n: contacts._create_contact(f"p{n}", f"p{n}@example.com") for n in range(4)))
    assert sorted(c["name"] for c in contacts._load_local_contacts()) == ["p0", "p1", "p2", "p3"]


def test_the_service_connections(tmp_path, monkeypatch, slow_reads):
    import src.integrations as integrations
    monkeypatch.setattr(integrations, "DATA_FILE", str(tmp_path / "integrations.json"))
    monkeypatch.setattr(integrations, "_encrypt_integration_secrets", lambda rows: rows)
    slow_reads(integrations, "load_integrations")
    at_once(*(lambda n=n: integrations.add_integration(
        {"name": f"s{n}", "base_url": "https://example.com"}, owner="ada") for n in range(3)))
    assert sorted(i["name"] for i in integrations.load_integrations()) == ["s0", "s1", "s2"]


def test_the_provider_keys(tmp_path, slow_reads):
    from src.api_key_manager import APIKeyManager
    manager = APIKeyManager(str(tmp_path))
    slow_reads(manager, "_load_raw")
    at_once(lambda: manager.save("one", "k1"), lambda: manager.save("two", "k2"))
    assert manager.load() == {"one": "k1", "two": "k2"}


def test_the_skill_counts_and_audits(tmp_path, monkeypatch, slow_reads):
    import services.memory.skills as skills
    monkeypatch.setattr(skills, "_skill_event", lambda *a, **k: None)
    manager = skills.SkillsManager(str(tmp_path), library_root=str(tmp_path / "none"))
    slow_reads(manager, "_load_usage")
    at_once(lambda: manager.record_use("a", owner="ada"), lambda: manager.record_use("a", owner="ada"),
            lambda: manager.set_audit("b", "pass", owner="bo"))
    usage = manager._load_usage()
    assert usage["ada::a"]["uses"] == 2
    assert usage["bo::b"]["audit_verdict"] == "pass"


def test_the_presets_of_two_copies(tmp_path):
    from src.preset_manager import PresetManager
    one, two = PresetManager(str(tmp_path)), PresetManager(str(tmp_path))
    assert one.save_user_template({"id": "1", "name": "first"})
    assert [t["id"] for t in two.get_user_templates()] == ["1"]
    assert two.save_user_template({"id": "2", "name": "second"})
    assert [t["id"] for t in one.get_user_templates()] == ["1", "2"]


def test_the_folders_two_processes_track(tmp_path, monkeypatch):
    from src.personal_docs import PersonalDocsManager
    base = tmp_path / "personal_docs"
    dirs = [tmp_path / n for n in ("a", "b", "c")]
    [d.mkdir() for d in (base, *dirs)]
    monkeypatch.setattr(PersonalDocsManager, "refresh_index", lambda self: None)
    app, server = PersonalDocsManager(str(base)), PersonalDocsManager(str(base))
    app.add_directory(str(dirs[0]), index=False, owner="ada")
    server.add_directory(str(dirs[1]), index=False, owner="bo")
    app.exclude_file(str(dirs[0] / "x.txt"))
    server.exclude_file(str(dirs[1] / "y.txt"))
    server.remove_directory(str(dirs[0]))
    app.add_directory(str(dirs[2]), index=False, owner="ada")
    after = PersonalDocsManager(str(base))
    assert after.indexed_directories == [str(dirs[1]), str(dirs[2])]
    assert after.directory_owners == {str(dirs[1]): "bo", str(dirs[2]): "ada"}
    assert after.excluded_files == {str(dirs[0] / "x.txt"), str(dirs[1] / "y.txt")}


def test_a_damaged_list_of_folders_is_left_as_it_is(tmp_path, monkeypatch):
    from src.personal_docs import PersonalDocsManager
    monkeypatch.setattr(PersonalDocsManager, "refresh_index", lambda self: None)
    damaged = '["/srv/notes", "/srv/wo'
    (tmp_path / ".indexed_directories.json").write_text(damaged, encoding="utf-8")
    PersonalDocsManager(str(tmp_path)).add_directory("/srv/new", index=False)
    assert (tmp_path / ".indexed_directories.json").read_text(encoding="utf-8") == damaged


def test_the_first_key_is_one_key(tmp_path, monkeypatch, slow_reads):
    """Two first secrets at once are sealed with the key that stays."""
    import src.sealing as sealing
    import src.secret_storage as secrets_at_rest
    from src.api_key_manager import APIKeyManager
    monkeypatch.setattr(secrets_at_rest, "_KEY_PATH", tmp_path / ".app_key")
    slow_reads(sealing, "new_key")
    made = []
    at_once(*(lambda: made.append(secrets_at_rest._load_or_create_key()) for _ in range(3)))
    assert set(made) == {(tmp_path / ".app_key").read_bytes()}
    made = []
    at_once(*(lambda: made.append(APIKeyManager(str(tmp_path)).get_or_create_key()) for _ in range(3)))
    assert set(made) == {(tmp_path / ".key").read_bytes()}


def test_a_password_saved_during_a_key_rotation_is_kept(tmp_path, monkeypatch):
    """The rotation seals again what it read; a store changed since keeps the change."""
    import src.key_rotation as rotation
    import src.sealing as sealing
    from core.shared_store import holding
    path = tmp_path / "settings.json"
    old, new = sealing.new_key(), sealing.new_key()
    was = rotation.PREFIX + sealing.Ring([old], "app-secret").seal_text("first")
    path.write_text(json.dumps({"a": was}), encoding="utf-8")
    monkeypatch.setattr(rotation, "json_stores", lambda: [str(path)])
    ring = sealing.Ring([new, old], "app-secret")
    saving = []
    real = rotation._walk

    def walk(node, ring, tally):
        if not saving:
            def save():
                with holding(path):
                    stored = json.loads(path.read_text(encoding="utf-8"))
                    path.write_text(json.dumps({**stored, "b": "mine"}), encoding="utf-8")
            saving.append(threading.Thread(target=save))
            saving[0].start()
            saving[0].join(0.2)
        return real(node, ring, tally)

    monkeypatch.setattr(rotation, "_walk", walk)
    rotation._json_pass(ring, write=True)
    saving[0].join(10)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["b"] == "mine" and stored["a"] != was
