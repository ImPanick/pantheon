# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2568`. A group keeps a library of agents, skills and workflows that a
member offers and a manager approves.

Team collaboration plan, phase 9 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*): "A group library: a member proposes, a
group manager approves (same pattern as today's admin approval of
LLM-drafted agents). Hires stay per person and run under the hirer's
privileges." What these hold:

* a member offers one of their own things; it waits, its managers hear of it
  and read its text, and only an owner or manager approves or declines it,
  the member hearing which, with the note; a manager's own offer is approved
  as offered; each step is on the sharing audit;
* an offered agent is checked as the platform's are: only Pantheon's own
  tools, never a shipped agent's id;
* an approved agent is in the catalogue of everyone in the group now, never
  anyone else's, and never in place of a shipped or a person's own one; it
  goes when taken out or when the person leaves;
* an approved skill or workflow is taken as a copy of one's own;
* what waits is shown to whoever offered it and the managers, and a decline
  to its member; an erasure withdraws what waits, and an export lists it.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import group_library as L
from src.agents import catalogue as C
from src.groups import GroupRefused
from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
with open(os.path.join(C.SHIPPED_ROOT, "policy-answerer", "AGENT.md"), encoding="utf-8") as _fh:
    _TEMPLATE = _fh.read()


def agent_text(agent_id="leave-answerer", name="Leave Answerer", tools="[manage_documents]"):
    text = _TEMPLATE.replace("id: policy-answerer", f"id: {agent_id}", 1)
    text = text.replace("name: Policy Answerer", f"name: {name}", 1)
    return text.replace("tools: [manage_documents]", f"tools: {tools}", 1)


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import src.constants as constants
    from services.memory.skills import SkillsManager
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(constants, "DATA_DIR", str(data))
    sm = SkillsManager(str(tmp_path / "skills"), library_root="")
    monkeypatch.setattr(L, "_skills", lambda: sm)
    with C._lock:
        C._cache.clear()
    yield SimpleNamespace(db=SessionLocal, am=manager, id=manager.account_id, sm=sm, data=str(data))
    with C._lock:
        C._cache.clear()
    engine.dispose()


def _ops(w, *members, managers=()):
    from src import groups
    gid = groups.create(w.am, "ada", "Ops")["id"]
    for name in members:
        groups.add_member(w.am, "ada", gid, name)
    for name in managers:
        groups.add_member(w.am, "ada", gid, name, "manager")
    return gid


def _own_agent(w, owner, agent_id="leave-answerer", **kw):
    folder = Path(C.own_root(owner)) / agent_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / C.MANIFEST_NAME).write_text(agent_text(agent_id, **kw), encoding="utf-8")


def _inbox(w, name):
    from src import notifications
    return [i["title"] for i in notifications.inbox(w.id(name))["items"]]


def _refused(fn, status=None):
    with pytest.raises(GroupRefused) as e:
        fn()
    if status is not None:
        assert e.value.status == status, e.value.sentence
    return e.value


def _audit(gid):
    from src import events
    return [r["action"] for r in events.access_audit_rows(group_id=gid)]


# ── offering and approving ──────────────────────────────────────────────────

def test_a_members_offer_waits_for_a_manager_who_reads_it_first(world):
    w = world
    gid = _ops(w, "bob", "carol", managers=("dave",))
    _own_agent(w, "bob")
    assert [a["ref"] for a in L.offerable("bob")["agent"]] == ["leave-answerer"]
    row = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    assert row["state"] == "waiting" and row["asks"] == ["manage_documents"]
    assert any("offered Ops the agent Leave Answerer" in t for t in _inbox(w, "dave"))
    assert any("offered Ops" in t for t in _inbox(w, "ada")), "the owner hears too"
    assert not any("offered Ops" in t for t in _inbox(w, "carol")), "a plain member doesn't"
    _refused(lambda: L.propose(w.am, "bob", gid, "agent", "leave-answerer"), 409)

    as_carol = L.listing(w.am, "carol", gid)
    assert as_carol["items"] == [] and as_carol["may_manage"] is False
    as_bob = L.listing(w.am, "bob", gid)["items"]
    assert [i["state"] for i in as_bob] == ["waiting"] and "text" not in as_bob[0]
    as_dave = L.listing(w.am, "dave", gid)["items"][0]
    assert as_dave["may_decide"] and "id: leave-answerer" in as_dave["text"]

    _refused(lambda: L.decide(w.am, "carol", gid, row["id"], True), 403)
    _refused(lambda: L.listing(w.am, "nobody-here", gid), 404)
    done = L.decide(w.am, "dave", gid, row["id"], True, "Good one")
    assert done["state"] == "approved"
    assert any("approved your agent Leave Answerer" in t for t in _inbox(w, "bob"))
    _refused(lambda: L.decide(w.am, "dave", gid, row["id"], False), 409)
    assert {"library_proposed", "library_approved"} <= set(_audit(gid))
    assert [i["name"] for i in L.listing(w.am, "carol", gid)["items"]] == ["Leave Answerer"]


