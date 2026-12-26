# SPDX-License-Identifier: AGPL-3.0-or-later
"""Everyone's preferences are one file: a page, a calendar sync and an account
change saving at once each keep their own change and the others'."""
import json
import threading

import pytest

import routes.prefs_routes as prefs


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(prefs, "PREFS_FILE", str(tmp_path / "user_prefs.json"))
    prefs._save_for_user("ada", {"theme": "dark"})
    prefs._save_for_user("bo", {"theme": "light"})
    return tmp_path / "user_prefs.json"


def held():
    return prefs._load()["_users"]


def test_two_keys_of_one_person_saved_at_once(store):
    page, sync = prefs._load_for_user("ada"), prefs._load_for_user("ada")
    page["code_editor"] = {"size": 14}
    prefs._save_for_user("ada", page)
    sync["caldav_accounts"] = [{"id": "1"}]
    prefs._save_for_user("ada", sync)
    assert held()["ada"] == {"theme": "dark", "code_editor": {"size": 14}, "caldav_accounts": [{"id": "1"}]}


def test_a_change_to_the_whole_file_keeps_what_was_saved_since(store):
    everyone = prefs._load()
    prefs._save_for_user("bo", {"theme": "sepia"})
    everyone["_users"]["ada"].pop("theme")
    prefs._save(everyone)
    assert held() == {"ada": {}, "bo": {"theme": "sepia"}}


def test_an_erased_accounts_preferences_are_not_made_again(store):
    late = prefs._load_for_user("ada")
    everyone = prefs._load()
    del everyone["_users"]["ada"]
    prefs._save(everyone)
    late["tasks_opened"] = True
    prefs._save_for_user("ada", late)
    assert held() == {"bo": {"theme": "light"}}


def test_a_new_persons_first_preference_is_saved(store):
    first = prefs._load_for_user("cy")
    first["theme"] = "dark"
    prefs._save_for_user("cy", first)
    assert held()["cy"] == {"theme": "dark"}


def test_many_people_at_once(store):
    people = [f"p{i}" for i in range(12)]
    start = threading.Barrier(len(people))

    def save(name):
        start.wait()
        mine = prefs._load_for_user(name)
        mine["theme"] = name
        prefs._save_for_user(name, mine)

    threads = [threading.Thread(target=save, args=(p,)) for p in people]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert {p: held().get(p) for p in people} == {p: {"theme": p} for p in people}
    assert json.loads(store.read_text(encoding="utf-8"))["_users"]["ada"] == {"theme": "dark"}
