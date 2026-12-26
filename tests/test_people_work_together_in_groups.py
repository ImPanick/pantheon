# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2553` — people work together in groups, and who changed a group is on a
log nobody can quietly edit.

Team collaboration plan, phase 2 (the owner, 2026-12-11: *"Team collaboration
is going to be imperative"*). Driven three ways:

  * the real app (`tests/helpers/gated_app.py`): who may make a group, what
    each role in it may do, that a group is not there for an outsider, that a
    group keeps an owner, that a member who leaves is grayed and a deleted
    account shows as "Former member", that sharing a group widens what a
    "People in my groups" field shows and what a "groups" directory lists, and
    that every change is a hash-chained access audit row whose chain breaks
    where a row is altered;
  * the wiring: the privilege, its label, the panel, the route mount, the
    erase and the export;
  * the Settings panel under node: the list, the page and the controls a role
    gives.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.gated_app import gated_app_probe

ROOT = Path(__file__).resolve().parent.parent


_PROBE = r'''
from tests.helpers.signed_in import PASSWORD
for name in ("cy", "dee"):
    assert _auth.create_user(name, PASSWORD)
    _tokens[name] = _auth.create_session_trusted(name)
admin, bob, cy, dee = client(ADMIN), client(MEMBER), client("cy"), client("dee")

# Who may make one.
RESULT["bob_may"] = {"can_create": bob.get("/api/groups").json()["can_create"]}
RESULT["bob_refused"] = [bob.post("/api/groups", json={"name": "Ops"}).status_code,
                         bob.post("/api/groups", json={"name": "Ops"}).json().get("detail")]
assert _auth.set_privileges(MEMBER, {"can_create_groups": True})
made = bob.post("/api/groups", json={"name": "Ops", "description": "The night shift"})
RESULT["made"] = [made.status_code, made.json()]
gid = made.json()["id"]
RESULT["twin"] = bob.post("/api/groups", json={"name": " ops "}).status_code

# Outsiders don't see it; members and admins do.
RESULT["outsider"] = [cy.get(f"/api/groups/{gid}").status_code,
                      cy.patch(f"/api/groups/{gid}", json={"name": "Mine"}).status_code,
                      cy.post(f"/api/groups/{gid}/members", json={"username": "cy"}).status_code,
                      [g["id"] for g in cy.get("/api/groups").json()["groups"]]]
RESULT["admin_sees"] = [admin.get(f"/api/groups/{gid}").status_code,
                        [g["id"] for g in admin.get("/api/groups").json()["groups"]],
                        [g["id"] for g in admin.get("/api/groups", params={"all": 1}).json()["groups"]],
                        [g["id"] for g in bob.get("/api/groups", params={"all": 1}).json()["groups"]]]

# Before they share a group, cy's "People in my groups" email is hidden from bob.
cy.put("/api/auth/profile", json={"email": "cy@example.com", "visibility": {"email": "groups"}})
RESULT["email_before"] = [p.get("email") for p in bob.get("/api/people").json()["people"] if p["username"] == "cy"]

# Roles.
RESULT["add_cy"] = bob.post(f"/api/groups/{gid}/members", json={"username": "cy", "role": "manager"}).status_code
RESULT["add_nobody"] = bob.post(f"/api/groups/{gid}/members", json={"username": "zed"}).status_code
RESULT["email_after"] = [p.get("email") for p in bob.get("/api/people").json()["people"] if p["username"] == "cy"]
RESULT["mgr_adds_owner"] = cy.post(f"/api/groups/{gid}/members", json={"username": "dee", "role": "owner"}).status_code
RESULT["mgr_adds_member"] = cy.post(f"/api/groups/{gid}/members", json={"username": "dee"}).status_code
RESULT["member_adds"] = dee.post(f"/api/groups/{gid}/members", json={"username": ADMIN}).status_code
RESULT["mgr_renames"] = cy.patch(f"/api/groups/{gid}", json={"name": "Cy's"}).status_code
RESULT["mgr_sets_role"] = cy.patch(f"/api/groups/{gid}/members/dee", json={"role": "manager"}).status_code
RESULT["last_owner_demoted"] = [bob.patch(f"/api/groups/{gid}/members/{MEMBER}", json={"role": "member"}).status_code,
                                bob.patch(f"/api/groups/{gid}/members/{MEMBER}", json={"role": "member"}).json().get("detail")]
RESULT["last_owner_leaves"] = bob.delete(f"/api/groups/{gid}/members/{MEMBER}").status_code
RESULT["renamed"] = bob.patch(f"/api/groups/{gid}", json={"name": "Operations"}).json()["name"]

# Directory narrowed to groups: bob finds cy and dee, not ada; ada finds everyone.
admin.put("/api/auth/profile-policy", json={"directory": "groups"})
RESULT["dir_bob"] = sorted(p["username"] for p in bob.get("/api/people").json()["people"])
RESULT["dir_admin"] = sorted(p["username"] for p in admin.get("/api/people").json()["people"])
admin.put("/api/auth/profile-policy", json={"directory": "install"})

# Leaving grays the name; the rows stay.
RESULT["dee_leaves"] = dee.delete(f"/api/groups/{gid}/members/dee").json()
page = bob.get(f"/api/groups/{gid}").json()
RESULT["page_after_leave"] = [[p["username"], p["role"]] for p in page["people"]], \
                             [[p["username"], p["display_name"], p["former"]] for p in page["past"]]
RESULT["dee_out"] = dee.get(f"/api/groups/{gid}").status_code

# Deleting bob's account hands the group to cy and shows "Former member".
RESULT["bob_deleted"] = admin.request("DELETE", "/api/auth/users", json={"username": MEMBER}).status_code
page = cy.get(f"/api/groups/{gid}").json()
RESULT["page_after_delete"] = [[p["username"], p["role"]] for p in page["people"]], \
                              [[p["display_name"], p["former"]] for p in page["past"]]

# The last one out archives it.
RESULT["cy_leaves"] = cy.delete(f"/api/groups/{gid}/members/cy").json()
RESULT["archived"] = admin.get(f"/api/groups/{gid}").json()["archived"]
RESULT["add_to_archived"] = admin.post(f"/api/groups/{gid}/members", json={"username": "dee"}).status_code

# The access audit.
from src.events import access_audit_rows, verify_access_audit
rows = access_audit_rows(limit=100)
RESULT["actions"] = [r["action"] for r in reversed(rows)]
RESULT["first"] = rows[-1]
RESULT["intact"] = verify_access_audit()
from core.database import SessionLocal, Event
db = SessionLocal()
ev = db.query(Event).filter(Event.kind == "access_audit").order_by(Event.id.asc()).offset(2).first()
d = json.loads(ev.detail); d["subject"] = "someone else"; ev.detail = json.dumps(d, sort_keys=True)
db.commit(); bad_id = ev.id; db.close()
RESULT["tampered"] = [verify_access_audit(), bad_id]
'''


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("b2519-groups"), _PROBE)