def test_a_decline_reaches_its_member_with_the_note_and_nobody_else(world):
    w = world
    gid = _ops(w, "bob", "carol")
    _own_agent(w, "bob")
    row = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    L.decide(w.am, "ada", gid, row["id"], False, "Needs its own evals first")
    assert any("declined your agent" in t for t in _inbox(w, "bob"))
    mine = L.listing(w.am, "bob", gid)["items"]
    assert [(i["state"], i["note"]) for i in mine] == [("declined", "Needs its own evals first")]
    assert L.listing(w.am, "carol", gid)["items"] == []
    assert "library_declined" in _audit(gid)
    assert C.get_agent("carol", "leave-answerer") is None


def test_a_managers_own_offer_is_approved_as_offered(world):
    w = world
    gid = _ops(w, "bob", managers=("dave",))
    _own_agent(w, "dave", "shift-planner", name="Shift Planner")
    row = L.propose(w.am, "dave", gid, "agent", "shift-planner")
    assert row["state"] == "approved"
    assert C.get_agent("bob", "shift-planner").source == "group"


def test_an_offered_agent_is_checked_as_the_platforms_are(world):
    w = world
    gid = _ops(w, "bob")
    _own_agent(w, "bob", "reach-out", tools="[manage_documents, fleet]")
    e = _refused(lambda: L.propose(w.am, "bob", gid, "agent", "reach-out"), 400)
    assert "“fleet” isn't one of Pantheon's own tools" in e.sentence
    _own_agent(w, "bob", "policy-answerer", name="My policy one")
    e = _refused(lambda: L.propose(w.am, "bob", gid, "agent", "policy-answerer"), 409)
    assert "shipped agent's id" in e.sentence
    _refused(lambda: L.propose(w.am, "bob", gid, "agent", "../etc"), 404)
    _refused(lambda: L.propose(w.am, "bob", gid, "robot", "x"), 400)
    _refused(lambda: L.propose(w.am, "carol", gid, "agent", "leave-answerer"), 404)


# ── the catalogue's group layer ─────────────────────────────────────────────

def test_an_approved_agent_is_hired_by_the_people_in_the_group_now(world):
    from src import groups
    w = world
    gid = _ops(w, "bob", "carol")
    _own_agent(w, "bob")
    row = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    L.decide(w.am, "ada", gid, row["id"], True)

    agents, _ = C.catalogue("carol")
    seen = {a.id: a.source for a in agents}
    assert seen.get("leave-answerer") == "group" and seen.get("policy-answerer") == "shipped"
    assert C.get_agent("carol", "leave-answerer").name == "Leave Answerer"
    assert C.get_agent("dave", "leave-answerer") is None, "not in the group, not in the hall"
    assert "leave-answerer" not in {a.id for a in C.catalogue("dave")[0]}
    assert C.get_agent("bob", "leave-answerer").source == "own", "a person's own file still wins"

    _own_agent(w, "carol", "leave-answerer", name="Carol's own")
    assert C.get_agent("carol", "leave-answerer").name == "Carol's own"
    os.remove(Path(C.own_root("carol")) / "leave-answerer" / C.MANIFEST_NAME)

    groups.remove_member(w.am, "ada", gid, "carol")
    assert C.get_agent("carol", "leave-answerer") is None, "leaving takes it out of their hall"
    groups.add_member(w.am, "ada", gid, "carol")
    assert C.get_agent("carol", "leave-answerer") is not None
    groups.update(w.am, "ada", gid, archived=True)
    assert C.get_agent("carol", "leave-answerer") is None, "an archived group lends nothing"
    groups.update(w.am, "ada", gid, archived=False)

    L.remove(w.am, "ada", gid, row["id"])
    assert C.get_agent("carol", "leave-answerer") is None
    assert "library_removed" in _audit(gid)


def test_a_newer_version_replaces_the_older_once_approved(world):
    w = world
    gid = _ops(w, "bob")
    _own_agent(w, "bob", name="Leave Answerer")
    first = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    L.decide(w.am, "ada", gid, first["id"], True)
    _own_agent(w, "bob", name="Leave Answerer Two")
    second = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    assert C.get_agent("ada", "leave-answerer").name == "Leave Answerer", "the old one holds while it waits"
    L.decide(w.am, "ada", gid, second["id"], True)
    assert C.get_agent("ada", "leave-answerer").name == "Leave Answerer Two"
    assert [i["id"] for i in L.listing(w.am, "bob", gid)["items"]] == [second["id"]]


# ── skills and workflows ────────────────────────────────────────────────────

