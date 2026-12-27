# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2675`–`B2677` — a group's hosts, the ways in, and who reads which
telemetry (host-access phase H6).

The plan the owner approved on 2026-12-22 (*"Knock them out"*): *"On a
group-owned host, owners and managers have change rights and members have
diagnose, which a Group owner can raise or lower per member. Backend choice:
admin allowlist → Group narrowing → per-host pick. Telemetry: Group grants per
source … so a Group's lead only reads its own sources. Every grant, revoke,
registration … is an `access_audit` row."*

**Measured before this file:** `hosts.may_change` refused every group's host
to everyone but an admin ("until group change rights land"); any backend could
be picked for any host; every telemetry source was readable by anyone holding
`can_query_telemetry`; and registering, editing or removing a host left no
audit row.

Driven: the real host and telemetry-source modules on a real SQLite database
with real groups and members, the real settings round trip (kept in memory),
and the real routes through FastAPI's test client.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import hosts as H

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOvKbmUbVk/0lrZ8mMlnRVbM6DmQ8gVR5o6tXWb0Q6Ex"
PEOPLE = {"olive": "acc-olive", "manny": "acc-manny", "mem": "acc-mem", "out": "acc-out",
          "root": "acc-root"}


class _Auth:
    is_configured = True

    def account_id(self, name):
        return PEOPLE.get(name)

    def username_for_id(self, account_id):
        return next((n for n, a in PEOPLE.items() if a == account_id), None)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    import src.settings as st
    import src.events as ev
    import src.tool_execution as te
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Session.__table__.create(engine, checkfirst=True)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__, cdb.Group.__table__,
                                                 cdb.GroupMember.__table__, cdb.TelemetrySource.__table__])
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", Session)
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    settings: dict = {}
    monkeypatch.setattr(st, "get_setting", lambda key, default=None: settings.get(key, default))
    monkeypatch.setattr(st, "load_settings", lambda: dict(settings))
    monkeypatch.setattr(st, "save_settings", lambda new: settings.clear() or settings.update(new))
    audit: list = []
    monkeypatch.setattr(ev, "record_access_audit",
                        lambda action, **kw: audit.append({"action": action, **kw}) or True)
    monkeypatch.setattr(H, "_auth", lambda: _Auth())
    import src.auth_manager_access as ama
    monkeypatch.setattr(ama, "shared_auth_manager", lambda: _Auth())
    fixers = {"olive", "manny", "mem", "out"}
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: user in fixers or user == "root")
    monkeypatch.setattr(te, "_owner_is_admin", lambda user: user == "root")
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    db = Session()
    # The approval belongs to a real, unlabeled chat; missing chats stay quiet.
    db.add(cdb.Session(id="s1", owner="olive", name="Fixture",
                       endpoint_url="http://127.0.0.1:9/v1", model="fixture"))
    db.add(cdb.Group(id="g-ops", name="Ops"))
    db.add(cdb.Group(id="g-lab", name="Lab"))
    for name, role in (("olive", "owner"), ("manny", "manager"), ("mem", "member")):
        db.add(cdb.GroupMember(group_id="g-ops", account_id=PEOPLE[name], role=role))
    db.add(cdb.GroupMember(group_id="g-lab", account_id=PEOPLE["out"], role="owner"))
    db.commit()
    db.close()
    return {"settings": settings, "audit": audit, "fixers": fixers, "Session": Session}


def _ssh(name="r430", **extra):
    return {"name": name, "backend": "ssh", "address": "10.0.0.5", "host_key": KEY, **extra}


def _group_host(world, **extra):
    return H.save_host(_ssh(group_id="g-ops", **extra))


# ── who may fix a group's host ───────────────────────────────────────────────

def test_owners_and_managers_fix_and_members_diagnose(world):
    host = _group_host(world)
    assert H.right_on(host, PEOPLE["olive"]) == "change"
    assert H.right_on(host, PEOPLE["manny"]) == "change"
    assert H.right_on(host, PEOPLE["mem"]) == "diag"
    assert H.right_on(host, PEOPLE["out"]) is None
    assert H.may_change(host, "olive", admin=False) and H.may_change(host, "manny", admin=False)
    assert not H.may_change(host, "mem", admin=False)
    assert not H.may_change(host, "out", admin=False)
    assert H.may_change(host, "root", admin=True)


