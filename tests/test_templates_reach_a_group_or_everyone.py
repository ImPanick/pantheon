# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2559`. Templates for a person, a group or everyone, with locks,
versions and a brand kit.

Team collaboration plan, phase 6b, second part (the owner, 2026-12-11: *"A
user (or group) should be able to create templates as well for themselves or
their group, or organization to use as a whole… Be it invoice templates,
letterheads etc.."*). What holds:

* a person shares their own template with people or groups, to make copies
  from (viewer) or to change too (editor); anyone else is told "not found";
* a group's owners and managers publish a template to the group, which every
  member uses and only they change; publishing keeps the author's own, and
  the published copy has no owner, so it outlives the author's account (it
  then reads "Former member");
* an admin, or someone given `can_publish_templates`, publishes one for
  everyone, and it may hold no one's personal details;
* a published template locks its header, footer or page; a document made
  from it records the template, its version and the locks, and its page
  setup keeps a locked part as it came; anyone can still copy the template
  into their own, unlocked;
* every save is a version, and withdrawing a published template stops it
  being offered; each publish, change, lock and withdrawal is a row of the
  access audit;
* a brand kit (a group's or the install's) fills `{{brand.logo}}`,
  `{{brand.name}}` and `{{brand.address}}` and gives the copy its fonts and
  colours; its logo is shared with exactly the people the kit is for, through
  a grant the access review lists;
* the picker groups templates as the server answers them and offers only
  what the caller's role allows; page setup shows a locked part and does not
  offer it; Print as PDF and Export as Word take the kit's fonts and colours;
  a group's page and the Groups tab draw the brand kits;
* an old database gains the columns.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import document_templates as dt
from src import page_layout
from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
LOGO = "0123456789abcdef0123456789abcdef.png"
OTHER = "fedcba9876543210fedcba9876543210.png"
SVG = "abcdefabcdefabcdefabcdefabcdefab.svg"


