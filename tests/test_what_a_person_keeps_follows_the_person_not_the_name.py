# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a person keeps follows the person, not the name.

Deleting an account erases what was filed under its name (`B2450`), and renaming
one moves it, so a later account with the old name starts empty. Some stores
beside the database were on neither list: service connections with their keys,
the browsers a person's notifications go to, mail waiting to be sent and what was
read from their mail, skill groups, their own agents, Apollo's goal leads, their
projects folder; and a rename left the tables filed under `account` (the vault,
the machine map, git sign-ins) behind. Each is erased, moved and held with the
rest now (`src/named_stores.py`).

Driven through the real app: one person fills the stores, an admin deletes or
renames them, and the next account with that name looks.
"""
from __future__ import annotations

import textwrap

import pytest

from tests.helpers.gated_app import gated_app_probe

PROBE = textwrap.dedent('''
    import sqlite3
    from pathlib import Path
    from routes.email_helpers import SCHEDULED_DB
    from src import web_push
    from src.agents.catalogue import own_root
    from src.constants import DATA_DIR
    from src.tool_execution import projects_root

    ada = client(ADMIN)
    PW = "another-horse-battery"
    KEY = ("BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfYCA_0QTpQtUbVlUls0VJXg7A8u-"
           "Ts1XbjhazAkj7I99e8QcYP7DkM")

    def person(name):
        if ada.post("/api/auth/users", json={"username": name, "password": PW}).status_code != 200:
            return None
        _tokens[name] = _auth.create_session_trusted(name)
        return client(name)

    def fill(c, name):
        assert c.post("/api/auth/integrations", json={
            "name": "Deploy", "type": "custom", "base_url": "https://deploy.example",
            "api_key": "kept-key"}).status_code == 200
        assert c.post("/api/push/subscriptions", json={"subscription": {
            "endpoint": "https://fcm.googleapis.com/fcm/send/" + name,
            "keys": {"p256dh": KEY, "auth": "A" * 22}}}).status_code == 200
        assert c.post("/api/skills/groups", json={"title": "Mine", "skills": []}).status_code == 200
        assert c.post("/api/email/schedule", json={"to": "x@example.test", "subject": "Later",
            "body": "b", "send_at": "2037-01-01T10:00:00Z"}).json()["success"]
        assert c.post("/api/vault/mine/items", json={"kind": "login", "label": "Router",
            "username": "root", "secret": "kept", "addresses": ["https://r.example"]}).status_code == 200
        for folder in (own_root(name) + "/helper", projects_root(name) + "/site"):
            os.makedirs(folder, exist_ok=True)
            Path(folder, "AGENT.md").write_text("mine")

    def files(name):
        return sorted(k for k, d in (("agents", own_root(name)), ("projects", projects_root(name, create=False)))
                      if any(f for _r, _d, f in os.walk(d)))

    def sees(c, name):
        return c and {
            "connections": [i["name"] for i in c.get("/api/auth/integrations").json()["integrations"]],
            "devices": [d["endpoint"].rsplit("/", 1)[1] for d in c.get("/api/push/subscriptions").json()["devices"]],
            "groups": [g["title"] for g in c.get("/api/skills/collections").json()["groups"]],
            "mail": [m["subject"] for m in c.get("/api/email/scheduled").json()["scheduled"]],
            "vault": [i["label"] for i in c.get("/api/vault/mine").json()["items"]],
            "files": files(name)}

    def raw():
        conn = sqlite3.connect(str(SCHEDULED_DB))
        rows = conn.execute("select owner from scheduled_emails").fetchall()
        conn.close()
        return [r[0] for r in rows]

    # Someone else's things, to stay as they are throughout.
    carol = person("carol"); fill(carol, "carol")

    # Deleted, then the name is given to someone new.
    fill(person("dave"), "dave")
    RESULT["full"] = sees(client("dave"), "dave")
    gone = ada.request("DELETE", "/api/auth/users", json={"username": "dave"}).json()
    RESULT["deleted"] = {"left": gone["left"], "mail_owners": raw(),
        "file": "dave" in Path(DATA_DIR, "integrations.json").read_text()}
    RESULT["next_dave"] = sees(person("dave"), "dave")

    # Renamed: it all goes along, and the old name starts empty.
    fill(person("erin"), "erin")
    said = ada.put("/api/auth/users/erin/rename", json={"username": "erica"})
    _tokens["erica"] = _auth.create_session_trusted("erica")
    RESULT["erica"] = sees(client("erica"), "erica")
    RESULT["key_opens"] = [client("erica").post(
        "/api/vault/mine/items/" + i["id"] + "/reveal", json={"password": PW}).json().get("secret")
        for i in client("erica").get("/api/vault/mine").json()["items"]]
    RESULT["next_erin"] = sees(person("erin"), "erin")

    # With a workstation, whose homes keep the name they were made for, the old
    # name is held, and only the person who had it can take it back.
    import src.workstation_client as wc
    person("frank"); person("gina")
    wc.enabled = lambda: True
    assert ada.put("/api/auth/users/frank/rename", json={"username": "francis"}).status_code == 200
    RESULT["held"] = {
        "new": ada.post("/api/auth/users", json={"username": "frank", "password": PW}).status_code,
        "someone_else": ada.put("/api/auth/users/gina/rename", json={"username": "frank"}).status_code,
        "back": ada.put("/api/auth/users/francis/rename", json={"username": "frank"}).status_code}
    RESULT["carol"] = sees(client("carol"), "carol")
''')

EMPTY = {"connections": [], "devices": [], "groups": [], "mail": [], "vault": [], "files": []}


def _full(name):
    return {"connections": ["Deploy"], "devices": [name], "groups": ["Mine"], "mail": ["Later"],
            "vault": ["Router"], "files": ["agents", "projects"]}


@pytest.fixture(scope="module")
def answers(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("named_stores"), PROBE)


def test_a_deleted_persons_stores_are_erased_and_the_next_of_that_name_starts_empty(answers):
    assert answers["full"] == _full("dave")
    assert answers["deleted"] == {"left": [], "mail_owners": ["carol"], "file": False}
    assert answers["next_dave"] == EMPTY


def test_a_renamed_person_keeps_every_store_and_the_old_name_starts_empty(answers):
    assert answers["erica"] == _full("erin")
    assert answers["key_opens"] == ["kept"]
    assert answers["next_erin"] == EMPTY


def test_with_a_workstation_the_old_name_is_held_for_the_person_who_had_it(answers):
    assert answers["held"] == {"new": 409, "someone_else": 409, "back": 200}


def test_nobody_elses_things_are_touched(answers):
    assert answers["carol"] == _full("carol")