def test_the_change_right_still_needs_fix_hosts(world):
    host = _group_host(world)
    world["fixers"].discard("manny")
    assert not H.may_change(host, "manny", admin=False)
    assert H.changers(host) == ["olive"]


def test_the_group_owner_raises_a_member_and_lowers_a_manager(world):
    host = _group_host(world)
    H.set_right(host["id"], "mem", "change", actor="olive", admin=False)
    H.set_right(host["id"], "manny", "diag", actor="olive", admin=False)
    host = H.load(host["id"])
    assert H.may_change(host, "mem", admin=False)
    assert not H.may_change(host, "manny", admin=False)
    assert H.changers(host) == ["olive", "mem"]
    view = {p["username"]: p for p in H.rights_view(host)}
    assert view["mem"]["right"] == "change" and view["mem"]["picked"]
    assert view["olive"]["right"] == "change" and not view["olive"]["picked"]
    H.set_right(host["id"], "manny", "default", actor="olive", admin=False)
    assert H.may_change(H.load(host["id"]), "manny", admin=False)
    rows = [a for a in world["audit"] if a["action"] == "host_right_set"]
    assert [r["subject"] for r in rows] == ["mem", "manny", "manny"]
    assert rows[0]["group_id"] == "g-ops" and rows[0]["detail"]["right"] == "change"


def test_only_the_group_owner_or_an_admin_sets_rights(world):
    host = _group_host(world)
    for who in ("manny", "mem", "out"):
        with pytest.raises(H.HostError, match="Only the group's owner"):
            H.set_right(host["id"], "mem", "change", actor=who, admin=False)
    H.set_right(host["id"], "mem", "change", actor="root", admin=True)
    with pytest.raises(H.HostError, match="not in the host's group"):
        H.set_right(host["id"], "out", "change", actor="olive", admin=False)
    mine = H.save_host(_ssh(name="nas", owner="olive"))
    with pytest.raises(H.HostError, match="group's host"):
        H.set_right(mine["id"], "mem", "change", actor="olive", admin=False)


def test_rights_stay_with_the_host_while_it_stays_the_groups(world):
    host = _group_host(world)
    H.set_right(host["id"], "mem", "change", actor="olive", admin=False)
    kept = H.save_host({"instances": "10.0.0.5:9100"}, host["id"])
    assert kept["options"]["rights"] == {PEOPLE["mem"]: "change"}
    moved = H.save_host({"group_id": "g-lab"}, host["id"])
    assert "rights" not in moved["options"]


def test_an_alert_on_a_groups_host_goes_to_the_first_who_may_fix_it(world, monkeypatch):
    from src import telemetry_alerts as A
    host = _group_host(world, instances="10.0.0.5:9100")
    alert = {"instance": "10.0.0.5:9100"}
    assert A.goal_owner(alert) == "olive"
    H.set_right(host["id"], "olive", "diag", actor="root", admin=True)
    assert A.goal_owner(alert) == "manny"


# ── the ways in ──────────────────────────────────────────────────────────────

def test_an_admin_turns_a_way_in_off_and_a_group_narrows_its_own(world):
    assert H.allowed_backends() == list(H.BACKENDS)
    assert H.set_backends(["ssh", "runner", "tailscale"], actor="root", admin=True) == ["ssh", "runner", "tailscale"]
    with pytest.raises(H.HostError, match="admin has turned netagent off"):
        H.save_host({"name": "old", "backend": "netagent", "address": "http://10.0.0.9:7010", "secret": "t"})
    assert H.set_backends(["ssh", "netagent"], actor="olive", group_id="g-ops", admin=False) == ["ssh"]
    with pytest.raises(H.HostError, match="group's owner has turned runner off"):
        H.save_host({"name": "w1", "backend": "runner", "group_id": "g-ops"})
    assert H.save_host({"name": "w1", "backend": "runner", "group_id": "g-lab"})["backend"] == "runner"
    with pytest.raises(H.HostError, match="Only the group's owner"):
        H.set_backends(["ssh"], actor="manny", group_id="g-ops", admin=False)
    with pytest.raises(H.HostError, match="Only an admin"):
        H.set_backends(["ssh"], actor="olive", admin=False)
    assert H.set_backends(None, actor="olive", group_id="g-ops", admin=False) == ["ssh", "runner", "tailscale"]
    actions = [a["action"] for a in world["audit"]]
    assert actions.count("host_backends_set") == 3