class Uploads:
    """The three things the routes ask of the upload store."""

    def __init__(self, rows):
        self.rows = rows
        self.reserved = []

    def validate_upload_id(self, upload_id):
        return re.fullmatch(r"[0-9a-f]{32}(\.[a-z]+)?", upload_id or "") is not None

    def reserve_upload(self, upload_id, owner=None, auth_manager=None, allow_admin=False):
        row = self.rows.get(upload_id)
        if not row or row["owner"] != owner:
            return None
        self.reserved.append((upload_id, owner))
        return dict(row)

    def _load_upload_index(self):
        return dict(self.rows)


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.document.document_comment_routes as croutes
    import routes.document.document_routes as droutes
    import routes.document.document_template_routes as troutes
    from src import groups, web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    for mod in (cdb, droutes, croutes, troutes):
        monkeypatch.setattr(mod, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave", "erin"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    ops = groups.create(manager, "ada", "Ops")["id"]
    groups.add_member(manager, "ada", ops, "bob", "manager")
    groups.add_member(manager, "ada", ops, "carol", "member")
    uploads = Uploads({LOGO: {"id": LOGO, "owner": "bob", "mime": "image/png", "name": "logo.png"},
                       OTHER: {"id": OTHER, "owner": "bob", "mime": "image/png", "name": "new.png"},
                       SVG: {"id": SVG, "owner": "bob", "mime": "image/svg+xml", "name": "logo.svg"}})
    yield SimpleNamespace(db=SessionLocal, am=manager, cdb=cdb, ops=ops, uploads=uploads)
    engine.dispose()


def _client(w, who):
    import routes.document.document_routes as droutes
    app = FastAPI()
    app.include_router(droutes.setup_document_routes(None, w.uploads))
    return TestClient(as_person(app, who, auth_manager=w.am))


def _template(w, who, name="Letterhead", content="Dear {{Client}},", layout=None):
    res = _client(w, who).post("/api/document-templates", json={"name": name, "content": content, "layout": layout})
    assert res.status_code == 200, res.text
    return res.json()


def _audit(actions):
    from src.events import access_audit_rows
    return [r for r in access_audit_rows(limit=200) if r.get("action") in actions]


# ── a person's own, shared ──────────────────────────────────────────────────

def test_a_person_shares_their_template_to_copy_from_or_to_change(world):
    w = world
    t = _template(w, "ada")
    ada, bob, carol = _client(w, "ada"), _client(w, "bob"), _client(w, "carol")
    assert bob.get(f"/api/document-templates/{t['id']}").status_code == 404
    res = ada.post(f"/api/document-templates/{t['id']}/shares", json={"name": "bob", "role": "viewer"})
    assert res.status_code == 200, res.text
    listed = {x["id"]: x for x in bob.get("/api/document-templates").json()["templates"]}
    assert listed[t["id"]]["role"] == "viewer" and listed[t["id"]]["shared_by"] == "ada"
    filled = bob.post(f"/api/document-templates/{t['id']}/fill", json={"values": {"Client": "Acme"}})
    assert filled.status_code == 200 and filled.json()["content"] == "Dear Acme,"
    assert bob.put(f"/api/document-templates/{t['id']}", json={"content": "Hi {{Client}}"}).status_code == 403
    assert bob.post(f"/api/document-templates/{t['id']}/shares", json={"name": "carol"}).status_code == 403
    assert bob.delete(f"/api/document-templates/{t['id']}").status_code == 403
    assert carol.post(f"/api/document-templates/{t['id']}/fill", json={}).status_code == 404
    # As an editor, a new version; only the owner sees who it is shared with.
    ada.post(f"/api/document-templates/{t['id']}/shares", json={"name": "bob", "role": "editor"})
    changed = bob.put(f"/api/document-templates/{t['id']}", json={"content": "Hi {{Client}}"})
    assert changed.status_code == 200 and changed.json()["version"] == 2
    got = ada.get(f"/api/document-templates/{t['id']}").json()
    assert got["content"] == "Hi {{Client}}" and [v["version"] for v in got["versions"]] == [2, 1]
    assert got["versions"][0]["saved_by"] == "bob"
    share = ada.get(f"/api/document-templates/{t['id']}/shares").json()["shares"][0]
    assert share["name"] == "bob" and share["role"] == "editor"
    assert ada.delete(f"/api/document-templates/{t['id']}/shares/{share['id']}").json()["shares"] == []
    assert bob.get(f"/api/document-templates/{t['id']}").status_code == 404
    # A share only goes on a template of one's own; a personal one locks nothing.
    assert ada.put(f"/api/document-templates/{t['id']}", json={"locked": ["header"]}).status_code == 400


# ── a group's ───────────────────────────────────────────────────────────────

def test_a_groups_manager_publishes_and_every_member_uses_it(world):
    w = world
    mine = _template(w, "bob", content="Dear {{Client}},", layout={"header": "Ops team"})
    bob, carol, dave = _client(w, "bob"), _client(w, "carol"), _client(w, "dave")
    res = bob.post(f"/api/document-templates/{mine['id']}/publish",
                   json={"scope": "group", "group": w.ops, "locked": ["header"]})
    assert res.status_code == 200, res.text
    pub = res.json()
    assert pub["scope"] == "group" and pub["group_name"] == "Ops" and pub["locked"] == ["header"]
    assert pub["published_by"] == "bob" and pub["source_id"] == mine["id"] and pub["id"] != mine["id"]
    # The author keeps theirs; the group's has no owner, so it outlives them.
    db = w.db()
    try:
        from core.database import DocumentTemplate
        row = db.query(DocumentTemplate).filter(DocumentTemplate.id == pub["id"]).one()
        assert row.owner is None and row.owner_id is None and row.group_id == w.ops
    finally:
        db.close()
    assert bob.get(f"/api/document-templates/{mine['id']}").json()["scope"] == "personal"
    seen = {x["id"]: x["role"] for x in carol.get("/api/document-templates").json()["templates"]}
    assert seen == {pub["id"]: "viewer"}
    assert carol.post(f"/api/document-templates/{pub['id']}/fill", json={"values": {"Client": "Zed"}}).status_code == 200
    assert carol.put(f"/api/document-templates/{pub['id']}", json={"content": "x"}).status_code == 403
    assert dave.get(f"/api/document-templates/{pub['id']}").status_code == 404
    # A member doesn't publish to the group; nobody publishes to a group they aren't in.
    hers = _template(w, "carol", name="Mine")
    assert carol.post(f"/api/document-templates/{hers['id']}/publish",
                      json={"scope": "group", "group": w.ops}).status_code == 403
    theirs = _template(w, "dave", name="Theirs")
    assert dave.post(f"/api/document-templates/{theirs['id']}/publish",
                     json={"scope": "group", "group": w.ops}).status_code == 404
    # The same name twice in one group is refused.
    assert bob.post(f"/api/document-templates/{mine['id']}/publish",
                    json={"scope": "group", "group": w.ops}).status_code == 409
    # A change is a new version, a new lock is audited, and withdrawing ends it.
    changed = bob.put(f"/api/document-templates/{pub['id']}", json={"content": "Hello {{Client}}",
                                                                    "locked": ["header", "layout"]})
    assert changed.status_code == 200 and changed.json()["version"] == 2
    assert changed.json()["locked"] == ["header", "layout"]
    assert bob.delete(f"/api/document-templates/{pub['id']}").json()["withdrawn"] is True
    assert carol.get(f"/api/document-templates/{pub['id']}").status_code == 404
    assert [x["id"] for x in carol.get("/api/document-templates").json()["templates"]] == [hers["id"]]
    actions = [r["action"] for r in _audit({"template_publish", "template_change", "template_lock", "template_withdraw"})]
    for action in ("template_publish", "template_change", "template_lock", "template_withdraw"):
        assert action in actions, action
    lists = bob.get("/api/document-templates").json()
    assert lists["publish_to"] == [{"id": w.ops, "name": "Ops"}] and lists["everyone"] is False


def test_a_published_template_names_a_gone_author_as_a_former_member(world):
    from src import template_access as ta
    t = SimpleNamespace(scope="group", version=1, locked=None, group_id="g", published_by_id="gone-id",
                        source_id="s", owner=None, owner_id=None)
    gone = SimpleNamespace(username_for_id=lambda aid: None)
    assert ta.summary_extra(None, gone, t, "viewer", {})["published_by"] == "Former member"


def test_erasing_the_author_keeps_what_they_published_and_takes_their_own(world):
    from src import account_data
    w = world
    mine = _template(w, "bob", name="Ops letter", content="Dear {{Client}},")
    pub = _client(w, "bob").post(f"/api/document-templates/{mine['id']}/publish",
                                 json={"scope": "group", "group": w.ops}).json()
    db = w.db()
    try:
        assert db.query(w.cdb.DocumentTemplateVersion).filter_by(template_id=mine["id"]).count() == 1
    finally:
        db.close()
    account_data._erase_rows(["bob"])
    db = w.db()
    try:
        assert db.get(w.cdb.DocumentTemplate, mine["id"]) is None
        assert db.query(w.cdb.DocumentTemplateVersion).filter_by(template_id=mine["id"]).count() == 0
        assert db.get(w.cdb.DocumentTemplate, pub["id"]) is not None
    finally:
        db.close()
    names = [t["name"] for t in _client(w, "carol").get("/api/document-templates").json()["templates"]]
    assert names == ["Ops letter"]


# ── everyone's ──────────────────────────────────────────────────────────────

def test_someone_allowed_publishes_for_everyone_without_personal_details(world):
    w = world
    carol, dave = _client(w, "carol"), _client(w, "dave")
    plain = _template(w, "carol", name="Invoice", content="Invoice for {{Client}}")
    assert carol.post(f"/api/document-templates/{plain['id']}/publish", json={"scope": "everyone"}).status_code == 403
    assert w.am.set_privileges("carol", {"can_publish_templates": True})
    for content, words in (("Mail me at carol@example.com", "an email address"),
                           ("Call 907 555 0142 today", "a phone number"),
                           ("Signed, Caroline", "your name")):
        w.am.update_profile("carol", {"first_name": "Caroline"})
        bad = _template(w, "carol", name=f"Bad {words}", content=content)
        res = carol.post(f"/api/document-templates/{bad['id']}/publish", json={"scope": "everyone"})
        assert res.status_code == 400 and words in res.text, (content, res.text)
    res = carol.post(f"/api/document-templates/{plain['id']}/publish", json={"scope": "everyone"})
    assert res.status_code == 200, res.text
    pub = res.json()
    seen = {x["id"]: x["role"] for x in dave.get("/api/document-templates").json()["templates"]}
    assert seen == {pub["id"]: "viewer"}
    assert carol.put(f"/api/document-templates/{pub['id']}", json={"content": "Email x@y.io"}).status_code == 400
    assert _client(w, "ada").put(f"/api/document-templates/{pub['id']}", json={"content": "Bill {{Client}}"}).status_code == 200


def test_the_privilege_is_off_by_default_and_offered_to_admins():
    from core.auth import DEFAULT_PRIVILEGES
    assert DEFAULT_PRIVILEGES["can_publish_templates"] is False
    admin_js = (ROOT / "static/js/admin.js").read_text()
    assert "can_publish_templates: 'Publish templates for everyone'" in admin_js


# ── locks on a copy ─────────────────────────────────────────────────────────

def test_a_copy_keeps_what_its_template_locks(world):
    w = world
    mine = _template(w, "bob", content="Dear {{Client}},", layout={"header": "Ops {{Client}}", "size": "a4"})
    bob, carol, dave = _client(w, "bob"), _client(w, "carol"), _client(w, "dave")
    pub = bob.post(f"/api/document-templates/{mine['id']}/publish",
                   json={"scope": "group", "group": w.ops, "locked": ["header"]}).json()
    filled = carol.post(f"/api/document-templates/{pub['id']}/fill", json={"values": {"Client": "Zed"}}).json()
    assert filled["locked"] == ["header"] and filled["template_version"] == 1
    assert filled["layout"]["header"] == "Ops Zed"
    doc = carol.post("/api/document", json={"title": filled["title"], "content": filled["content"],
                                            "layout": filled["layout"], "template_id": filled["template_id"]})
    assert doc.status_code == 200, doc.text
    doc = doc.json()
    assert doc["template_id"] == pub["id"] and doc["template_version"] == 1 and doc["locked_parts"] == ["header"]
    url = f"/api/document/{doc['id']}/layout"
    moved = carol.put(url, json={"layout": {**doc["layout"], "header": "Mine now"}})
    assert moved.status_code == 403 and "header" in moved.text
    margins = carol.put(url, json={"layout": {**doc["layout"], "margins": {"top": 10}}})
    assert margins.status_code == 200 and margins.json()["layout"]["header"] == "Ops Zed"
    # Someone the template does not reach can't claim it.
    assert dave.post("/api/document", json={"title": "x", "content": "y",
                                            "template_id": pub["id"]}).status_code == 404
    # Anyone it reaches can copy it into their own, unlocked.
    copy = carol.post(f"/api/document-templates/{pub['id']}/copy")
    assert copy.status_code == 200, copy.text
    copy = copy.json()
    assert copy["scope"] == "personal" and copy["role"] == "owner" and copy["locked"] == []
    assert copy["layout"]["header"] == "Ops {{Client}}"
    again = carol.post(f"/api/document-templates/{pub['id']}/copy").json()
    assert again["name"] == "Letterhead (2)"


# ── a brand kit ─────────────────────────────────────────────────────────────

def test_a_groups_brand_kit_fills_its_templates_and_shares_its_logo(world):
    from src import brand_kits
    w = world
    bob, carol, dave = _client(w, "bob"), _client(w, "carol"), _client(w, "dave")
    kit = {"name": "Ops Ltd", "logo": LOGO, "address": "1 Main St\nAnchorage",
           "colors": {"primary": "#112233"}, "fonts": {"body": "Inter", "heading": "Lora"}}
    res = bob.put(f"/api/brand-kits/group/{w.ops}", json=kit)
    assert res.status_code == 200, res.text
    assert res.json()["logo"] == LOGO and res.json()["editable"] is True
    assert carol.put(f"/api/brand-kits/group/{w.ops}", json=kit).status_code == 403
    assert dave.put(f"/api/brand-kits/group/{w.ops}", json=kit).status_code == 404
    assert [k["name"] for k in carol.get("/api/brand-kits").json()["kits"]] == ["Ops Ltd"]
    assert dave.get("/api/brand-kits").json()["kits"] == []
    # The logo opens for the group, and no one else.
    assert brand_kits.file_shared_with(w.am, "carol", LOGO, "bob")
    assert not brand_kits.file_shared_with(w.am, "dave", LOGO, "bob")
    for bad, words in (({**kit, "logo": SVG}, "PNG"), ({**kit, "colors": {"primary": "red"}}, "#rrggbb"),
                       ({**kit, "fonts": {"body": "x;}"}}, "font")):
        res = bob.put(f"/api/brand-kits/group/{w.ops}", json=bad)
        assert res.status_code == 400 and words in res.text, res.text
    # A template that uses the kit is filled from it and takes its look.
    mine = _template(w, "bob", content="{{brand.name}} writes to {{Client}}",
                     layout={"header": "{{brand.logo}}", "footer": "{{brand.address}}"})
    pub = bob.post(f"/api/document-templates/{mine['id']}/publish", json={"scope": "group", "group": w.ops}).json()
    asked = [f["name"] for f in pub["fields"] if not f["built_in"]]
    assert asked == ["Client"]
    filled = carol.post(f"/api/document-templates/{pub['id']}/fill",
                        json={"values": {"Client": "Zed", "brand.name": "Not us"}}).json()
    assert filled["content"] == "Ops Ltd writes to Zed"
    assert filled["layout"]["header"] == f"![Ops Ltd](/api/upload/{LOGO})"
    assert filled["layout"]["footer"] == "1 Main St  \nAnchorage"
    assert filled["layout"]["style"] == {"font": "Inter", "heading_font": "Lora", "color": "#112233"}
    # Carol's copy shows bob's logo: it is reserved for him, as it is his.
    doc = carol.post("/api/document", json={"title": "x", "content": filled["content"], "layout": filled["layout"],
                                            "template_id": pub["id"]})
    assert doc.status_code == 200, doc.text
    assert (LOGO, "bob") in w.uploads.reserved
    assert brand_kits.reserve_for_copy(w.uploads, w.am, "dave", f"![x](/api/upload/{LOGO})") == LOGO
    # A new logo takes the old one's grant back.
    bob.put(f"/api/brand-kits/group/{w.ops}", json={**kit, "logo": OTHER})
    assert not brand_kits.file_shared_with(w.am, "carol", LOGO, "bob")
    assert brand_kits.file_shared_with(w.am, "carol", OTHER, "bob")
    assert _audit({"brand_kit_change"})
    # An admin out of the group is no one there: they join it first.
    from src import groups
    groups.set_role(w.am, "ada", w.ops, "bob", "owner")
    groups.remove_member(w.am, "ada", w.ops, "ada")
    ada = _client(w, "ada")
    assert ada.get("/api/brand-kits").json()["kits"] == []
    assert ada.put(f"/api/brand-kits/group/{w.ops}", json=kit).status_code == 404


def test_the_installs_brand_kit_is_for_everyone(world):
    from src import access, brand_kits
    w = world
    kit = {"name": "Pantheon Co", "logo": LOGO}
    assert _client(w, "carol").put("/api/brand-kits/everyone", json=kit).status_code == 403
    # Only the uploader can pick their upload as a logo.
    assert _client(w, "ada").put("/api/brand-kits/everyone", json=kit).status_code == 404
    res = _client(w, "bob").put("/api/brand-kits/everyone", json=kit)
    assert res.status_code == 403
    assert w.am.set_privileges("bob", {"can_publish_templates": True})
    res = _client(w, "bob").put("/api/brand-kits/everyone", json=kit)
    assert res.status_code == 200, res.text
    assert brand_kits.file_shared_with(w.am, "erin", LOGO, "bob")
    db = w.db()
    try:
        rows = [r for r in access.review(db, auth=w.am) if r["kind"] == "file"]
    finally:
        db.close()
    assert rows and rows[0]["to"] == "Everyone" and rows[0]["to_kind"] == "install"
    assert rows[0]["people"] == len(w.am.users)
    review_js = (ROOT / "static/js/accessReview.js").read_text()
    assert "g.to_kind === 'install'" in review_js
    kits = _client(w, "erin").get("/api/brand-kits").json()
    assert [k["name"] for k in kits["kits"]] == ["Pantheon Co"] and kits["everyone_editable"] is False


def test_a_brand_field_takes_only_the_kits_words():
    assert dt.fill("{{brand.name}} {{today}}", {"brand.name": "Typed", "today": "Tuesday"},
                   today="Monday", built={"brand.name": "Acme"}) == "Acme Tuesday"
    assert dt.fill("{{brand.name|Our firm}}", {}, built={}) == "Our firm"
    fields = dt.fields_in("{{brand.logo}} {{brand.address}} {{Client}}")
    assert [f["built_in"] for f in fields] == [True, True, False]


def test_a_page_locks_its_parts():
    a = page_layout.clean({"header": "x", "footer": "y", "style": {"font": "Inter"}})
    assert page_layout.locked_changes(a, {**a, "header": "z"}, ["footer", "layout"]) == []
    assert page_layout.locked_changes(a, {**a, "footer": "z"}, ["footer"]) == ["footer"]
    assert page_layout.locked_changes(a, page_layout.clean({**a, "style": {}}), ["layout"]) == ["layout"]
    assert page_layout.locked_changes(None, None, ["header"]) == []
    with pytest.raises(page_layout.LayoutError):
        page_layout.clean_parts(["body"])
    with pytest.raises(page_layout.LayoutError, match="#rrggbb"):
        page_layout.clean({"style": {"color": "url(x)"}})


def test_an_old_database_gains_the_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    import core.database as cdb
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE documents (id TEXT PRIMARY KEY, title TEXT)"))
        conn.execute(text("CREATE TABLE document_templates (id TEXT PRIMARY KEY, name TEXT)"))
        conn.execute(text("INSERT INTO document_templates (id, name) VALUES ('t1', 'Old')"))
    cdb._migrate_add_template_scope_columns(engine)
    cdb._migrate_add_template_scope_columns(engine)   # twice is harmless
    cols = {c["name"] for c in inspect(engine).get_columns("document_templates")}
    assert {"scope", "group_id", "source_id", "published_by_id", "version", "locked", "withdrawn_at"} <= cols
    assert {"template_id", "template_version", "locked_parts"} <= {c["name"] for c in inspect(engine).get_columns("documents")}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT scope, version FROM document_templates")).one() == ("personal", 1)
    src = (ROOT / "core" / "database.py").read_text()
    assert src.index("_migrate_add_template_scope_columns()") > src.index("_migrate_add_page_layout_columns()")
    engine.dispose()


# ── the screens ─────────────────────────────────────────────────────────────

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
JS = ROOT / "static" / "js"


def _node(tmp_path, body):
    case = tmp_path / "case.mjs"
    case.write_text(
        "globalThis.self = globalThis; globalThis.window = globalThis;\n"
        "import { createRequire } from 'module';\n"
        "const require = createRequire(import.meta.url);\n"
        f"const docx = require({json.dumps(str(ROOT / 'static' / 'lib' / 'docx.umd.min.js'))});\n"
        "const fs = require('fs');\n"
        f"const tpl = await import({json.dumps((JS / 'docTemplates.js').as_uri())});\n"
        f"const setup = await import({json.dumps((JS / 'pageSetupDialog.js').as_uri())});\n"
        f"const pl = await import({json.dumps((JS / 'pageLayout.js').as_uri())});\n"
        f"const md = await import({json.dumps((JS / 'mdDocx.js').as_uri())});\n"
        f"const kit = await import({json.dumps((JS / 'brandKit.js').as_uri())});\n"
        + body)
    proc = subprocess.run(["node", str(case)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@needs_node
def test_the_picker_groups_templates_and_offers_what_the_role_allows(tmp_path):
    rows = [
        {"name": "Mine", "scope": "personal", "role": "owner"},
        {"name": "Bob's", "scope": "personal", "role": "viewer", "shared_by": "bob"},
        {"name": "Ops letter", "scope": "group", "role": "editor", "group": "g1", "group_name": "Ops",
         "version": 3, "published_by": "Former member", "locked": ["header", "layout"]},
        {"name": "Ops memo", "scope": "group", "role": "viewer", "group": "g1", "group_name": "Ops"},
        {"name": "Invoice", "scope": "everyone", "role": "viewer"},
    ]
    out = _node(tmp_path, (
        f"const rows = {json.dumps(rows)};\n"
        "console.log(JSON.stringify({\n"
        "  sections: tpl.sectionsOf(rows).map((s) => [s.title, s.items.map((t) => t.name)]),\n"
        "  meta: rows.map((t) => tpl.metaLine(t)),\n"
        "  acts: rows.map((t) => tpl.actionsFor(t, { publishTo: [{ id: 'g1', name: 'Ops' }] })),\n"
        "  lone: tpl.actionsFor(rows[0], {}),\n"
        "}));\n"))
    assert out["sections"] == [["My templates", ["Mine"]], ["Shared with me", ["Bob's"]],
                               ["Ops", ["Ops letter", "Ops memo"]], ["Everyone", ["Invoice"]]]
    assert out["meta"][1] == "No fields · shared by bob"
    assert out["meta"][2] == ("No fields · version 3 · published by Former member · "
                              "keeps its header and paper, margins and page numbers")
    assert out["acts"][0] == ["use", "edit", "share", "publish", "delete"]
    assert out["acts"][1] == ["use", "copy"]
    assert out["acts"][2] == ["use", "edit", "copy", "locks", "withdraw"]
    assert out["acts"][3] == ["use", "copy"]
    assert out["lone"] == ["use", "edit", "share", "delete"]   # nowhere to publish


@needs_node
def test_page_setup_keeps_a_locked_part_and_the_kit_gives_the_look(tmp_path):
    style = {"font": "Inter", "heading_font": "Georgia", "color": "#112233", "accent": "#c0392b"}
    layout = page_layout.clean({"footer": "x", "style": style})
    out = _node(tmp_path, (
        f"const layout = {json.dumps(layout)};\n"
        "const doc = await md.buildDocument(docx, '# Title\\n\\nBody.', { layout });\n"
        "const buf = await docx.Packer.toBuffer(doc);\n"
        "console.log(JSON.stringify({\n"
        "  sentence: setup.lockedSentence(['header', 'layout']),\n"
        "  none: setup.lockedSentence([]),\n"
        "  kept: setup.layoutFrom({ size: { value: 'a4' }, orientation: { value: 'portrait' }, margins: {},"
        " header: { value: '' }, footer: { value: '' }, differentFirst: { checked: false }, firstHeader: { value: '' },"
        " firstFooter: { value: '' }, pageNumbers: { value: 'none' }, numberAt: { value: 'footer-center' } }, layout).style,\n"
        "  css: pl.styleCss(layout),\n"
        "  bad: pl.styleCss({ style: { color: 'red;}body{x:1', font: 'Evil' } }),\n"
        "  word: md.wordStyles(layout),\n"
        "  plain: md.wordStyles(null),\n"
        "  bytes: buf.length,\n"
        "}));\n"))
    assert out["sentence"] == ("The template this document was made from keeps its header and "
                               "paper, margins and page numbers as they are.")
    assert out["none"] == ""
    assert out["kept"] == style
    assert 'body{font-family:"Inter",sans-serif;color:#112233}' in out["css"]
    assert 'h1,h2,h3,h4,h5,h6{font-family:"Georgia",serif;color:#c0392b}' in out["css"]
    assert "x:1" not in out["bad"] and "color" not in out["bad"]
    assert out["word"]["document"]["run"] == {"font": "Inter", "size": 22, "color": "112233"}
    assert out["word"]["heading1"]["run"] == {"font": "Georgia", "color": "C0392B"}
    assert out["plain"] == {"document": {"run": {"font": "Calibri", "size": 22},
                                         "paragraph": {"spacing": {"after": 160, "line": 276}}}}
    assert out["bytes"] > 0


@needs_node
def test_the_brand_kit_form_says_what_the_server_takes(tmp_path):
    out = _node(tmp_path, (
        "console.log(JSON.stringify({\n"
        "  body: kit.bodyFrom({ name: ' Acme ', logo: '', address: '1 Main\\r\\nTown ', primary: '#112233',"
        " accent: '', body: 'Inter', heading: '' }),\n"
        "  pick: kit.kitFor([{ group: null, name: 'All' }, { group: 'g1', name: 'Ops' }], 'g1').name,\n"
        "  all: kit.kitFor([{ group: null, name: 'All' }], null).name,\n"
        "  missing: kit.kitFor([], 'g2'),\n"
        "  said: kit.kitSummary({ name: 'Acme', logo: 'x', fonts: { body: 'Inter' }, colors: { primary: '#112233' } }),\n"
        "  empty: kit.kitSummary(null),\n"
        "}));\n"))
    assert out["body"] == {"name": "Acme", "logo": None, "address": "1 Main\nTown",
                           "colors": {"primary": "#112233"}, "fonts": {"body": "Inter"}}
    assert out["pick"] == "Ops" and out["all"] == "All" and out["missing"] is None
    assert out["said"] == "Brand kit: Acme, a logo, fonts Inter, colours #112233."
    assert out["empty"] == "No brand kit yet."


def test_the_screens_are_wired():
    doc = (JS / "document.js").read_text()
    assert "template_id }" in doc and "template: _templateOf.get(activeDocId)" in doc
    assert "locked: doc.lockedParts" in doc and "doc.locked_parts" in doc
    assert "{ id, own, name }" in doc
    groups = (JS / "groups.js").read_text()
    assert "drawGroupKit($('groups-page-brand')" in groups and "drawEveryoneKit($('brand-kit-everyone')" in groups
    html = (ROOT / "static" / "index.html").read_text()
    for el in ("groups-page-brand", "groups-page-brand-kit", "brand-kit-everyone", "brand-kit-everyone-form"):
        assert f'id="{el}"' in html
    tpl = (JS / "docTemplates.js").read_text()
    for route in ("/shares`", "/publish`", "/copy`", "method: 'PUT'"):
        assert route in tpl
