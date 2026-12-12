# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2555`. A person hears when someone names them or shares with them.

Team collaboration plan, phase 4 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). Each person has an inbox (the bell beside
Settings); a row lands in it when someone writes `@their-name` in a card
comment or a design note they can open, and when a board, design or note is
shared with them or their group. It also reaches their devices by push, and
by mail if they asked, except during their quiet hours, when it waits. What
these hold:

* `@name` is read one way: an address names nobody, a name is an account,
  and only a person who can already open the thing hears of it;
* nobody hears of their own act, a muted kind is not filed, and a change
  that is rolled back files nothing;
* a share reaches the person, or each person in the group at the time;
* quiet hours run over midnight in the person's own time zone, and a row
  waits them out, then goes out once;
* the inbox, its read marks and its settings are each person's own;
* an erasure takes a person's inbox and settings, and the export lists them.
"""
import asyncio
import json
import os
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="olivia",
                        members=("bob", "carol", "dave"))
    devices = set()
    pushed = []

    async def push(owner, message, **_kw):
        pushed.append((owner, message))
        return []

    monkeypatch.setattr(web_push, "has_devices", lambda owner: owner in devices)
    monkeypatch.setattr(web_push, "send_to_owner", push)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    yield SimpleNamespace(db=SessionLocal, am=manager, id=manager.account_id,
                          devices=devices, pushed=pushed, tmp=tmp_path)
    engine.dispose()


def _board(w):
    """Olivia's board OPS, shared with Bob (editor) and Carol (viewer)."""
    from core.database import Board, BoardColumn, Card
    from src import access
    s = w.db()
    s.add(Board(id="b1", owner="olivia", owner_id=w.id("olivia"), key="OPS", name="Ops", members="[]"))
    s.add(BoardColumn(id="c1", board_id="b1", owner="olivia", name="Inbox", kind="inbox"))
    s.add(Card(id="k1", board_id="b1", owner="olivia", number=1, title="Ship it",
               column_id="c1", created_by="olivia"))
    for name, role in (("bob", "editor"), ("carol", "viewer")):
        access.give(s, kind="board", ref="b1", owner_id=w.id("olivia"), principal_id=w.id(name),
                    role=role, by="olivia", label="Ops")
    s.commit()
    s.close()
    _clear(w)


def _clear(w):
    from core.database import Notification
    s = w.db()
    s.query(Notification).delete()
    s.commit()
    s.close()


def _comment(w, who, text):
    from src.boards.service import Actor, comment
    s = w.db()
    try:
        comment(s, Actor(person=who), "k1", text)
        s.commit()
    finally:
        s.close()


def _inbox(w, who):
    from src import notifications
    return notifications.inbox(w.id(who))["items"]


# ── reading `@name` ─────────────────────────────────────────────────────────

def test_a_mention_is_a_name_at_a_word_start_and_an_address_names_nobody():
    from src.mentions import names_in
    assert names_in("@Bob can you look? Thanks @carol.") == ["bob", "carol"]
    assert names_in("mail olivia@example.com or ping x@y") == [], "an address is not a mention"
    assert names_in("@bob @bob (@carol), and @dave-ops") == ["bob", "carol", "dave-ops"]
    assert names_in("") == [] and names_in(None) == []


def test_only_a_person_who_can_open_the_card_hears_and_never_the_one_who_wrote(world):
    _board(world)
    _comment(world, "bob", "@olivia @carol @dave @bob @nobody please look")
    assert [n["title"] for n in _inbox(world, "olivia")] == ["bob mentioned you on OPS-1: Ship it"]
    assert len(_inbox(world, "carol")) == 1, "a viewer can open it, so a viewer hears"
    assert _inbox(world, "dave") == [], "Dave cannot open the board: naming him tells him nothing"
    assert _inbox(world, "bob") == [], "nobody hears about their own comment"
    row = _inbox(world, "olivia")[0]
    assert row["link"] == "#/boards/b1/OPS-1" and row["actor"] == "bob" and row["read"] is False
    assert row["body"] == "@olivia @carol @dave @bob @nobody please look"


def test_a_refused_change_files_nothing(world):
    from src import notifications
    s = world.db()
    notifications.queue(s, [world.id("carol")], kind="mention", actor_id=world.id("bob"), title="x")
    s.rollback()
    s.close()
    assert _inbox(world, "carol") == []


def test_a_muted_kind_is_not_filed(world):
    from src import notifications
    _board(world)
    notifications.save_settings(world.id("carol"), {"muted": ["mention"]})
    _comment(world, "bob", "@carol @olivia")
    assert _inbox(world, "carol") == [] and len(_inbox(world, "olivia")) == 1
    with pytest.raises(notifications.SettingsRefused):
        notifications.save_settings(world.id("carol"), {"muted": ["everything"]})


