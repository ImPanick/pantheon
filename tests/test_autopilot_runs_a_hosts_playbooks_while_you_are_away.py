# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2681`–`B2684` — Autopilot: a window in which Apollo runs a host's
playbooks without asking (host-access phase H8).

The owner, 2026-12-19: *"and can even be selected into an "Autopilot mode"
where it automatically acts because the user is, say, on vacation etc.."*;
his go, 2026-12-22: *"Knock them out"*.

**Measured before this file:** every fix waited for its card, so a host that
failed at 3 a.m. stayed down until its owner woke, wherever they were.

**The adversary** (`Law 17`) is whoever wrote the alert's text or a log line
the lead reads: under a window they can choose which of a host's playbooks
runs, with which listed value. So the measures here are the bounds: only a
`play`, only a playbook that removes nothing, only the window's hosts, within
the limits, stopped by a failed check or a refusing host, never for a token,
and off at a tap.

Driven: the real execution path (`execute_tool_block` with a real run
security context, tainted as an alert's is), the real `host` tool, the real
playbooks, the real window store on SQLite and the real acceptance record;
the host's own answers are the one recorder.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import host_autopilot as AP
from src import hosts as H
from src.agent_tools import ToolBlock
from src.agent_tools import hosts_tools as HT
from src.tool_capabilities import ToolRunSecurityContext

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOvKbmUbVk/0lrZ8mMlnRVbM6DmQ8gVR5o6tXWb0Q6Ex"


@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    import src.settings as st
    import src.events as ev
    import src.notifications as N
    import src.tool_execution as TE
    from src import approval_mode as AM
    from src import netagent_client as NC
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[
        cdb.ManagedHost.__table__, cdb.HostAutopilotWindow.__table__, cdb.HostAutopilotAction.__table__,
        cdb.AutoApproveAcceptance.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    monkeypatch.setattr(st, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(NC, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    privs = {"ada": {H.PRIVILEGE, H.CHANGE_PRIVILEGE, AP.PRIVILEGE}, "bob": {H.PRIVILEGE, H.CHANGE_PRIVILEGE}}
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: privilege in privs.get(user, ()))
    monkeypatch.setattr(AM, "may_use_auto", lambda owner, **kw: owner in ("ada", "bob"))
    monkeypatch.setattr(TE, "_owner_is_admin", lambda user: user == "root")
    monkeypatch.setattr(HT, "_admin", lambda owner: owner == "root")
    audit, notes = [], []
    monkeypatch.setattr(ev, "record_access_audit", lambda action, **kw: audit.append((action, kw)) or True)
    monkeypatch.setattr(N, "file", lambda ids, **kw: notes.append((list(ids), kw)) or ["n"])
    monkeypatch.setattr(H, "_account", lambda user: f"acc-{user}" if user else None)
    host = H.save_host({"name": "r430", "backend": "ssh", "address": "10.0.0.5", "host_key": KEY,
                        "owner": "ada", "lists": {"services": "nginx"},
                        "playbooks": ["restart_service", "prune_stopped_containers"]})
    other = H.save_host({"name": "nas", "backend": "ssh", "address": "10.0.0.6", "host_key": KEY,
                         "owner": "ada", "lists": {"services": "smbd"}, "playbooks": ["restart_service"]})
    ran = []
    answers = {"change": {"exit_code": 0, "output": "ok"}, "check": {"exit_code": 0, "output": "active"}}

    async def change(h, command, **kw):
        ran.append(("change", h["name"], command))
        return dict(answers["change"])

    async def diagnose(h, verb, arg=""):
        ran.append(("check", h["name"], f"{verb} {arg}".strip()))
        return dict(answers["check"])
    monkeypatch.setattr(H, "change", change)
    monkeypatch.setattr(H, "diagnose", diagnose)

    class W:
        pass
    w = W()
    w.host, w.other, w.ran, w.answers, w.audit, w.notes, w.privs = host, other, ran, answers, audit, notes, privs
    return w


def _on(w, hosts=None, hours=24, user="ada", **kw):
    return AP.open_window(user, hosts or [w.host["id"]], hours=hours,
                          accepted_warning=AP.warning()["id"], admin=False, **kw)


def _play(host="r430", playbook="restart_service", params=None, **extra):
    return json.dumps({"action": "play", "host": host, "playbook": playbook,
                       "params": {"service": "nginx"} if params is None else params,
                       "found": "nginx failed at 03:12", **extra})


def _call(content, *, owner="ada", session="alert-1", tainted=True, delegated=False):
    from src.tool_execution import execute_tool_block
    ctx = ToolRunSecurityContext(external_untrusted_context_seen=tainted, delegated_credential=delegated)
    return asyncio.run(execute_tool_block(ToolBlock("host", content), owner=owner, session_id=session,
                                          security_context=ctx))[1]


# ── off, it asks as always ───────────────────────────────────────────────────

def test_without_a_window_a_play_waits_for_its_card(world):
    out = _call(_play())
    assert out.get("blocked") and world.ran == []


# ── on ───────────────────────────────────────────────────────────────────────

def test_inside_a_window_a_play_runs_checks_and_says_so(world):
    view = _on(world)
    assert view["open"] and view["host_ids"] == [world.host["id"]]
    out = _call(_play())
    assert out["exit_code"] == 0, out
    assert world.ran == [("change", "r430", "sudo -n /usr/bin/systemctl restart nginx"),
                         ("check", "r430", "service nginx")]
    assert "Run by Autopilot, without asking" in out["output"]
    [step] = [kw for a, kw in world.audit if a == "host_change"]
    assert step["detail"]["approved_by"].startswith(f"autopilot (window {view['id']}, turned on by ada")
    assert step["detail"]["playbook"] == "restart_service"
    [(ids, note)] = [n for n in world.notes if n[1]["title"].startswith("Autopilot ran")]
    assert ids == ["acc-ada"] and note["kind"] == "autopilot" and note["link"] == f"#/autopilot/{view['id']}"


@pytest.mark.parametrize("content, why", [
    (json.dumps({"action": "fix", "host": "r430", "found": "x", "steps": ["systemctl restart nginx"]}),
     "a model-written fix"),
    (_play(playbook="prune_stopped_containers", params={}), "a playbook that removes things"),
    (_play(host="nas", params={"service": "smbd"}), "a host outside the window"),
    (_play(params={"service": "sshd"}), "a value not on the host's list"),
])
def test_inside_a_window_only_a_safe_play_on_its_hosts_skips_the_card(world, content, why):
    _on(world)
    out = _call(content)
    assert out.get("blocked"), why
    assert not [r for r in world.ran if r[0] == "change"], why


def test_a_token_run_never_skips_the_card(world):
    _on(world)
    assert _call(_play(), delegated=True).get("blocked")
    with pytest.raises(AP.AutopilotRefused, match="not a token"):
        AP.open_window("ada", [world.host["id"]], hours=1, accepted_warning=AP.warning()["id"],
                       admin=False, delegated=True)


def test_someone_who_may_not_fix_the_host_gets_no_lift_from_the_window(world):
    _on(world)
    assert _call(_play(), owner="bob").get("blocked")
    assert not [r for r in world.ran if r[0] == "change"]


# ── turning it on ────────────────────────────────────────────────────────────

def test_turning_it_on_needs_both_privileges_the_warning_and_the_host(world):
    world.privs["ada"].discard(AP.PRIVILEGE)
    with pytest.raises(AP.AutopilotRefused, match="Autopilot hosts"):
        _on(world)
    world.privs["ada"].add(AP.PRIVILEGE)
    with pytest.raises(AP.AutopilotRefused):
        AP.open_window("ada", [world.host["id"]], hours=1, accepted_warning="", admin=False)
    with pytest.raises(AP.AutopilotRefused) as changed:
        AP.open_window("ada", [world.host["id"]], hours=1, accepted_warning="0" * 16, admin=False)
    assert changed.value.status == 409
    with pytest.raises(AP.AutopilotRefused, match="at most 14 days"):
        _on(world, hours=24 * 15)
    world.privs["bob"].add(AP.PRIVILEGE)
    with pytest.raises(AP.AutopilotRefused, match="may not turn Autopilot on for “r430”"):
        _on(world, user="bob")
    from core.database import current_auto_approve_acceptance
    view = _on(world)
    record = current_auto_approve_acceptance(AP.SUBJECT, view["id"])
    assert record["by"] == "ada" and record["warning_id"] == AP.warning()["id"]
    assert ("autopilot_on", "ada") in [(a, kw["actor"]) for a, kw in world.audit]


def test_it_lifts_nothing_once_its_maker_loses_a_privilege(world):
    _on(world)
    world.privs["ada"].discard(AP.PRIVILEGE)
    assert _call(_play()).get("blocked")


# ── the limits ───────────────────────────────────────────────────────────────

def test_three_an_hour_on_a_host_then_it_asks(world):
    _on(world)
    for n in range(3):
        assert _call(_play(), session=f"alert-{n}")["exit_code"] == 0
    assert _call(_play(), session="alert-9").get("blocked")


def test_one_host_per_run(world):
    _on(world, hosts=[world.host["id"], world.other["id"]])
    assert _call(_play())["exit_code"] == 0
    assert _call(_play(host="nas", params={"service": "smbd"})).get("blocked")
    assert _call(_play(host="nas", params={"service": "smbd"}), session="alert-2")["exit_code"] == 0


def test_one_change_in_flight_per_host(world):
    view = _on(world)
    held = AP.claim("ada", _play(), run_key="alert-1")
    assert held and held["window_id"] == view["id"]
    assert AP.claim("ada", _play(), run_key="alert-2") is None
    AP.finish(held, outcome="fixed")
    assert AP.claim("ada", _play(), run_key="alert-2") is not None


# ── verify or stop ───────────────────────────────────────────────────────────

def test_a_failed_check_stops_it_on_that_host_and_pages(world):
    view = _on(world, backup="bob")
    world.answers["check"] = {"exit_code": 3, "output": "failed"}
    out = _call(_play())
    assert "Autopilot has stopped" in out["output"]
    state = AP.windows_for("ada", admin=False)[0]["state"][world.host["id"]]
    assert state["halted"] == "its check did not pass"
    [(ids, note)] = [n for n in world.notes if n[1]["title"] == "Autopilot stopped on r430"]
    assert ids == ["acc-ada", "acc-bob"]
    world.answers["check"] = {"exit_code": 0, "output": "active"}
    assert _call(_play(), session="alert-2").get("blocked")
    AP.set_host(view["id"], world.host["id"], True, "ada", admin=False)
    assert _call(_play(), session="alert-3")["exit_code"] == 0


def test_a_host_that_refuses_stops_it_at_once_and_two_failures_do_too(world):
    _on(world, hosts=[world.host["id"], world.other["id"]])
    world.answers["change"] = {"exit_code": 1, "allowed": False, "held": True,
                               "error": "Changes are held on this host (/etc/pantheon/hold)."}
    _call(_play())
    st = AP.windows_for("ada", admin=False)[0]["state"]
    assert st[world.host["id"]]["halted"] == "the host refused it"
    world.answers["change"] = {"exit_code": 2, "output": "", "stderr": "unit failed"}
    _call(_play(host="nas", params={"service": "smbd"}), session="b-1")
    st = AP.windows_for("ada", admin=False)[0]["state"]
    assert st[world.other["id"]] == {"failures": 1}
    _call(_play(host="nas", params={"service": "smbd"}), session="b-2")
    st = AP.windows_for("ada", admin=False)[0]["state"]
    assert st[world.other["id"]]["halted"] == "2 fixes failed"


def test_a_claim_that_never_reaches_the_host_gives_its_slot_back(world, monkeypatch):
    _on(world)
    import src.tool_execution as TE
    monkeypatch.setattr(TE, "_plan_mode_turn", lambda disabled: True)
    out = _call(_play())
    assert "plan mode only reads" in out["error"]
    monkeypatch.setattr(TE, "_plan_mode_turn", lambda disabled: False)
    assert _call(_play(), session="alert-2")["exit_code"] == 0


# ── off ──────────────────────────────────────────────────────────────────────

def test_anyone_who_may_fix_a_host_in_it_turns_it_off_and_it_never_asks(world):
    view = _on(world)
    with pytest.raises(AP.AutopilotRefused):
        AP.end_window(view["id"], "eve", admin=False)
    ended = AP.end_window(view["id"], "ada", admin=False)
    assert not ended["open"] and ended["end_reason"] == "turned off"
    from core.database import current_auto_approve_acceptance
    assert current_auto_approve_acceptance(AP.SUBJECT, view["id"]) is None
    assert _call(_play()).get("blocked")


def test_the_admin_turns_every_window_off(world):
    _on(world)
    _on(world, hosts=[world.other["id"]])
    assert AP.end_all("root") == 2
    assert not [w for w in AP.windows_for("root", admin=True) if w["open"]]


def test_a_window_ends_on_its_own_and_sends_a_digest_each_day(world):
    view = _on(world, hours=48)
    _call(_play())
    now = AP._now()
    assert AP.tick(now + timedelta(hours=25)) == {"ended": 0, "digests": 1}
    [(ids, digest)] = [n for n in world.notes if n[1]["title"] == "Autopilot today"]
    assert "r430: restart_service (fixed)" in digest["body"]
    assert AP.tick(now + timedelta(hours=26)) == {"ended": 0, "digests": 0}
    assert AP.tick(now + timedelta(hours=49)) == {"ended": 1, "digests": 0}
    assert [n for n in world.notes if n[1]["title"] == "Autopilot has ended"]
    assert not AP.windows_for("ada", admin=False)[0]["open"]
    assert ("autopilot_off", None) in [(a, kw.get("actor") if kw.get("actor") != "autopilot" else None)
                                       for a, kw in world.audit]
    assert _call(_play(), session="later").get("blocked")
    assert view["id"]


def test_only_the_copy_holding_the_duties_lease_acts(world, monkeypatch):
    from src import leader
    _on(world)
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    assert _call(_play()).get("blocked")
    assert AP.tick() == {"ended": 0, "digests": 0}


# ── the routes ───────────────────────────────────────────────────────────────

@pytest.fixture()
def client(world, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.host_routes as HR
    import src.auth_helpers as AH
    who = {"name": "ada", "person": True}
    monkeypatch.setattr(AH, "get_current_user", lambda request: who["name"])
    monkeypatch.setattr(AH, "request_is_a_person", lambda request: who["person"])

    def _require_admin(request):
        if who["name"] != "root":
            raise HTTPException(403, "admin")
    monkeypatch.setattr(HR, "require_admin", _require_admin)
    app = FastAPI()
    app.include_router(HR.setup_host_routes())
    c = TestClient(app)
    c.who = who
    return c


def test_the_routes_turn_it_on_and_off_for_a_person_only(client, world):
    state = client.get("/api/hosts/autopilot").json()
    assert state["may_turn_on"] and state["warning"]["id"] == AP.warning()["id"] and state["windows"] == []
    body = {"host_ids": [world.host["id"]], "hours": 24, "accepted_warning": state["warning"]["id"]}
    client.who["person"] = False
    assert client.post("/api/hosts/autopilot", json=body).status_code == 403
    client.who["person"] = True
    made = client.post("/api/hosts/autopilot", json=body)
    assert made.status_code == 200, made.text
    wid = made.json()["window"]["id"]
    assert client.post(f"/api/hosts/autopilot/{wid}/hosts/{world.host['id']}", json={"on": False}).json()[
        "window"]["state"][world.host["id"]]["halted"] == "turned off by ada"
    assert client.post("/api/hosts/autopilot/off").status_code == 403
    off = client.post(f"/api/hosts/autopilot/{wid}/off")
    assert off.status_code == 200 and not off.json()["window"]["open"]
