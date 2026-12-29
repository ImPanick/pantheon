# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3300`. A labeled chat's words go by neither push nor mail.

The owner, 2026-12-22: *"Knock them out"*, answering whether notifications
about labeled chats should go out by push and mail without their text. A push
is sealed with P-256 for the browser's push service (RFC 8291), which has no
post-quantum option, and a mail crosses servers nobody here chose. So:

* a notification about a labeled chat, its snapshot or a labeled Apollo goal
  reaches devices and mail with a fixed sentence, and the inbox keeps the
  words;
* one about anything else goes out as it always did;
* a tool approval in a labeled chat names the tool, never what it would do,
  and a chat that cannot be read counts as labeled.
"""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    from src import notifications, web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="olivia", members=("bob",))
    pushed, mailed = [], []

    async def push(owner, message, **_kw):
        pushed.append((owner, message))
        return []

    monkeypatch.setattr(web_push, "has_devices", lambda owner: owner == "bob")
    monkeypatch.setattr(web_push, "send_to_owner", push)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    monkeypatch.setattr(notifications, "_mail",
                        lambda account_id, row, words=None: mailed.append(words) or True)
    s = SessionLocal()
    s.add(cdb.Session(id="s-health", name="Results", endpoint_url="http://x", model="m",
                      label_set="health"))
    s.add(cdb.Session(id="s-plain", name="Lunch", endpoint_url="http://x", model="m"))
    s.add(cdb.ChatSnapshot(id="snap-1", session_id="s-health", owner_id="x", title="Results"))
    s.add(cdb.ApolloTask(id="g-health", owner="olivia", title="Biopsy follow-up",
                         label_set="health"))
    for name, chat in (("health", "s-health"), ("plain", "s-plain")):
        s.add(cdb.InfraPlan(id=f"plan-{name}", account="bob", session_id=chat, title="Move the lab's server", plan="{}"))
        s.add(cdb.HostLongJob(id=f"job-{name}", host_id="h", host_name="lab", command="reboot", session_id=chat,
                              began_at=datetime.now(), spoken_at=datetime.now()))
    s.commit()
    s.close()
    yield SimpleNamespace(db=SessionLocal, id=manager.account_id, pushed=pushed, mailed=mailed)
    engine.dispose()


def _send(world, subject, title="olivia shared the chat Results with you", body="A1C 9.1"):
    from src import notifications
    notifications.save_settings(world.id("bob"), {"mail": True})
    (rid,) = notifications.file([world.id("bob")], kind="share", actor_id=world.id("olivia"),
                                title=title, body=body, subject=subject)
    asyncio.run(notifications._deliver_row(rid))
    return rid


@pytest.mark.parametrize("subject,quiet", [
    ("chat:s-health", True), ("snapshot:snap-1", True), ("goal:g-health", True),
    ("chat:s-plain", False), ("board:b1", False), ("", False), ("chat:gone", True),
    ("plan-health", True), ("plan-plain", False), ("job-health", True), ("job-plain", False),
    ("snapshot:gone", True), ("goal:gone", True),
])
def test_which_subjects_are_labeled(world, subject, quiet):
    from src.notifications import labeled_subject
    s = world.db()
    try:
        assert labeled_subject(s, subject) is quiet
    finally:
        s.close()


def test_a_labeled_chats_notification_goes_out_without_its_words(world):
    from src import notifications
    rid = _send(world, "chat:s-health")
    (owner, msg), = world.pushed
    assert owner == "bob"
    assert (msg["title"], msg["body"]) == (notifications.QUIET_TITLE, notifications.QUIET_BODY)
    assert "A1C" not in str(msg) and "Results" not in str(msg)
    assert world.mailed == [(notifications.QUIET_TITLE, notifications.QUIET_BODY)]
    item = next(i for i in notifications.inbox(world.id("bob"))["items"] if i["id"] == rid)
    assert (item["title"], item["body"]) == ("olivia shared the chat Results with you", "A1C 9.1"), \
        "the inbox, read over Pantheon's own connection, keeps the words"


def test_anything_else_goes_out_as_it_always_did(world):
    _send(world, "chat:s-plain", title="olivia shared the chat Lunch with you", body="Tacos?")
    (_, msg), = world.pushed
    assert (msg["title"], msg["body"]) == ("olivia shared the chat Lunch with you", "Tacos?")
    assert world.mailed == [("olivia shared the chat Lunch with you", "Tacos?")]


def _card(session_id="s-health"):
    return SimpleNamespace(tool_name="shell_exec", content="cat ~/labs/a1c.txt\nmore",
                           approval_id="a" * 20, session_id=session_id, held_by_run=False,
                           expires_at=0, owner="bob")


def test_an_approval_in_a_labeled_chat_names_the_tool_and_nothing_it_would_do(world):
    from src import web_push
    assert web_push._chat_is_labeled("s-health") is True
    assert web_push._chat_is_labeled("s-plain") is False
    quiet = web_push.approval_message(_card(), labeled=True)
    assert "a1c" not in quiet["body"] and quiet["body"].endswith("in a labeled chat")
    loud = web_push.approval_message(_card("s-plain"))
    assert "cat ~/labs/a1c.txt" in loud["body"]


def test_the_approval_push_asks_the_database_and_stays_quiet_when_it_cannot(world, monkeypatch):
    from src import web_push
    sent = []

    async def push(owner, message, **_kw):
        sent.append(message)

    monkeypatch.setattr(web_push, "send_to_owner", push)
    asyncio.run(web_push._push_approval(_card()))
    asyncio.run(web_push._push_approval(_card("s-plain")))
    assert "a1c" not in sent[0]["body"] and "a1c" in sent[1]["body"]

    import core.database as cdb

    def broken():
        raise RuntimeError("database away")

    monkeypatch.setattr(cdb, "SessionLocal", broken)
    assert web_push._chat_is_labeled("s-plain") is True, "unknown reads as labeled"


def test_a_plan_waiting_in_a_labeled_chat_keeps_its_title_home(world):
    """A plan's card says what it gets the person, and that is the chat's own words too."""
    from src import web_push
    plan = {"kind": "infra_plan", "title": "Move the lab's server", "steps": [{}]}
    card = SimpleNamespace(**{**vars(_card()), "tool_name": "infra", "shown": plan})
    assert "lab's server" in web_push.approval_message(card)["title"]
    quiet = web_push.approval_message(card, labeled=True)
    assert "lab's server" not in str(quiet) and quiet["body"].endswith("in a labeled chat")


def test_what_apollo_mapped_from_a_labeled_chat_is_not_named(world):
    from src import infra_learn, notifications
    infra_learn._tell("bob", ["Lab results server"], "s-health")
    row = notifications.inbox(world.id("bob"))["items"][0]
    asyncio.run(notifications._deliver_row(row["id"]))
    assert "Lab results server" in row["title"] and "Lab" not in str(world.pushed[-1][1])