def test_a_host_whose_way_in_is_turned_off_is_not_asked(world):
    host = _group_host(world)
    H.set_backends(["runner"], actor="olive", group_id="g-ops", admin=False)
    out = asyncio.run(H.diagnose(H.load(host["id"]), "disk"))
    assert out["exit_code"] == 1 and "group's owner has turned ssh off" in out["error"]
    out = asyncio.run(H.change(H.load(host["id"]), "systemctl restart nginx"))
    assert out["exit_code"] == 1 and "turned ssh off" in out["error"]
    # Editing it keeps working, so its owner can move it to an allowed way in.
    assert H.save_host({"instances": "r430.lan"}, host["id"])["instances"] == ["r430.lan"]


# ── a fix card on a group's host ─────────────────────────────────────────────

def test_whoever_may_fix_a_groups_host_may_answer_its_card(world, monkeypatch):
    host = _group_host(world)
    summary = {"kind": "host_fix", "host": "r430", "title": "Error detected on r430: disk"}
    assert H.may_answer_fix(summary, "olive", "manny", admin=False)
    assert not H.may_answer_fix(summary, "olive", "mem", admin=False)
    assert not H.may_answer_fix(summary, "olive", "out", admin=False)
    assert not H.may_answer_fix({"kind": "other", "host": "r430"}, "olive", "manny", admin=False)
    assert not H.may_answer_fix(dict(summary, host="nope"), "olive", "manny", admin=False)
    mine = H.save_host(_ssh(name="nas", owner="olive"))
    assert not H.may_answer_fix(dict(summary, host=mine["name"]), "olive", "manny", admin=False)
    assert H.fix_host(summary, "olive")["id"] == host["id"]


def test_the_push_reaches_everyone_who_may_fix_it(world, monkeypatch):
    from src import web_push as W
    from src.tool_approvals import ToolApprovalStore  # noqa: F401 — the card's real summary
    _group_host(world)
    sent = []

    async def _send(owner, message, **kw):
        sent.append((owner, message.get("can_answer"), message.get("title")))
    monkeypatch.setattr(W, "send_to_owner", _send)
    monkeypatch.setattr(W, "has_devices", lambda owner: True)

    class _Pending:
        owner, session_id, tool_name, approval_id, expires_at, held_by_run = "olive", "s1", "host", "ap1", 0, False
        content = json.dumps({"action": "fix", "host": "r430", "found": "/var at 94%",
                              "steps": ["journalctl --vacuum-time=7d"], "check": {"verb": "disk"}})
    asyncio.run(W._push_approval(_Pending()))
    assert sent == [("olive", True, "Error detected on r430"), ("manny", False, "Error detected on r430")]


# ── telemetry sources by group ───────────────────────────────────────────────

def test_a_source_granted_to_a_group_is_read_by_that_group_alone(world, monkeypatch):
    from src import telemetry_sources as T
    monkeypatch.setattr(T, "store_in_use", lambda: False)
    T.save_source({"name": "ops-prom", "kind": "prometheus", "url": "http://10.0.0.2:9090",
                   "groups": ["g-ops"]})
    T.save_source({"name": "shared", "kind": "prometheus", "url": "http://10.0.0.3:9090"})
    names = lambda who: [s["name"] for s in T.list_sources(reader=who)]  # noqa: E731
    assert names("mem") == ["ops-prom", "shared"]
    assert names("out") == ["shared"]
    assert names("root") == ["ops-prom", "shared"]
    assert [s["name"] for s in T.list_sources()] == ["ops-prom", "shared"]
    assert T.pick_source("ops-prom", "mem")["name"] == "ops-prom"
    with pytest.raises(T.TelemetryError, match="No enabled source is called"):
        T.pick_source("ops-prom", "out")