def test_only_admins_and_people_given_the_switch_make_groups(probe):
    assert probe["bob_may"] == {"can_create": False}
    status, detail = probe["bob_refused"]
    assert status == 403 and "admin has to let you" in detail
    status, made = probe["made"]
    assert status == 200 and made["my_role"] == "owner" and made["name"] == "Ops"
    assert [(p["username"], p["role"]) for p in made["people"]] == [("bob", "owner")]
    assert probe["twin"] == 409                     # names are unique, ignoring case and spaces


def test_a_group_is_not_there_for_an_outsider(probe):
    assert probe["outsider"] == [404, 404, 404, []]
    gid = probe["made"][1]["id"]
    page, mine, every, bob_all = probe["admin_sees"]
    assert page == 200 and mine == [] and every == [gid]
    assert bob_all == [gid]                         # ?all=1 is an admin's; bob gets his own


def test_each_role_does_what_it_may(probe):
    assert probe["add_cy"] == 200 and probe["add_nobody"] == 404
    assert probe["mgr_adds_owner"] == 403           # a manager adds members only
    assert probe["mgr_adds_member"] == 200
    assert probe["member_adds"] == 403
    assert probe["mgr_renames"] == 403 and probe["mgr_sets_role"] == 403
    assert probe["renamed"] == "Operations"


