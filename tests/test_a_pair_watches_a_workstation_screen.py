# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2570`. The owner of a workstation invites someone in a group with them to
watch their screen, and can hand them the mouse and keyboard for a session;
an admin's watch is audited and shown to the person in a banner.

Team collaboration plan, phase 10 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*): "No shared desktops in v1. Add a pair view:
the owner invites a group member to watch, and can hand control for a
session. Admin watching gets an audit row and a visible banner. Android stays
one per person." What these hold:

* only someone in a group with the owner can be invited, by the owner alone;
  they see nothing until they join, and they answer it, nobody else;
* only the owner hands control over and takes it back; taking it back, or
  ending the pair, cuts the guest's live view here and on every other copy;
* leaving the group ends the pair at the next look; an erasure ends them and
  an export lists them; every step is a row of the access audit;
* through the routes, with a real daemon: the guest watches as `watch`, is
  refused input until handed control, then drives as `person`; the owner
  taking control back closes the guest's stream; an admin's watch writes one
  audit row per watch and puts their name in the person's banner;
* the phone's routes take no `person`, so nobody watches another's phone;
* the window's words for the banner and the pairs (`workstationPair.js`).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import workstation_pairs as WP
from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    cuts = []
    monkeypatch.setattr(WP, "_cutters", [cuts.append])
    sent = []
    from src import bus
    monkeypatch.setattr(bus, "publish", lambda topic, body, **kw: sent.append((topic, body)))
    WP._reset_for_tests()
    yield SimpleNamespace(db=SessionLocal, am=manager, id=manager.account_id, cuts=cuts, sent=sent)
    WP._reset_for_tests()
    engine.dispose()


def _ops(w, *members):
    from src import groups
    gid = groups.create(w.am, "ada", "Ops")["id"]
    for name in members:
        groups.add_member(w.am, "ada", gid, name)
    return gid


def _refused(fn, status):
    with pytest.raises(WP.PairRefused) as e:
        fn()
    assert e.value.status == status, e.value.sentence
    return e.value


def _audit():
    from src import events
    return [(r["action"], r["actor"], r["subject"]) for r in events.access_audit_rows()]


def _inbox(w, name):
    from src import notifications
    return [i["title"] for i in notifications.inbox(w.id(name))["items"]]


# ── inviting and joining ────────────────────────────────────────────────────

def test_only_someone_in_a_group_with_the_owner_is_invited_and_hears_of_it(world):
    w = world
    _ops(w, "bob", "carol")
    _refused(lambda: WP.invite(w.am, "bob", "bob"), 400)
    _refused(lambda: WP.invite(w.am, "bob", "dave"), 403)     # not in a group with bob
    _refused(lambda: WP.invite(w.am, "bob", "nobody"), 404)
    pair = WP.invite(w.am, "bob", "Carol")
    assert pair["state"] == "invited" and pair["owner"] == "bob" and pair["guest"] == "carol"
    assert WP.invite(w.am, "bob", "carol")["id"] == pair["id"], "asking twice is the same invitation"
    assert any("invites you to watch their workstation screen" in t for t in _inbox(w, "carol"))
    assert ("pair_invite", "bob", "carol") in _audit()
    listed = WP.list_for(w.am, "carol")
    assert [p["id"] for p in listed["theirs"]] == [pair["id"]] and listed["mine"] == []
    assert {m["username"] for m in WP.list_for(w.am, "bob")["mates"]} == {"ada", "carol"}


def test_a_screen_has_at_most_five_guests(world, monkeypatch):
    w = world
    monkeypatch.setattr(WP, "MAX_GUESTS", 1)
    _ops(w, "bob", "carol", "dave")
    WP.invite(w.am, "bob", "carol")
    _refused(lambda: WP.invite(w.am, "bob", "dave"), 409)


def test_only_the_guest_answers_and_nothing_is_seen_before_they_join(world):
    w = world
    _ops(w, "bob", "carol", "dave")
    pair = WP.invite(w.am, "bob", "carol")
    assert WP.access(w.am, "carol", "bob") is None
    _refused(lambda: WP.answer(w.am, "bob", pair["id"], True), 403)
    _refused(lambda: WP.answer(w.am, "dave", pair["id"], True), 404)
    assert WP.answer(w.am, "carol", pair["id"], True)["state"] == "joined"
    _refused(lambda: WP.answer(w.am, "carol", pair["id"], True), 409)
    assert WP.access(w.am, "carol", "bob") == {"id": pair["id"], "control": False}
    assert WP.access(w.am, "bob", "carol") is None, "a pair goes one way"
    assert WP.access(w.am, "dave", "bob") is None
    declined = WP.invite(w.am, "bob", "dave")
    assert WP.answer(w.am, "dave", declined["id"], False)["state"] == "declined"
    assert WP.access(w.am, "dave", "bob") is None
    actions = [a for a, *_ in _audit()]
    assert {"pair_join", "pair_decline"} <= set(actions)


