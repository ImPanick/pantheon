# SPDX-License-Identifier: AGPL-3.0-or-later
"""settings.json and features.json have one writer per setting, not one
winner per save: a change made while another request holds the settings it read
is on disk after both, and so is a change another process made."""
import asyncio
import json
import threading

import pytest

import src.settings as settings


@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(settings, "FEATURES_FILE", str(tmp_path / "features.json"))
    settings._invalidate_caches()
    yield tmp_path
    settings._invalidate_caches()


def on_disk(tmp_path, name="settings.json"):
    return json.loads((tmp_path / name).read_text(encoding="utf-8"))


def test_a_save_keeps_what_was_saved_since_it_read(stores):
    first = settings.load_settings()
    second = settings.load_settings()
    first["events_retention_days"] = 7
    settings.save_settings(first)
    second["index_max_file_mb"] = 5
    settings.save_settings(second)
    assert on_disk(stores)["events_retention_days"] == 7
    assert on_disk(stores)["index_max_file_mb"] == 5
    assert settings.get_setting("events_retention_days") == 7


def test_entries_inside_one_setting_are_kept_too(stores):
    first = settings.load_settings()
    second = settings.load_settings()
    first["builtin_tool_overrides"] = {"bash": "one"}
    settings.save_settings(first)
    second["builtin_tool_overrides"] = {"web_search": "two"}
    settings.save_settings(second)
    assert on_disk(stores)["builtin_tool_overrides"] == {"bash": "one", "web_search": "two"}


def test_a_feature_switched_off_stays_off(stores):
    names = list(settings.DEFAULT_FEATURES)[:2]
    first, second = settings.load_features(), settings.load_features()
    first[names[0]] = not settings.DEFAULT_FEATURES[names[0]]
    settings.save_features(first)
    second[names[1]] = not settings.DEFAULT_FEATURES[names[1]]
    settings.save_features(second)
    saved = on_disk(stores, "features.json")
    assert [saved[n] for n in names] == [not settings.DEFAULT_FEATURES[n] for n in names]


def test_a_change_another_process_made_is_kept(stores):
    mine = settings.load_settings()
    other = {**on_disk_or_defaults(stores), "events_retention_days": 11}
    (stores / "settings.json").write_text(json.dumps(other), encoding="utf-8")
    mine["index_max_file_mb"] = 6
    settings.save_settings(mine)
    assert on_disk(stores)["events_retention_days"] == 11
    assert on_disk(stores)["index_max_file_mb"] == 6


def on_disk_or_defaults(tmp_path):
    path = tmp_path / "settings.json"
    return on_disk(tmp_path) if path.exists() else dict(settings.DEFAULT_SETTINGS)


def test_many_threads_each_keep_their_own_change(stores):
    keys = [f"k{i}" for i in range(12)]
    start = threading.Barrier(len(keys))

    def change(key):
        start.wait()
        s = settings.load_settings()
        s[key] = key
        settings.save_settings(s)

    threads = [threading.Thread(target=change, args=(k,)) for k in keys]
    [t.start() for t in threads]
    [t.join() for t in threads]
    saved = on_disk(stores)
    assert [k for k in keys if saved.get(k) != k] == []


def test_a_read_that_began_before_a_save_is_not_what_is_served_after_it(stores, monkeypatch):
    settings.save_settings({"events_retention_days": 1})
    settings._invalidate_caches()
    real = json.load

    def slow(f, *a, **k):
        monkeypatch.setattr(settings.json, "load", real)
        data = real(f, *a, **k)
        settings.save_settings({"events_retention_days": 2})
        return data

    monkeypatch.setattr(settings.json, "load", slow)
    settings.load_settings()
    assert settings.get_setting("events_retention_days") == 2


def test_the_settings_page_and_another_save_at_once(stores, monkeypatch):
    """The settings route checks one value off the event loop; what someone
    else saves while it waits is still there when it has saved."""
    from types import SimpleNamespace

    from starlette.requests import Request

    import routes.auth_routes as auth_routes
    import src.code_assist as code_assist

    def meanwhile(value):
        s = settings.load_settings()
        s["events_retention_days"] = 3
        settings.save_settings(s)
        return value

    monkeypatch.setattr(code_assist, "checked_default", meanwhile)
    monkeypatch.setattr(auth_routes, "require_operator", lambda request: None)
    monkeypatch.setattr(auth_routes, "require_admin", lambda request: None)
    router = auth_routes.setup_auth_routes(SimpleNamespace(is_configured=True))
    route = next(r for r in router.routes
                 if getattr(r, "path", "").endswith("/settings") and "POST" in r.methods)
    body = json.dumps({"code_complete_default": "ep|m"}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": "/api/auth/settings", "headers": [],
                       "query_string": b"", "client": ("127.0.0.1", 1),
                       "app": SimpleNamespace(state=SimpleNamespace())}, receive)
    asyncio.run(route.endpoint(request))
    assert on_disk(stores)["code_complete_default"] == "ep|m"
    assert on_disk(stores)["events_retention_days"] == 3