def test_a_group_keeps_an_owner(probe):
    status, detail = probe["last_owner_demoted"]
    assert status == 409 and "needs an owner" in detail
    assert probe["last_owner_leaves"] == 409


def test_sharing_a_group_widens_only_what_was_shown_to_groups(probe):
    assert probe["email_before"] == [None]
    assert probe["email_after"] == ["cy@example.com"]
    assert probe["dir_bob"] == ["bob", "cy", "dee"]
    assert probe["dir_admin"] == ["ada", "bob", "cy", "dee"]


def test_a_leaver_is_grayed_and_a_deleted_account_is_a_former_member(probe):
    assert probe["dee_leaves"]["left"] is True
    current, past = probe["page_after_leave"]
    assert current == [["bob", "owner"], ["cy", "manager"]]
    assert past == [["dee", "dee", False]]           # their name, shown as someone who was
    assert probe["dee_out"] == 404
    assert probe["bob_deleted"] == 200
    current, past = probe["page_after_delete"]
    assert current == [["cy", "owner"]]              # the longest-standing manager runs it now
    assert ["Former member", True] in past and ["dee", False] in past


def test_the_last_one_out_archives_it(probe):
    assert probe["cy_leaves"]["left"] is True
    assert probe["archived"] is True
    assert probe["add_to_archived"] == 409


def test_every_change_is_on_a_chain_that_shows_where_it_was_altered(probe):
    actions = probe["actions"]
    assert actions[:4] == ["group_create", "group_join", "group_join", "group_rename"]
    for action in ("group_leave", "group_role", "group_remove", "group_archive"):
        assert action in actions
    first = probe["first"]
    assert first["actor"] == "bob" and first["group"] == "Ops" and first["actor_id"]
    assert len(first["row_hash"]) == 64
    assert probe["intact"]["ok"] is True and probe["intact"]["checked"] == len(actions)
    broken, bad_id = probe["tampered"]
    assert broken["ok"] is False and broken["broken_at"] == bad_id


# ── the wiring ──────────────────────────────────────────────────────────────