def test_a_grant_names_only_groups_that_are_here(world, monkeypatch):
    from src import telemetry_sources as T
    monkeypatch.setattr(T, "store_in_use", lambda: False)
    with pytest.raises(T.TelemetryError, match="not here any more"):
        T.save_source({"name": "x", "kind": "prometheus", "url": "http://10.0.0.2:9090", "groups": ["g-gone"]})
    saved = T.save_source({"name": "x", "kind": "prometheus", "url": "http://10.0.0.2:9090", "groups": ["g-lab"]})
    assert T.granted_groups(saved) == ["g-lab"]
    kept = T.save_source({"url": "http://10.0.0.4:9090"}, saved["id"])
    assert T.granted_groups(kept) == ["g-lab"]
    opened = T.save_source({"groups": []}, saved["id"])
    assert T.granted_groups(opened) == []


def test_nobody_but_a_grantee_is_told_there_is_a_source(world, monkeypatch):
    from src import telemetry_sources as T
    monkeypatch.setattr(T, "store_in_use", lambda: False)
    T.save_source({"name": "ops-prom", "kind": "prometheus", "url": "http://10.0.0.2:9090", "groups": ["g-ops"]})
    with pytest.raises(T.TelemetryError, match="shared with you"):
        T.pick_source(None, "out")


# ── the routes ───────────────────────────────────────────────────────────────

