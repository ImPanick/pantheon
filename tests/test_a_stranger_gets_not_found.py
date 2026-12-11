# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2554`. One table of shares, one answer to "may this person reach it".

Team collaboration plan, phase 3 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). Designs, design systems, notes and boards
were each shared their own way: two tables, names as keys, a board's member
list in JSON. Now every share is a grant (`src/access.py`) filed by account
id, given to a person or to a group, and one resolver answers for all of
them. What these hold:

* a stranger is answered "not found", the owner is the owner, and a share
  reaches exactly the person or group it names;
* the highest live grant wins, a group's grant reaches each person in it
  while they are in it, and an ended or revoked grant reaches nobody;
* every give, change, end and revoke is a row of the hash-chained access
  audit;
* the old rows move into grants once, with a retired copy first, keeping
  each share's id so its link still opens, and move back with `--restore`;
* Admin > Access review lists every live share, ends one or gives it an end,
  and downloads the audit as CSV a spreadsheet will not run; it is an
  admin's alone.
"""
import csv
import io
import json
import os
from datetime import timedelta

import pytest

from tests.helpers.signed_in import ADMIN, MEMBER, as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.access_routes as R
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(R, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", members=(MEMBER, "cyd", "dee"))
    yield type("World", (), {"db": SessionLocal, "am": manager, "tmp": tmp_path,
                             "id": staticmethod(manager.account_id)})
    engine.dispose()


def _give(w, to, role="viewer", *, kind="note", ref="n1", owner=ADMIN, group=False, label="Trip"):
    from src import access
    s = w.db()
    try:
        row = access.give(s, kind=kind, ref=ref, owner_id=w.id(owner),
                          principal_id=to if group else w.id(to), principal_kind="group" if group else "account",
                          role=role, by=owner, label=label)
        s.commit()
        return row.id
    finally:
        s.close()


def _role(w, who, *, kind="note", ref="n1", owner=ADMIN):
    from src import access
    s = w.db()
    try:
        return access.resolve(s, w.id(who), kind, ref, owner_id=w.id(owner))
    finally:
        s.close()


def _group(w, owner, *members):
    from src import groups
    w.am.users[owner]["is_admin"] = True
    gid = groups.create(w.am, owner, f"Team {owner}")["id"]
    for name in members:
        groups.add_member(w.am, owner, gid, name)
    return gid


def _audit(w):
    from src.events import access_audit_rows
    return [r["action"] for r in reversed(access_audit_rows(limit=100))]


# ── the one answer ──────────────────────────────────────────────────────────

def test_a_stranger_gets_nothing_the_owner_is_the_owner_and_a_share_reaches_one_person(world):
    _give(world, MEMBER, "viewer")
    assert _role(world, ADMIN) == "owner"
    assert _role(world, MEMBER) == "viewer"
    assert _role(world, "cyd") is None, "not shared with them: nothing"
    assert _role(world, MEMBER, ref="n2") is None, "a share names one thing, never the next"
    assert _role(world, MEMBER, kind="design") is None, "nor another kind with the same id"


def test_a_stranger_opening_a_shared_note_is_told_it_is_not_found(world):
    from core.database import Note
    from src.design_access import AccessRefused
    from src.note_access import note_access
    s = world.db()
    s.add(Note(id="n1", owner=ADMIN, title="Trip"))
    s.commit()
    s.close()
    _give(world, MEMBER, "editor")
    s = world.db()
    try:
        assert note_access(s, MEMBER, "n1").role == "editor"
        with pytest.raises(AccessRefused) as e:
            note_access(s, "cyd", "n1")
        assert e.value.status == 404
        with pytest.raises(AccessRefused) as gone:
            note_access(s, "cyd", "no-such-note")
        assert gone.value.status == 404 and gone.value.sentence == e.value.sentence, \
            "a note you may not see reads the same as one that does not exist"
    finally:
        s.close()


def test_the_highest_grant_wins_and_a_group_reaches_each_person_while_they_are_in_it(world):
    from src import groups
    gid = _group(world, "dee", MEMBER, "cyd")
    _give(world, MEMBER, "viewer")
    _give(world, gid, "editor", group=True)
    assert _role(world, MEMBER) == "editor", "the group's editor beats the person's viewer"
    assert _role(world, "cyd") == "editor"
    assert _role(world, "dee") == "editor"
    groups.remove_member(world.am, "cyd", gid, "cyd")
    assert _role(world, "cyd") is None, "left the group: the group's share no longer reaches them"
    assert _role(world, MEMBER) == "editor"


def test_an_ended_or_revoked_share_reaches_nobody(world):
    from core.database import Grant
    from src import access
    gid = _give(world, MEMBER, "editor")
    s = world.db()
    row = s.get(Grant, gid)
    with pytest.raises(access.GrantRefused):
        access.set_expiry(s, row, access._now() - timedelta(minutes=1), by=ADMIN)
    access.set_expiry(s, row, access._now() + timedelta(days=1), by=ADMIN)
    s.commit()
    assert _role(world, MEMBER) == "editor", "until it ends"
    row.expires_at = access._now() - timedelta(seconds=1)
    s.commit()
    assert _role(world, MEMBER) is None, "past its end"
    row.expires_at = None
    s.commit()
    access.take_back(s, row, by=ADMIN)
    s.commit()
    s.close()
    assert _role(world, MEMBER) is None, "revoked"
    s = world.db()
    assert s.get(Grant, gid).revoked_at is not None, "a revoked share is kept, for the review"
    s.close()


def test_every_change_is_a_row_of_the_chained_access_audit(world):
    from core.database import Grant
    from src import access
    from src.events import verify_access_audit
    gid = _give(world, MEMBER, "viewer")
    _give(world, MEMBER, "editor")
    s = world.db()
    access.set_expiry(s, s.get(Grant, gid), access._now() + timedelta(days=3), by=ADMIN)
    access.take_back(s, s.get(Grant, gid), by=ADMIN)
    s.commit()
    s.close()
    assert _audit(world) == ["grant", "grant_role", "grant_expiry", "revoke"]
    assert verify_access_audit()["ok"]


def test_a_rolled_back_change_writes_no_audit_row(world):
    from src import access
    s = world.db()
    access.give(s, kind="note", ref="n1", owner_id=world.id(ADMIN), principal_id=world.id(MEMBER),
                role="viewer", by=ADMIN)
    s.rollback()
    s.close()
    assert _audit(world) == [], "the audit says what happened, not what was tried"


def test_a_share_is_refused_its_owner_an_unknown_role_and_past_the_cap(world):
    from src import access
    s = world.db()
    try:
        with pytest.raises(access.GrantRefused):
            access.give(s, kind="note", ref="n1", owner_id=world.id(ADMIN), principal_id=world.id(ADMIN),
                        role="viewer", by=ADMIN)
        with pytest.raises(access.GrantRefused):
            access.give(s, kind="note", ref="n1", owner_id=world.id(ADMIN), principal_id=world.id(MEMBER),
                        role="owner", by=ADMIN)
        with pytest.raises(access.GrantRefused):
            access.give(s, kind="calendar", ref="n1", owner_id=world.id(ADMIN), principal_id=world.id(MEMBER),
                        role="viewer", by=ADMIN)
        access.give(s, kind="note", ref="n1", owner_id=world.id(ADMIN), principal_id=world.id(MEMBER),
                    role="viewer", by=ADMIN, cap=1)
        with pytest.raises(access.GrantRefused) as e:
            access.give(s, kind="note", ref="n1", owner_id=world.id(ADMIN), principal_id=world.id("cyd"),
                        role="viewer", by=ADMIN, cap=1)
        assert "at most 1" in e.value.sentence
    finally:
        s.close()


# ── the move from the old rows, and back ────────────────────────────────────

def _old_rows(w):
    from core.database import Board, DesignShare
    s = w.db()
    s.add(DesignShare(id="sh-design", kind="design", owner=ADMIN, project="shop", ref="home", name="Home",
                      invitee=MEMBER, role="commenter"))
    s.add(DesignShare(id="sh-note", kind="note", owner=ADMIN, project="", ref="n1", name="Trip",
                      invitee="cyd", role="editor"))
    s.add(DesignShare(id="sh-gone", kind="note", owner=ADMIN, project="", ref="n1", name="Trip",
                      invitee="nobody-now", role="viewer"))
    s.add(Board(id="b1", owner=ADMIN, key="OPS", name="Ops",
                members=json.dumps([{"name": MEMBER, "role": "admin"}, {"name": "dee", "role": "viewer"}])))
    s.commit()
    s.close()


def test_the_old_shares_move_once_with_a_retired_copy_and_keep_their_ids(world):
    from core.database import Board, DesignShare, Grant
    from src import access
    _old_rows(world)
    data = world.tmp / "data"
    data.mkdir()
    moved = access.move_old_shares(world.am, str(data))
    assert moved == {"design": 1, "system": 0, "note": 1, "board": 2, "no_account": 1}
    s = world.db()
    try:
        assert s.query(DesignShare).count() == 0
        assert s.get(Board, "b1").members == "[]"
        assert s.get(Grant, "sh-design").principal_id == world.id(MEMBER), "a share's id is kept: its link opens"
        assert s.get(Grant, "sh-design").scope == "shop"
    finally:
        s.close()
    assert _role(world, MEMBER, kind="board", ref="b1") == "manager", "a board's admin is a manager"
    assert _role(world, "dee", kind="board", ref="b1") == "viewer"
    assert _role(world, "cyd") == "editor"
    (folder,) = os.listdir(data / "retired")
    copy = json.loads((data / "retired" / folder / "old-shares.json").read_text())
    assert {r["id"] for r in copy["design_shares"]} == {"sh-design", "sh-note", "sh-gone"}
    assert copy["board_members"][0]["members"][0] == {"name": MEMBER, "role": "admin"}
    assert not (data / "old-shares.json").exists(), "only the retired copy is left"
    assert access.move_old_shares(world.am, str(data)) == {}, "a second start moves nothing"
    assert set(_audit(world)) == {"grant"}


def test_restore_puts_every_share_back_as_the_older_build_reads_it(world):
    from core.database import Board, DesignShare, Grant
    from src import access
    _old_rows(world)
    data = world.tmp / "data"
    data.mkdir()
    access.move_old_shares(world.am, str(data))
    gid = _group(world, "dee", MEMBER)
    _give(world, gid, "viewer", group=True)
    back = access.restore_old_shares(world.am)
    assert back == {"design": 1, "system": 0, "note": 1, "board": 2, "group_kept": 1}
    s = world.db()
    try:
        shares = {r.id: (r.invitee, r.role) for r in s.query(DesignShare).all()}
        assert shares == {"sh-design": (MEMBER, "commenter"), "sh-note": ("cyd", "editor")}
        members = json.loads(s.get(Board, "b1").members)
        assert sorted((m["name"], m["role"]) for m in members) == [(MEMBER, "admin"), ("dee", "viewer")]
        assert [g.principal_kind for g in s.query(Grant).all()] == ["group"], "a group's share has no old form"
    finally:
        s.close()


def test_restore_is_a_command(monkeypatch):
    from src import access
    with pytest.raises(SystemExit):
        access.main([])
    called = []
    import core.database as cdb
    monkeypatch.setattr(cdb, "init_db", lambda: called.append("init"))
    monkeypatch.setattr(access, "restore_old_shares", lambda am: called.append("restore") or {})
    assert access.main(["--restore"]) == 0
    assert called == ["init", "restore"]


def test_the_app_moves_the_old_shares_at_start():
    src = open(os.path.join(os.path.dirname(__file__), "..", "app.py"), encoding="utf-8").read()
    assert src.index("_owner_ids_backfill(auth_manager)") < src.index("_move_old_shares(auth_manager)"), \
        "ids first: a share moves by account id"


# ── Admin > Access review ───────────────────────────────────────────────────

def _client(w, name=ADMIN):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.access_routes as R
    app = as_person(FastAPI(), name, auth_manager=w.am)
    app.include_router(R.setup_access_routes(w.am))
    return TestClient(app)


def test_the_review_is_an_admins_and_lists_who_reaches_what(world):
    gid = _group(world, "dee", "cyd")
    _give(world, MEMBER, "editor", label="Trip")
    _give(world, gid, "viewer", group=True, label="Trip")
    for path in ("/api/admin/access", "/api/admin/access/audit.csv"):
        assert _client(world, MEMBER).get(path).status_code == 403
    data = _client(world).get("/api/admin/access").json()
    rows = {(g["to"], g["to_kind"], g["people"], g["role"], g["owner"], g["item"]) for g in data["grants"]}
    assert rows == {(MEMBER, "account", 1, "editor", ADMIN, "Trip"),
                    ("Team dee", "group", 2, "viewer", ADMIN, "Trip")}
    assert data["audit"]["ok"] is True


def test_an_admin_ends_a_share_now_or_later_and_it_is_logged_as_theirs(world):
    gid = _give(world, MEMBER, "editor")
    c = _client(world)
    assert _client(world, MEMBER).delete(f"/api/admin/access/{gid}").status_code == 403
    assert _client(world, MEMBER).put(f"/api/admin/access/{gid}/expiry",
                                      json={"expires_at": "2099-01-01"}).status_code == 403
    assert c.put(f"/api/admin/access/{gid}/expiry", json={"expires_at": "2001-01-01"}).status_code == 400
    assert c.put(f"/api/admin/access/{gid}/expiry", json={"expires_at": "not a date"}).status_code == 400
    ok = c.put(f"/api/admin/access/{gid}/expiry", json={"expires_at": "2099-01-01T17:00Z"})
    assert ok.status_code == 200 and ok.json()["grant"]["expires"].startswith("2099-01-01T17:00")
    assert c.delete(f"/api/admin/access/{gid}").status_code == 200
    assert c.delete(f"/api/admin/access/{gid}").status_code == 404, "already ended"
    assert _role(world, MEMBER) is None
    from src.events import access_audit_rows
    last = access_audit_rows(limit=1)[0]
    assert (last["action"], last["actor"], last["detail"]["as_admin"]) == ("revoke", ADMIN, True)


def test_the_audit_downloads_as_csv_a_spreadsheet_will_not_run(world):
    _give(world, MEMBER, "viewer", label="=HYPERLINK(\"http://x\")")
    r = _client(world).get("/api/admin/access/audit.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["x-audit-chain"] == "intact"
    rows = list(csv.reader(io.StringIO(r.text)))
    from src.access import AUDIT_CSV_COLUMNS, _cell
    assert tuple(rows[0]) == AUDIT_CSV_COLUMNS
    assert rows[1][2] == "grant" and rows[1][-1], "each row carries its hash"
    detail = json.loads(rows[1][rows[0].index("detail")])
    assert detail["item"].startswith("=HYPERLINK"), "the detail cell is JSON, so it opens with a brace"
    assert _cell("=cmd") == "'=cmd" and _cell("+1") == "'+1" and _cell("plain") == "plain"