def test_the_switch_the_panel_and_the_routes_are_wired():
    from core.auth import DEFAULT_PRIVILEGES
    assert DEFAULT_PRIVILEGES["can_create_groups"] is False
    admin_js = (ROOT / "static" / "js" / "admin.js").read_text(encoding="utf-8")
    assert "can_create_groups: 'Create groups'" in admin_js
    registry = (ROOT / "static" / "js" / "settings" / "registry.js").read_text(encoding="utf-8")
    assert "id: 'groups'" in registry
    settings = (ROOT / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert "import('./groups.js')" in settings
    index = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'data-settings-panel="groups"' in index and 'id="groups-page-add-name"' in index
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "app.include_router(setup_group_routes(auth_manager))" in app


def test_erase_and_export_reach_groups():
    auth_routes = (ROOT / "routes" / "auth_routes.py").read_text(encoding="utf-8")
    start = auth_routes.index("def _erase_deleted(")
    assert "forget_account(account_id)" in auth_routes[start:auth_routes.index("\n    def ", start)]
    account_data = (ROOT / "src" / "account_data.py").read_text(encoding="utf-8")
    assert 'account["groups"] = export_for(row.get("id"))' in account_data


def test_the_general_prune_leaves_the_access_audit_alone(tmp_path, monkeypatch):
    """Two days old, with every other window at one day: the access audit's own
    six years are the ones that count."""
    from datetime import timedelta

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import core.database as cdb
    from src import events
    engine = create_engine(f"sqlite:///{tmp_path / 'prune.db'}")
    cdb.Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", make)
    assert events.record_access_audit("grant", actor="alice", subject="bob")
    with make() as db:
        db.add(cdb.Event(kind="llm_round", owner="alice"))
        db.commit()
        db.query(cdb.Event).update({"ts": cdb.utcnow_naive() - timedelta(days=2)})
        db.commit()
    events.prune_events(1, auth_days=1, budget_seconds=0)
    with make() as db:
        assert [e.kind for e in db.query(cdb.Event).all()] == ["access_audit"]


# ── the panel ───────────────────────────────────────────────────────────────

_CASE = """
import { installDom } from './dom.js';
const document = installDom();
const ids = ['groups-list', 'groups-all-row', 'groups-all', 'groups-new', 'groups-new-name', 'groups-new-go',
  'groups-result', 'groups-page', 'groups-page-name', 'groups-page-description', 'groups-page-edit',
  'groups-page-rename', 'groups-page-rename-go', 'groups-page-archive', 'groups-page-people',
  'groups-page-add', 'groups-page-add-name', 'groups-page-add-role', 'groups-page-add-go',
  'groups-page-past', 'groups-page-leave'];
for (const id of ids) {
  const tag = id === 'groups-page-add-role' ? 'select' : (id.endsWith('-name') || id === 'groups-all' || id === 'groups-page-rename') ? 'input' : 'div';
  const el = document.body.appendChild(document.createElement(tag));
  el.id = id;
  if (tag === 'select') {
    for (const v of ['member', 'manager', 'owner']) { const o = el.appendChild(document.createElement('option')); o.value = v; }
  }
}
const sent = [];
globalThis.fetch = async (url, opts = {}) => {
  sent.push([opts.method || 'GET', url, opts.body ? JSON.parse(opts.body) : null]);
  return { ok: true, status: 200, json: async () => ({ groups: [], can_create: true, is_admin: false }) };
};
const g = await import('./groups.js');
g.drawList({ groups: [{ id: 'g1', name: 'Ops', members: 3, my_role: 'manager', archived: false }], can_create: false, is_admin: false });
const out = {
  rows: document.getElementById('groups-list').childNodes.length,
  rowText: document.getElementById('groups-list').childNodes[0].childNodes.map((n) => n.textContent),
  makeHidden: document.getElementById('groups-new').hidden,
  allHidden: document.getElementById('groups-all-row').hidden,
};
g.drawGroup({ id: 'g1', name: 'Ops', description: 'Nights', archived: false, my_role: 'manager', me: 'cy',
  may_edit: false, may_manage: true,
  people: [{ username: 'bob', display_name: 'Bob B', role: 'owner' },
           { username: 'cy', display_name: 'cy', role: 'manager' },
           { username: 'dee', display_name: 'Dee', role: 'member' }],
  past: [{ username: null, display_name: 'Former member', former: true }] });
const people = document.getElementById('groups-page-people').childNodes;
out.removable = people.map((r) => r.childNodes.some((n) => n.textContent === 'Remove'));
out.editHidden = document.getElementById('groups-page-edit').hidden;
out.addHidden = document.getElementById('groups-page-add').hidden;
out.ownerOption = document.getElementById('groups-page-add-role').options.map((o) => !!o.disabled);
out.past = document.getElementById('groups-page-past').textContent;
document.getElementById('groups-page-add-name').value = 'eve';
await g.addPerson();
out.sent = sent[0];
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_panel_shows_only_what_a_role_may_do(tmp_path):
    from test_tool_effect_surfaces_js import _DOM
    js = ROOT / "static" / "js"
    for name in ("groups.js", "peoplePicker.js", "brandKit.js", "groupLibrary.js"):
        shutil.copy(js / name, tmp_path / name)
    (tmp_path / "dom.js").write_text(_DOM, encoding="utf-8")
    (tmp_path / "case.mjs").write_text(_CASE, encoding="utf-8")
    run = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True,
                         timeout=30, cwd=tmp_path)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["rows"] == 1 and out["rowText"][:2] == ["Ops", "3 people · Manager"]
    assert out["makeHidden"] is True and out["allHidden"] is True
    assert out["removable"] == [False, False, True]   # a manager removes members, not owners or themselves
    assert out["editHidden"] is True and out["addHidden"] is False
    assert out["ownerOption"] == [False, True, True]  # and adds members only
    assert out["past"] == "Was in this group: Former member"
    assert out["sent"] == ["POST", "/api/groups/g1/members", {"username": "eve", "role": "member"}]