# ── control, ending, leaving ────────────────────────────────────────────────

def test_only_the_owner_hands_control_and_taking_it_back_cuts_the_guests_view(world):
    w = world
    _ops(w, "bob", "carol")
    pair = WP.invite(w.am, "bob", "carol")
    _refused(lambda: WP.hand_control(w.am, "bob", pair["id"], True), 409)   # not joined yet
    WP.answer(w.am, "carol", pair["id"], True)
    _refused(lambda: WP.hand_control(w.am, "carol", pair["id"], True), 403)
    assert WP.hand_control(w.am, "bob", pair["id"], True)["control"] is True
    assert WP.access(w.am, "carol", "bob")["control"] is True
    assert w.cuts == []
    assert WP.hand_control(w.am, "bob", pair["id"], False)["control"] is False
    assert w.cuts == [pair["id"]] and (WP.TOPIC, {"cut": pair["id"]}) in w.sent
    from src import events
    rows = [r for r in events.access_audit_rows() if r["action"] == "pair_control"]
    assert [r["detail"]["control"] for r in rows] == [False, True], "newest first"


def test_either_of_them_ends_it_and_the_view_is_cut(world):
    w = world
    _ops(w, "bob", "carol")
    pair = WP.invite(w.am, "bob", "carol")
    WP.answer(w.am, "carol", pair["id"], True)
    assert WP.end(w.am, "carol", pair["id"])["state"] == "ended"
    assert WP.access(w.am, "carol", "bob") is None and w.cuts == [pair["id"]]
    assert ("pair_end", "carol", "bob") in _audit()
    again = WP.invite(w.am, "bob", "carol")
    assert again["id"] != pair["id"], "an ended pair is not reopened"


def test_another_copy_cutting_a_view_closes_this_copys(world):
    WP._heard({"cut": "p-1"}, "other-copy")
    WP._heard({"nonsense": 1}, "other-copy")
    assert world.cuts == ["p-1"]


def test_leaving_the_group_ends_the_pair_at_the_next_look(world):
    from src import groups
    w = world
    gid = _ops(w, "bob", "carol")
    pair = WP.invite(w.am, "bob", "carol")
    WP.answer(w.am, "carol", pair["id"], True)
    groups.remove_member(w.am, "carol", gid, "carol")
    assert WP.access(w.am, "carol", "bob") is None
    assert WP.list_for(w.am, "bob")["mine"] == []
    assert w.cuts == [pair["id"]]


def test_an_erasure_ends_its_pairs_and_takes_its_marks_and_an_export_lists_them(world):
    from core.database import WorkstationWatch
    w = world
    _ops(w, "bob", "carol")
    pair = WP.invite(w.am, "bob", "carol")
    WP.answer(w.am, "carol", pair["id"], True)
    WP.seen(w.am, "bob", "carol", "pair")
    exported = WP.export_for(w.id("carol"))
    assert exported == [{"my_screen": False, "with": "bob", "state": "joined",
                         "invited_at": pair["invited_at"], "joined_at": exported[0]["joined_at"],
                         "ended_at": None}]
    assert WP.forget_account(w.id("carol")) == 1
    assert WP.access(w.am, "carol", "bob") is None and w.cuts == [pair["id"]]
    db = w.db()
    try:
        assert db.query(WorkstationWatch).count() == 0
    finally:
        db.close()


# ── who is looking ──────────────────────────────────────────────────────────