@pytest.fixture()
def client(world, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.host_routes as HR
    import src.auth_helpers as AH
    who = {"name": "olive"}
    monkeypatch.setattr(AH, "get_current_user", lambda request: who["name"])

    def _require_admin(request):
        if who["name"] != "root":
            raise HTTPException(403, "admin")
    monkeypatch.setattr(HR, "require_admin", _require_admin)
    from src import host_runner as R
    monkeypatch.setattr(R, "link", lambda host_id: {"connected": False})
    app = FastAPI()
    app.include_router(HR.setup_host_routes())
    c = TestClient(app)
    c.who = who
    return c


def test_a_groups_manager_sets_up_a_host_for_it_and_a_member_cannot(client, world):
    client.who["name"] = "manny"
    made = client.post("/api/hosts", json=_ssh(group_id="g-ops", owner="someone"))
    assert made.status_code == 200, made.text
    host = made.json()["host"]
    assert host["group_id"] == "g-ops" and not host["owner"]
    assert client.patch(f"/api/hosts/{host['id']}", json={"instances": "r430.lan"}).status_code == 200
    client.who["name"] = "mem"
    assert client.post("/api/hosts", json=_ssh(name="x", group_id="g-ops")).status_code == 403
    assert client.delete(f"/api/hosts/{host['id']}").status_code == 404
    listed = client.get("/api/hosts").json()
    row = next(h for h in listed["hosts"] if h["id"] == host["id"])
    assert row["may_change"] is False and "people" not in row and "rights" not in row["options"]
    client.who["name"] = "olive"
    row = next(h for h in client.get("/api/hosts").json()["hosts"] if h["id"] == host["id"])
    assert row["may_change"] is True and [p["username"] for p in row["people"]] == ["olive", "manny", "mem"]
    actions = [a["action"] for a in world["audit"]]
    assert actions[:2] == ["host_registered", "host_changed"]
    assert world["audit"][0]["actor"] == "manny" and world["audit"][0]["group_id"] == "g-ops"


def test_only_a_person_lets_plans_be_root_on_a_host(client, world, monkeypatch):
    """`B2731`. The agent's own loopback carries the owner's name and is refused."""
    from core.middleware import INTERNAL_TOOL_HEADER
    host = _group_host(world)
    path, tool = f"/api/hosts/{host['id']}", {INTERNAL_TOOL_HEADER: "x"}
    no = client.patch(path, json={"any_root": True}, headers=tool)
    assert no.status_code == 403 and "Only a person" in no.json()["detail"]
    assert client.post("/api/hosts", json=_ssh(name="two", any_root=True), headers=tool).status_code == 403
    assert "any_root" not in H.load(host["id"])["options"]
    client.who["name"] = "mem"
    assert client.patch(path, json={"any_root": True}).status_code == 404
    client.who["name"] = "olive"
    assert client.patch(path, json={"any_root": "yes"}).json()["host"]["options"].get("any_root") is None
    assert client.patch(path, json={"any_root": True}).json()["host"]["options"]["any_root"] is True
    assert client.patch(path, json={"instances": "r430.lan"}, headers=tool).json()["host"]["options"]["any_root"] is True
    assert client.patch(path, json={"any_root": False}).status_code == 200
    assert [a["action"] for a in world["audit"] if a["action"].startswith("host_root")] == ["host_root_on", "host_root_off"]
    # `B2902`. And letting its questions read what only root can is a person's too.
    assert client.patch(path, json={"root_reads": True}, headers=tool).status_code == 403
    assert client.patch(path, json={"root_reads": True}).json()["host"]["options"]["root_reads"] is True
    assert client.patch(path, json={"instances": "r430.lan"}, headers=tool).json()["host"]["options"]["root_reads"] is True
    # Given to someone else, it is theirs to turn on, not something that comes along.
    client.patch(path, json={"any_root": True})
    client.who["name"] = "root"
    assert not {"any_root", "root_reads"} & set(client.patch(path, json={"group_id": "", "owner": "out"}).json()["host"]["options"])
    assert world["audit"][-1]["action"] == "host_root_off"
    # Each is its own right: saying no to one is not leaving the other as it was.
    client.patch(path, json={"root_reads": True})
    assert "root_reads" not in client.patch(path, json={"owner": "boss", "any_root": False}).json()["host"]["options"]


def test_rights_and_ways_in_through_the_routes(client, world):
    host = _group_host(world)
    r = client.post(f"/api/hosts/{host['id']}/rights", json={"username": "mem", "right": "change"})
    assert r.status_code == 200 and {p["username"]: p["right"] for p in r.json()["people"]}["mem"] == "change"
    client.who["name"] = "manny"
    assert client.post(f"/api/hosts/{host['id']}/rights",
                       json={"username": "mem", "right": "diag"}).status_code == 403
    assert client.post("/api/hosts/backends", json={"backends": ["ssh"], "group_id": "g-ops"}).status_code == 403
    client.who["name"] = "olive"
    r = client.post("/api/hosts/backends", json={"backends": ["ssh"], "group_id": "g-ops"})
    assert r.status_code == 200 and r.json()["allowed_backends"] == ["ssh"]
    assert client.post("/api/hosts/backends", json={"backends": ["ssh"]}).status_code == 403
    listed = client.get("/api/hosts").json()
    ops = next(g for g in listed["groups"] if g["id"] == "g-ops")
    assert ops["allowed_backends"] == ["ssh"] and ops["narrowed"] and ops["runs"]
    client.who["name"] = "root"
    assert client.post("/api/hosts/backends", json={"backends": ["bogus"]}).status_code == 400
    assert {g["id"] for g in client.get("/api/hosts").json()["groups"]} == {"g-ops", "g-lab"}


def test_apollo_lists_a_groups_fix_card_to_those_who_may_answer_it(world, monkeypatch):
    import core.database as cdb
    import src.task_scheduler as TS
    from src.apollo import chat
    db = world["Session"]()
    cdb.Base.metadata.create_all(db.get_bind(), tables=[cdb.Session.__table__, cdb.ScheduledTask.__table__])
    db.add(cdb.ScheduledTask(id="t1", name="Alert: disk", owner="olive", task_type="llm"))
    db.commit()
    _group_host(world)
    summary = {"kind": "host_fix", "host": "r430", "title": "Error detected on r430: /var at 94%"}
    waiting = [{"task_id": "t1", "task": "Alert: disk", "run_id": "run-1", "tool_label": "host",
                "approval": {"approval_id": "ap-1", "summary": summary, "action": {"content": "{}"}}}]
    monkeypatch.setattr(TS, "plain_waiting_list", lambda db, owner: waiting)
    rows = chat.group_fix_approvals(db, "manny")
    assert [(r["approval_id"], r["shared_by"], r["task_id"], r["run_task_id"]) for r in rows] == \
        [("ap-1", "olive", None, "t1")]
    assert chat.group_fix_approvals(db, "olive") == []      # theirs, listed as their own
    assert chat.group_fix_approvals(db, "mem") == []        # may only diagnose
    assert chat.group_fix_approvals(db, "out") == []        # not in the group
    db.close()