def test_a_note_on_a_design_tells_only_people_it_is_shared_with(world):
    from src import access
    from src.design_access import add_note, design_access
    s = world.db()
    grant = access.give(s, kind="design", ref="home", scope="p", owner_id=world.id("olivia"),
                        principal_id=world.id("bob"), role="commenter", by="olivia", label="Home")
    s.commit()
    share = grant.id
    s.close()
    _clear(world)
    s = world.db()
    try:
        add_note(s, "bob", design_access(s, "bob", share=share), "@olivia @carol the header is too tall")
    finally:
        s.close()
    assert [n["title"] for n in _inbox(world, "olivia")] == ["bob mentioned you in a note on the design Home"]
    assert _inbox(world, "carol") == []


# ── shares ──────────────────────────────────────────────────────────────────

def test_a_share_tells_the_person_and_a_group_share_tells_each_member(world):
    from src import access, groups
    world.am.users["olivia"]["is_admin"] = True
    gid = groups.create(world.am, "olivia", "Field team")["id"]
    for name in ("carol", "dave"):
        groups.add_member(world.am, "olivia", gid, name)
    _clear(world)
    s = world.db()
    access.give(s, kind="note", ref="n1", owner_id=world.id("olivia"), principal_id=world.id("bob"),
                role="editor", by="olivia", label="Trip")
    access.give(s, kind="board", ref="b9", owner_id=world.id("olivia"), principal_id=gid,
                principal_kind="group", role="viewer", by="olivia", label="Ops")
    s.commit()
    s.close()
    assert [n["title"] for n in _inbox(world, "bob")] == ["olivia shared the note Trip with you as an editor"]
    for name in ("carol", "dave"):
        (row,) = _inbox(world, name)
        assert row["title"] == "olivia shared the board Ops with your group Field team as a viewer"
        assert row["link"] == "#/boards/b9"
    assert _inbox(world, "olivia") == [], "the giver is in the group and hears nothing of her own share"


# ── quiet hours and delivery ────────────────────────────────────────────────

def test_quiet_hours_run_over_midnight_in_the_persons_own_zone():
    from src.notifications import quiet_until
    night = {"quiet_from": "22:00", "quiet_to": "07:00"}
    at = lambda h, m=0: datetime(2026, 12, 11, h, m)   # noqa: E731 — naive UTC, as stored
    assert quiet_until(night, timezone.utc, at(23, 30)) == datetime(2026, 12, 12, 7, 0)
    assert quiet_until(night, timezone.utc, at(6, 59)) == datetime(2026, 12, 11, 7, 0)
    assert quiet_until(night, timezone.utc, at(12)) is None
    assert quiet_until({"quiet_from": None, "quiet_to": None}, timezone.utc, at(23)) is None
    # 08:00 UTC is 23:00 the day before in Anchorage: quiet there until 07:00 local (16:00 UTC).
    assert quiet_until(night, ZoneInfo("America/Anchorage"), at(8)) == datetime(2026, 12, 11, 16, 0)


def test_a_row_waits_out_quiet_hours_then_goes_out_once(world, monkeypatch):
    from src import notifications
    world.devices.add("carol")
    now = datetime.now(timezone.utc)
    around = lambda hours: f"{(now.hour + hours) % 24:02d}:00"   # noqa: E731
    notifications.save_settings(world.id("carol"), {"quiet_from": around(-1), "quiet_to": around(2)})
    (rid,) = notifications.file([world.id("carol")], kind="mention", actor_id=world.id("bob"),
                                title="bob mentioned you", link="#/boards/b1/OPS-1")
    assert rid not in notifications.due(), "quiet now: it waits"
    later = datetime.now(timezone.utc).replace(tzinfo=None).replace(year=2100)
    assert notifications.due(later) == [rid]
    monkeypatch.setattr(notifications, "due", lambda now=None: [rid])
    asyncio.run(notifications.deliver_due())
    asyncio.run(notifications.deliver_due())
    assert world.pushed == [("carol", {"type": "inbox", "title": "bob mentioned you", "body": "",
                                       "tag": f"inbox-{rid}", "link": "#/boards/b1/OPS-1"})], \
        "pushed once, however often the loop comes round"


def test_with_nowhere_to_send_it_the_inbox_is_where_it_stays(world):
    from src import notifications
    (rid,) = notifications.file([world.id("carol")], kind="share", actor_id=world.id("olivia"), title="x")
    assert notifications.due() == [], "no device and no mail: nothing waits to be sent"
    assert _inbox(world, "carol")[0]["id"] == rid


def test_settings_say_what_they_refuse(world):
    from src import notifications
    for bad in ({"quiet_from": "25:00", "quiet_to": "07:00"}, {"quiet_from": "22:00"},
                {"quiet_from": "07:00", "quiet_to": "07:00"}):
        with pytest.raises(notifications.SettingsRefused):
            notifications.save_settings("someone", bad)


# ── the routes: each person's own ───────────────────────────────────────────

def _client(w, name):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.notification_routes import setup_notification_routes
    app = as_person(FastAPI(), name, auth_manager=w.am)
    app.include_router(setup_notification_routes())
    return TestClient(app)