def test_an_approved_skill_is_taken_as_ones_own_copy(world):
    w = world
    gid = _ops(w, "bob", "carol")
    w.sm.add_skill(name="tidy-invoices", description="Tidy an invoice before it goes out",
                   when_to_use="An invoice is about to be sent", procedure=["Check the totals", "Check the date"],
                   owner="bob", category="finance")
    assert "tidy-invoices" in [s["ref"] for s in L.offerable("bob")["skill"]]
    row = L.propose(w.am, "bob", gid, "skill", "tidy-invoices")
    _refused(lambda: L.take(w.am, "carol", gid, row["id"]), 404)
    L.decide(w.am, "ada", gid, row["id"], True)
    got = L.take(w.am, "carol", gid, row["id"])
    assert got["kind"] == "skill"
    assert got["skill"] in {s.get("name") for s in w.sm.load(owner="carol")}
    _refused(lambda: L.take(w.am, "dave", gid, row["id"]), 404)
    _refused(lambda: L.propose(w.am, "bob", gid, "skill", "nope"), 404)


def test_an_approved_workflow_is_taken_switched_off_as_ones_own(world):
    from src.workflow_store import create_from_document
    w = world
    gid = _ops(w, "bob", "carol")
    db = w.db()
    try:
        wf, _t, _n = create_from_document(
            db, owner="bob", name="Weekly digest",
            graph={"v": 1, "nodes": [{"id": "set", "kind": "set", "label": "Remember the city",
                                      "config": {"fields": [{"name": "city", "value": "London"}]}}],
                   "edges": []},
            trigger_fields={"trigger_type": "webhook"}, origin="drafted")
        db.commit()
        wid = wf.id
    finally:
        db.close()
    assert [x["ref"] for x in L.offerable("bob")["workflow"]] == [wid]
    row = L.propose(w.am, "bob", gid, "workflow", wid)
    L.decide(w.am, "ada", gid, row["id"], True)
    got = L.take(w.am, "carol", gid, row["id"], tz="America/Anchorage")
    from core.database import Workflow
    db = w.db()
    try:
        copy = db.query(Workflow).filter(Workflow.id == got["workflow"]["id"]).one()
        assert copy.owner == "carol" and copy.id != wid
    finally:
        db.close()
    _own_agent(w, "bob")
    agent_row = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    L.decide(w.am, "ada", gid, agent_row["id"], True)
    assert _refused(lambda: L.take(w.am, "carol", gid, agent_row["id"]), 409).sentence == L.AGENT_IS_HIRED


def test_the_member_withdraws_what_waits_and_only_a_manager_takes_out_the_rest(world):
    w = world
    gid = _ops(w, "bob", "carol")
    _own_agent(w, "bob")
    row = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    _refused(lambda: L.remove(w.am, "carol", gid, row["id"]), 404)
    L.remove(w.am, "bob", gid, row["id"])
    assert L.listing(w.am, "bob", gid)["items"] == []
    again = L.propose(w.am, "bob", gid, "agent", "leave-answerer")
    L.decide(w.am, "ada", gid, again["id"], True)
    _refused(lambda: L.remove(w.am, "bob", gid, again["id"]), 404)


# ── what's around it ────────────────────────────────────────────────────────

def test_an_erasure_withdraws_what_waits_and_the_export_lists_every_offer(world):
    w = world
    gid = _ops(w, "bob")
    _own_agent(w, "bob")
    _own_agent(w, "bob", "shift-planner", name="Shift Planner")
    L.decide(w.am, "ada", gid, L.propose(w.am, "bob", gid, "agent", "leave-answerer")["id"], True)
    L.propose(w.am, "bob", gid, "agent", "shift-planner")
    out = L.export_for(w.id("bob"))
    assert sorted((o["name"], o["state"], o["group"]) for o in out) == \
        [("Leave Answerer", "approved", "Ops"), ("Shift Planner", "waiting", "Ops")]
    json.dumps(out)
    assert L.forget_account(w.id("bob")) == 1
    assert [i["name"] for i in L.listing(w.am, "ada", gid)["items"]] == ["Leave Answerer"]

    assert "group_library import forget_account" in (ROOT / "routes" / "auth_routes.py").read_text()
    assert "group_library_offers.json" in (ROOT / "src" / "account_data.py").read_text()


def test_the_words_routes_and_page_carry_it():
    from src import events, notifications
    assert "library" in notifications.KINDS and notifications.KIND_WORDS["library"]
    assert {"library_proposed", "library_approved", "library_declined",
            "library_removed"} <= set(events.ACCESS_AUDIT_ACTIONS)
    routes = (ROOT / "routes" / "group_routes.py").read_text()
    for path in ('"/{group_id}/library"', '"/library/offerable"', '"/{group_id}/library/{item_id}/approve"',
                 '"/{group_id}/library/{item_id}/decline"', '"/{group_id}/library/{item_id}/take"',
                 '"/{group_id}/library/{item_id}"'):
        assert path in routes, path
    page = (ROOT / "static" / "js" / "groups.js").read_text()
    assert "drawGroupLibrary(" in page
    html = (ROOT / "static" / "index.html").read_text()
    assert 'id="groups-page-library"' in html and 'id="groups-page-library-items"' in html
    hall = (ROOT / "static" / "js" / "agents" / "agentsWindow.js").read_text()
    assert "a.source === 'group'" in hall