def test_an_admins_watch_is_one_audit_row_and_a_name_in_the_banner(world, monkeypatch):
    from datetime import timedelta
    from core.database import WorkstationWatch
    w = world
    WP.seen(w.am, "bob", "ada", "admin")
    WP.seen(w.am, "bob", "ada", "admin")      # within the mark's pace: nothing more
    WP._reset_for_tests()
    WP.seen(w.am, "bob", "ada", "admin")      # the same watch, moved on: no new row
    assert [a for a in _audit() if a[0] == "admin_watch"] == [("admin_watch", "ada", "bob")]
    shown = WP.watchers(w.am, "bob")
    assert [(x["username"], x["kind"]) for x in shown] == [("ada", "admin")]
    assert WP.watchers(w.am, "ada") == []
    WP.seen(w.am, "bob", "bob", "admin")      # one's own screen leaves no mark
    db = w.db()
    try:
        row = db.query(WorkstationWatch).one()
        row.last_seen = row.last_seen - timedelta(seconds=WP.WATCH_GAP_S + 5)
        db.commit()
    finally:
        db.close()
    assert WP.watchers(w.am, "bob") == [], "a mark older than the lapse is nobody looking"
    WP._reset_for_tests()
    WP.seen(w.am, "bob", "ada", "admin")      # after the gap: a new watch, a new row
    assert len([a for a in _audit() if a[0] == "admin_watch"]) == 2


def test_the_audit_knows_every_pair_action():
    from src import events
    from src import notifications
    assert {"pair_invite", "pair_join", "pair_decline", "pair_control", "pair_end",
            "admin_watch"} <= set(events.ACCESS_AUDIT_ACTIONS)
    assert "pair" in notifications.KINDS and notifications.KIND_WORDS["pair"]


# ── through the routes, with a real daemon ──────────────────────────────────

from test_the_workstation_desktop_is_live import (  # noqa: E402,F401 — fixtures
    ORIGIN, STREAM, _connect, client_dir, kasm, live, no_chown, station)
from test_the_workstation_is_admin_controlled import (  # noqa: E402,F401 — fixtures
    ADMIN, ALLOWED, ALSO, PLAIN, app, as_user, auth, datadir, switch_on)


@pytest.fixture
def pair_world(live, auth, monkeypatch):
    import core.auth
    import core.database as cdb
    from src import groups, web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", auth)
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    WP._reset_for_tests()
    gid = groups.create(auth, ADMIN, "Builders")["id"]
    groups.add_member(auth, ADMIN, gid, ALLOWED)
    groups.add_member(auth, ADMIN, gid, ALSO)
    yield live
    WP._reset_for_tests()
    engine.dispose()


def test_a_guest_watches_once_joined_and_drives_only_while_handed_control(pair_world):
    from starlette.websockets import WebSocketDisconnect
    owner, guest = as_user(pair_world, ALLOWED), as_user(pair_world, ALSO)
    assert guest.get(f"/api/workstation/desktop?person={ALLOWED}").status_code == 403
    assert guest.post("/api/workstation/pair", json={"person": PLAIN}).status_code == 403
    r = owner.post("/api/workstation/pair", json={"person": ALSO})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert guest.get(f"/api/workstation/screen?person={ALLOWED}").status_code == 403, "not joined yet"
    assert owner.post(f"/api/workstation/pair/{pid}/join").status_code == 403
    assert guest.post(f"/api/workstation/pair/{pid}/join").json()["state"] == "joined"
    listed = guest.get("/api/workstation/pair").json()
    assert [p["owner"] for p in listed["theirs"]] == [ALLOWED]

    body = guest.get(f"/api/workstation/desktop?person={ALLOWED}").json()
    assert body["watching"] is True and body["control"] is False
    with _connect(guest, f"{STREAM}?person={ALLOWED}", subprotocols=["binary"]) as ws:
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"watch:r"
    assert guest.post(f"/api/workstation/input?person={ALLOWED}",
                      json={"action": "click", "x": 1, "y": 1}).status_code == 403
    assert guest.post(f"/api/workstation/control?person={ALLOWED}",
                      json={"holder": "person"}).status_code == 403
    assert {w["username"]: w["kind"] for w in owner.get("/api/workstation/watchers").json()["watchers"]} \
        == {ALSO: "pair"}

    assert guest.post(f"/api/workstation/pair/{pid}/control", json={"control": True}).status_code == 403
    assert owner.post(f"/api/workstation/pair/{pid}/control", json={"control": True}).json()["control"]
    assert guest.get(f"/api/workstation/desktop?person={ALLOWED}").json()["control"] is True
    with _connect(guest, f"{STREAM}?person={ALLOWED}", subprotocols=["binary"]) as ws:
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"person:r"
        assert guest.post(f"/api/workstation/control?person={ALLOWED}",
                          json={"holder": "person"}).status_code == 200
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"person:rw"
        assert guest.post(f"/api/workstation/input?person={ALLOWED}",
                          json={"action": "click", "x": 1, "y": 1}).status_code == 200
        # The owner takes control back: the guest's live view is cut at once.
        assert owner.post(f"/api/workstation/pair/{pid}/control", json={"control": False}).status_code == 200
        with pytest.raises(WebSocketDisconnect) as e:
            for _ in range(5):
                ws.send_bytes(b"who")
                ws.receive_bytes()
        assert e.value.code == 4403
    owner.post("/api/workstation/control", json={"holder": "agent"})
    assert guest.post(f"/api/workstation/input?person={ALLOWED}",
                      json={"action": "click", "x": 1, "y": 1}).status_code == 403
    assert guest.request("DELETE", f"/api/workstation/pair/{pid}").json()["state"] == "ended"
    assert guest.get(f"/api/workstation/screen?person={ALLOWED}").status_code == 403