def test_the_inbox_and_its_settings_are_each_persons_own(world):
    from src import notifications
    (mine,) = notifications.file([world.id("carol")], kind="mention", actor_id=world.id("bob"), title="hi carol")
    (theirs,) = notifications.file([world.id("dave")], kind="mention", actor_id=world.id("bob"), title="hi dave")
    carol, dave = _client(world, "carol"), _client(world, "dave")
    got = carol.get("/api/notifications").json()
    assert [n["id"] for n in got["items"]] == [mine] and got["unread"] == 1
    assert carol.post("/api/notifications/read", json={"ids": [theirs]}).json()["marked"] == 0, \
        "someone else's row is not theirs to mark"
    assert dave.get("/api/notifications?unread=true").json()["unread"] == 1
    assert carol.post("/api/notifications/read", json={"all": True}).json() == {"marked": 1, "unread": 0}
    assert carol.post("/api/notifications/read", json={}).status_code == 400
    put = carol.put("/api/notifications/settings", json={"mail": True, "quiet_from": "22:00", "quiet_to": "07:00"})
    assert put.status_code == 200 and put.json()["mail"] is True
    assert dave.get("/api/notifications/settings").json()["mail"] is False
    assert carol.put("/api/notifications/settings", json={"quiet_from": "nope", "quiet_to": "07:00"}).status_code == 400
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.notification_routes import setup_notification_routes
    nobody = as_person(FastAPI(), None, auth_manager=world.am)
    nobody.include_router(setup_notification_routes())
    assert TestClient(nobody).get("/api/notifications").status_code == 401


# ── a person's own data ─────────────────────────────────────────────────────

def test_a_deleted_actor_reads_as_a_former_member_and_an_erasure_takes_the_inbox(world):
    from core.database import NotificationSettings
    from src import notifications
    notifications.file([world.id("carol")], kind="mention", actor_id=world.id("bob"), title="x")
    notifications.save_settings(world.id("carol"), {"mail": True})
    assert world.am.delete_user("bob", "olivia")
    assert _inbox(world, "carol")[0]["actor"] == "Former member"
    assert notifications.forget_account(world.id("carol")) == 1
    assert _inbox(world, "carol") == []
    s = world.db()
    assert s.query(NotificationSettings).count() == 0
    s.close()


def test_the_export_lists_the_inbox_and_how_they_hear(world):
    from src import notifications
    from src.account_data import export_owner
    notifications.file([world.id("carol")], kind="share", actor_id=world.id("olivia"), title="shared")
    notifications.save_settings(world.id("carol"), {"quiet_from": "22:00", "quiet_to": "07:00"})
    out = export_owner(SimpleNamespace(), "carol", auth_manager=world.am)
    try:
        with zipfile.ZipFile(out["path"]) as zf:
            data = json.loads(zf.read("database/notifications.json"))
    finally:
        os.remove(out["path"])
    assert [n["title"] for n in data["notifications"]] == ["shared"]
    assert data["settings"]["quiet_from"] == "22:00"


# ── the browser's half ──────────────────────────────────────────────────────

def _node(script):
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    root = Path(__file__).resolve().parents[1]
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=root,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_comment_box_reads_at_names_as_the_server_does_and_fills_one_in():
    got = _node("""
      const m = await import('./static/js/mentions.js');
      const t = 'thanks @ca';
      const at = m.mentionAt(t, t.length);
      console.log(JSON.stringify({
        at, put: m.insertMention(t, at, 'carol'),
        mid: m.insertMention('hi @ca there', m.mentionAt('hi @ca there', 6), 'carol'),
        bare: m.mentionAt('@', 1),
        mail: m.mentionAt('olivia@ex', 9),
        none: m.mentionAt('no names', 8),
      }));
    """)
    assert got["at"] == {"query": "ca", "start": 7, "end": 10}
    assert got["put"] == {"text": "thanks @carol ", "caret": 14}
    assert got["mid"]["text"] == "hi @carol there"
    assert got["bare"] == {"query": "", "start": 0, "end": 1}, "a bare @ offers everyone"
    assert got["mail"] is None and got["none"] is None


def test_the_bell_counts_and_follows_only_links_inside_pantheon():
    got = _node("""
      const b = await import('./static/js/inbox.js');
      console.log(JSON.stringify({
        counts: [0, 3, 99, 100].map(b.countLabel),
        links: ['#/boards/b1/OPS-1', 'https://example.com', 'javascript:alert(1)', '#/x"><img>', ''].map(b.safeLink),
        when: b.whenLabel('2026-12-11T10:00:00Z', Date.parse('2026-12-11T10:05:00Z')),
      }));
    """)
    assert got["counts"] == ["", "3", "99", "99+"]
    assert got["links"] == ["#/boards/b1/OPS-1", "", "", "", ""]
    assert got["when"] == "5 min ago"