def test_an_admin_watching_is_audited_and_named_in_the_persons_banner(pair_world):
    from src import events
    admin, person = as_user(pair_world, ADMIN), as_user(pair_world, ALLOWED)
    assert person.get("/api/workstation/watchers").json() == {"watchers": []}
    assert admin.get(f"/api/workstation/screen?person={ALLOWED}").status_code in (200, 304)
    assert admin.get(f"/api/workstation/control?person={ALLOWED}").status_code == 200
    rows = [r for r in events.access_audit_rows() if r["action"] == "admin_watch"]
    assert [(r["actor"], r["subject"]) for r in rows] == [(ADMIN, ALLOWED)]
    shown = person.get("/api/workstation/watchers").json()["watchers"]
    assert [(x["username"], x["kind"]) for x in shown] == [(ADMIN, "admin")]
    # An admin still never drives another person's screen.
    assert admin.post(f"/api/workstation/input?person={ALLOWED}",
                      json={"action": "click", "x": 1, "y": 1}).status_code == 403


def test_the_phone_stays_one_per_person():
    import inspect
    from routes.workstation_routes import setup_workstation_routes
    router = setup_workstation_routes()
    phone = [r for r in router.routes if "/phone" in getattr(r, "path", "")]
    assert phone, "the phone's routes moved"
    for route in phone:
        assert "person" not in inspect.signature(route.endpoint).parameters, route.path


# ── the window's words (`workstationPair.js`) ───────────────────────────────

@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_banner_and_the_pairs_say_who_in_plain_words(tmp_path):
    shutil.copy(ROOT / "static" / "js" / "workstationPair.js", tmp_path / "workstationPair.js")
    shutil.copy(ROOT / "static" / "js" / "toolWindowZOrder.js", tmp_path / "toolWindowZOrder.js")
    (tmp_path / "case.mjs").write_text("""
import { bannerSentence, pairLine } from './workstationPair.js';
console.log(JSON.stringify({
  none: bannerSentence([]),
  admin: bannerSentence([{ kind: 'admin', username: 'ada', display_name: 'Ada' }]),
  both: bannerSentence([{ kind: 'admin', username: 'ada', display_name: 'Ada' },
                        { kind: 'admin', username: 'al', display_name: 'Al' },
                        { kind: 'pair', username: 'cy', display_name: 'Cy' }]),
  invited: pairLine({ mine: true, state: 'invited', guest: 'cy', guest_display: 'Cy' }),
  driving: pairLine({ mine: true, state: 'joined', control: true, guest: 'cy', guest_display: 'Cy' }),
  asked: pairLine({ mine: false, state: 'invited', owner: 'bo', owner_display: 'Bo' }),
  watching: pairLine({ mine: false, state: 'joined', control: false, owner: 'bo', owner_display: 'Bo' }),
}));
""")
    done = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["none"] == ""
    assert out["admin"] == "An admin, Ada, is watching your workstation screen."
    assert out["both"] == ("Admins Ada, Al are watching your workstation screen. "
                           "Cy is watching your workstation screen at your invitation.")
    assert out["invited"] == "Cy: invited, not joined yet"
    assert out["driving"] == "Cy: watching, with your mouse and keyboard"
    assert out["asked"] == "Bo invites you to watch their screen"
    assert out["watching"] == "Bo's screen: you are watching"
