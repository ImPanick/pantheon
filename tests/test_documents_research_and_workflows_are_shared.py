# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2557`. Documents, research reports and workflows are shared.

Team collaboration plan, phase 6 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*): documents are shared as viewer, commenter or
editor with a person or a group; comments carry who wrote them and answer
each other in threads; two people saving the same words find out instead of
one losing their work; a research report is shared to read; a workflow is
published to a group, whose members each take a copy. What these hold:

* a document reaches the person or the group it is shared with, as the role
  says, and nobody else, who is told "not found";
* only the owner shares, changes a role, or takes a share back; a deleted
  document is shared with nobody;
* a viewer reads the comments, a commenter writes and answers them, an
  editor also resolves threads, the author alone changes their words and the
  author or the owner deletes;
* whoever is named, the thread's starter and the owner hear of a comment,
  once each, never its writer; someone who can no longer open the document
  shows grayed;
* an editor's save over words that changed since they opened them is a 409
  carrying the document as it stands; two people's autosaves stay two
  versions, each with its author;
* an editor cannot add a picture or change the PDF a document is drawn from;
* a research report is read by whoever it is shared with and changed by
  nobody but its owner;
* a workflow is published only to a group its owner is in, members copy it
  as theirs and switched off, and a deleted workflow is published nowhere;
* the screens call each of these routes and say what they are.
"""
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.document.document_comment_routes as croutes
    import routes.document.document_routes as droutes
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(droutes, "SessionLocal", SessionLocal)
    monkeypatch.setattr(croutes, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    yield SimpleNamespace(db=SessionLocal, am=manager, id=manager.account_id, cdb=cdb)
    engine.dispose()


def _client(w, who):
    import routes.document.document_routes as droutes
    app = FastAPI()
    app.include_router(droutes.setup_document_routes(None, None))
    return TestClient(as_person(app, who, auth_manager=w.am))


def _doc(w, owner="ada", title="Plan", content="First words."):
    import uuid
    doc_id = "d-" + uuid.uuid4().hex[:10]
    db = w.db()
    db.add(w.cdb.Document(id=doc_id, title=title, current_content=content, owner=owner,
                          owner_id=w.id(owner), is_active=True))
    db.commit()
    db.close()
    return doc_id


def _ops(w, *members):
    from src import groups
    gid = groups.create(w.am, "ada", "Ops")["id"]
    for name in members:
        groups.add_member(w.am, "ada", gid, name)
    return gid


def _share(w, doc_id, **body):
    res = _client(w, "ada").post(f"/api/document/{doc_id}/shares", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _inbox(w, who):
    from src import notifications
    return [r["title"] for r in notifications.inbox(w.id(who))["items"]]


def _clear(w):
    db = w.db()
    db.query(w.cdb.Notification).delete()
    db.commit()
    db.close()


# ── who reaches a document ──────────────────────────────────────────────────

def test_a_document_reaches_whom_it_is_shared_with_as_the_role_says(world):
    w = world
    doc_id = _doc(w)
    assert _client(w, "bob").get(f"/api/document/{doc_id}").status_code == 404
    _share(w, doc_id, name="bob", role="viewer")
    got = _client(w, "bob").get(f"/api/document/{doc_id}")
    assert got.status_code == 200, got.text
    assert got.json()["shared"] == {"owner": "ada", "role": "viewer"}
    assert _client(w, "carol").get(f"/api/document/{doc_id}").status_code == 404
    # A viewer cannot save, and is told why in words.
    res = _client(w, "bob").put(f"/api/document/{doc_id}", json={"content": "Mine now."})
    assert res.status_code == 403 and "viewer" in res.text and "editor" in res.text
    # The owner's own page says nothing about whose it is, and counts its shares.
    mine = _client(w, "ada").get(f"/api/document/{doc_id}").json()
    assert "shared" not in mine and mine["share_count"] == 1


def test_a_group_share_reaches_its_members_as_they_are_now(world):
    from src import groups
    w = world
    gid = _ops(w, "bob")
    doc_id = _doc(w)
    _share(w, doc_id, group=gid, role="editor")
    assert _client(w, "bob").get(f"/api/document/{doc_id}").json()["shared"]["role"] == "editor"
    assert _client(w, "carol").get(f"/api/document/{doc_id}").status_code == 404
    groups.add_member(w.am, "ada", gid, "carol")
    assert _client(w, "carol").get(f"/api/document/{doc_id}").status_code == 200
    groups.remove_member(w.am, "ada", gid, "bob")
    assert _client(w, "bob").get(f"/api/document/{doc_id}").status_code == 404


def test_only_the_owner_shares_and_a_group_must_be_theirs(world):
    w = world
    doc_id = _doc(w)
    _share(w, doc_id, name="bob", role="editor")
    # An editor cannot share it on.
    res = _client(w, "bob").post(f"/api/document/{doc_id}/shares", json={"name": "carol", "role": "viewer"})
    assert res.status_code == 403
    # A group the owner is not in is not found.
    theirs = "g-somebody-elses"
    res = _client(w, "ada").post(f"/api/document/{doc_id}/shares", json={"group": theirs, "role": "viewer"})
    assert res.status_code == 404
    # A role outside the three is refused in words.
    res = _client(w, "ada").post(f"/api/document/{doc_id}/shares", json={"name": "carol", "role": "manager"})
    assert res.status_code == 400 and "viewer, commenter or editor" in res.text


def test_sharing_again_changes_the_role_and_taking_it_back_ends_it(world):
    w = world
    doc_id = _doc(w)
    rows = _share(w, doc_id, name="bob", role="viewer")["shares"]
    assert len(rows) == 1
    rows = _share(w, doc_id, name="bob", role="editor")["shares"]
    assert len(rows) == 1 and rows[0]["role"] == "editor"
    gone = _client(w, "ada").delete(f"/api/document/{doc_id}/shares/{rows[0]['id']}")
    assert gone.status_code == 200, gone.text
    assert _client(w, "bob").get(f"/api/document/{doc_id}").status_code == 404


def test_shared_with_you_lists_what_reaches_the_person(world):
    w = world
    doc_id = _doc(w, title="Roadmap")
    _doc(w, title="Private")
    _share(w, doc_id, name="bob", role="commenter")
    items = _client(w, "bob").get("/api/documents/shared/with-me").json()["documents"]
    assert [(i["title"], i["owner"], i["role"]) for i in items] == [("Roadmap", "ada", "commenter")]
    assert _client(w, "carol").get("/api/documents/shared/with-me").json()["documents"] == []


def test_a_deleted_document_is_shared_with_nobody(world):
    from src import access as grants
    w = world
    doc_id = _doc(w)
    _share(w, doc_id, name="bob", role="viewer")
    assert _client(w, "ada").delete(f"/api/document/{doc_id}").status_code == 200
    db = w.db()
    try:
        assert grants.on(db, "document", doc_id, owner_id=w.id("ada")) == []
    finally:
        db.close()
    assert _client(w, "bob").get("/api/documents/shared/with-me").json()["documents"] == []


# ── comments ────────────────────────────────────────────────────────────────

def _comment(w, who, doc_id, **body):
    body.setdefault("quote", "First")
    return _client(w, who).post(f"/api/document/{doc_id}/comments", json=body)


def test_each_role_does_what_it_may_with_comments(world):
    w = world
    doc_id = _doc(w)
    _share(w, doc_id, name="bob", role="viewer")
    _share(w, doc_id, name="carol", role="commenter")
    _share(w, doc_id, name="dave", role="editor")
    first = _comment(w, "carol", doc_id, body="Is this the order?")
    assert first.status_code == 200, first.text
    cid = first.json()["id"]
    # A viewer reads them, and may do nothing to them.
    seen = _client(w, "bob").get(f"/api/document/{doc_id}/comments").json()["comments"]
    assert [c["author"] for c in seen] == ["carol"]
    assert not any(seen[0][k] for k in ("may_edit", "may_resolve", "may_delete", "may_reply"))
    assert _comment(w, "bob", doc_id, body="Me too").status_code == 403
    # Only the author changes the words.
    res = _client(w, "dave").patch(f"/api/document/{doc_id}/comments/{cid}", json={"body": "Changed"})
    assert res.status_code == 403
    # An editor resolves; a commenter who did not start the thread does not.
    reply = _comment(w, "dave", doc_id, body="Yes.", reply_to=cid).json()
    assert reply["reply_to"] == cid
    res = _client(w, "dave").patch(f"/api/document/{doc_id}/comments/{cid}", json={"resolved": True})
    assert res.status_code == 200, res.text
    # The author or the owner deletes; a thread goes with its replies.
    assert _client(w, "dave").delete(f"/api/document/{doc_id}/comments/{cid}").status_code == 403
    assert _client(w, "ada").delete(f"/api/document/{doc_id}/comments/{cid}").status_code == 200
    assert _client(w, "ada").get(f"/api/document/{doc_id}/comments").json()["comments"] == []


def test_a_reply_answers_the_thread_not_the_reply(world):
    w = world
    doc_id = _doc(w)
    _share(w, doc_id, name="bob", role="commenter")
    root = _comment(w, "bob", doc_id, body="One").json()["id"]
    r1 = _comment(w, "ada", doc_id, body="Two", reply_to=root).json()["id"]
    r2 = _comment(w, "bob", doc_id, body="Three", reply_to=r1).json()
    assert r2["reply_to"] == root
    order = [(c["body"], c["reply_to"]) for c in
             _client(w, "ada").get(f"/api/document/{doc_id}/comments").json()["comments"]]
    assert order == [("One", None), ("Two", root), ("Three", root)]


def test_a_comment_is_heard_once_by_each_who_should_hear_it(world):
    w = world
    doc_id = _doc(w, title="Plan")
    _share(w, doc_id, name="bob", role="commenter")
    _share(w, doc_id, name="carol", role="viewer")
    _clear(w)
    root = _comment(w, "bob", doc_id, body="Over to @carol and @dave").json()["id"]
    # Carol can open it and is told; Dave cannot and is not; Ada owns it.
    assert _inbox(w, "carol") == ["bob mentioned you on Plan"]
    assert _inbox(w, "dave") == []
    assert _inbox(w, "ada") == ["bob commented on your document Plan"]
    assert _inbox(w, "bob") == []
    _clear(w)
    _comment(w, "ada", doc_id, body="Done.", reply_to=root)
    assert _inbox(w, "bob") == ["ada replied to your comment on Plan"]
    assert _inbox(w, "ada") == []


def test_someone_who_can_no_longer_open_the_document_shows_grayed(world):
    w = world
    doc_id = _doc(w)
    rows = _share(w, doc_id, name="bob", role="commenter")["shares"]
    _comment(w, "bob", doc_id, body="Note")
    _client(w, "ada").delete(f"/api/document/{doc_id}/shares/{rows[0]['id']}")
    seen = _client(w, "ada").get(f"/api/document/{doc_id}/comments").json()["comments"]
    assert seen[0]["author"] == "bob" and seen[0]["author_left"] is True
    assert seen[0]["body"] == "Note"


# ── saving together ─────────────────────────────────────────────────────────

def test_a_save_over_changed_words_is_a_409_with_the_document_as_it_stands(world):
    w = world
    doc_id = _doc(w, content="Opened.")
    _share(w, doc_id, name="bob", role="editor")
    ok = _client(w, "ada").put(f"/api/document/{doc_id}", json={"content": "Ada's.", "base": "Opened."})
    assert ok.status_code == 200, ok.text
    late = _client(w, "bob").put(f"/api/document/{doc_id}", json={"content": "Bob's.", "base": "Opened."})
    assert late.status_code == 409
    detail = late.json()["detail"]
    assert detail["error"] == "document_changed"
    assert detail["document"]["current_content"] == "Ada's."
    # Saved from the words now there, it goes through.
    ok = _client(w, "bob").put(f"/api/document/{doc_id}", json={"content": "Bob's.", "base": "Ada's."})
    assert ok.status_code == 200, ok.text


def test_two_peoples_autosaves_stay_two_versions_each_with_its_author(world):
    w = world
    doc_id = _doc(w, content="v0")
    _share(w, doc_id, name="bob", role="editor")
    _client(w, "ada").put(f"/api/document/{doc_id}", json={"content": "ada 1"})
    _client(w, "bob").put(f"/api/document/{doc_id}", json={"content": "bob 1"})
    _client(w, "bob").put(f"/api/document/{doc_id}", json={"content": "bob 2"})
    db = w.db()
    try:
        rows = (db.query(w.cdb.DocumentVersion).filter(w.cdb.DocumentVersion.document_id == doc_id)
                .order_by(w.cdb.DocumentVersion.version_number).all())
        authors = [r.author_id for r in rows if r.author_id]
    finally:
        db.close()
    assert authors == [w.id("ada"), w.id("bob")]


def test_an_editor_cannot_add_a_picture_to_a_shared_document(world):
    w = world
    doc_id = _doc(w, content="Words.")
    _share(w, doc_id, name="bob", role="editor")
    pic = "Words. ![x](/api/upload/0123456789abcdef0123456789abcdef.png)"
    from src import document_access as da
    assert da.new_uploads("Words.", pic) == ["0123456789abcdef0123456789abcdef.png"]
    res = _client(w, "bob").put(f"/api/document/{doc_id}", json={"content": pic})
    assert res.status_code == 403 and "added by its owner" in res.text


# ── research ────────────────────────────────────────────────────────────────

def test_a_research_report_is_read_by_whom_it_is_shared_with_and_changed_by_nobody_else(world):
    from src import research_access as ra
    w = world
    db = w.db()
    try:
        assert not ra.may_read(db, "bob", "run-1", "ada")
        ra.share(db, "ada", "run-1", "ada", "Solar panels", {"name": "bob"})
        db.commit()
        assert ra.may_read(db, "bob", "run-1", "ada")
        assert not ra.may_read(db, "carol", "run-1", "ada")
        assert [i["owner"] for i in ra.shared_with(db, "bob")] == ["ada"]
        with pytest.raises(ra.ResearchRefused) as no:
            ra.share(db, "bob", "run-1", "ada", "Solar panels", {"name": "carol"})
        assert no.value.status == 404
        ra.gone(db, "run-1", "ada", by="ada")
        db.commit()
        assert not ra.may_read(db, "bob", "run-1", "ada")
    finally:
        db.close()


# ── workflows ───────────────────────────────────────────────────────────────

def test_a_workflow_is_published_to_a_group_and_copied_as_its_members_own(world):
    from src import workflow_publish as wp
    from src.workflow_store import WorkflowRefused, create_from_document
    w = world
    gid = _ops(w, "bob")
    db = w.db()
    try:
        wf, _trigger, _notes = create_from_document(
            db, owner="ada", name="Weekly digest",
            graph={"v": 1, "nodes": [{"id": "set", "kind": "set", "label": "Remember the city",
                                      "config": {"fields": [{"name": "city", "value": "London"}]}}],
                   "edges": []},
            trigger_fields={"trigger_type": "webhook"}, origin="drafted")
        db.commit()
        wp.publish(db, "ada", wf, gid)
        db.commit()
        seen = wp.published_for(db, "bob")
        assert [(p["name"], p["owner"], p["group"]) for p in seen] == [("Weekly digest", "ada", "Ops")]
        assert wp.published_for(db, "carol") == []
        assert wp.published_for(db, "ada") == []
        with pytest.raises(WorkflowRefused):
            wp.take_copy(db, "carol", seen[0]["id"])
        copy = wp.take_copy(db, "bob", seen[0]["id"])
        db.commit()
        assert copy.wf.owner == "bob" and copy.wf.id != wf.id
        assert copy.trigger.status == "paused"
        # A group its owner is not in is refused.
        theirs = "g-somebody-elses"
        with pytest.raises(WorkflowRefused):
            wp.publish(db, "ada", wf, theirs)
        assert wp.gone(db, wf, by="ada") == 1
        db.commit()
        assert wp.published_for(db, "bob") == []
    finally:
        db.close()


# ── the database and the record ─────────────────────────────────────────────

def test_the_new_columns_arrive_on_an_old_database_and_an_erasure_keeps_the_words():
    from core import database as cdb
    from src import account_data
    src = (ROOT / "core" / "database.py").read_text()
    assert "_migrate_add_collab_document_columns" in src
    for col in ("author_id", "author", "reply_to"):
        assert re.search(rf"\b{col}\s*=\s*Column", src), col
    assert ("document_comments", "author") in {(t, c) for t, c, *_ in account_data.PERSON_REFERENCES}
    assert hasattr(cdb.DocumentComment, "reply_to")


# ── the screens ─────────────────────────────────────────────────────────────

def _js(name):
    return (ROOT / "static" / "js" / name).read_text()


def test_the_screens_call_each_route_and_say_what_they_are():
    dialog = _js("shareDialog.js")
    for words in ("Can view", "Can comment", "Can edit"):
        assert words in dialog
    doc = _js("document.js")
    assert "openShareDialog" in doc and "/api/document/${" in doc
    assert "doc-shared-badge" in doc and "Keep mine" in doc and "Show theirs" in doc
    assert "/shares" in doc and "base" in doc
    lib = _js("documentLibrary.js")
    assert "drawShared" in lib and "/shares" in lib
    shared = _js("sharedWithMe.js")
    assert "/api/documents/shared/with-me" in shared and "/api/research/shared/with-me" in shared
    api = (ROOT / "static" / "js" / "workbench" / "workflowApi.js").read_text()
    for call in ("listPublished", "copyPublished", "listPublications", "publishWorkflow", "unpublishWorkflow"):
        assert re.search(rf"\b{call}\(", api), call
    room = (ROOT / "static" / "js" / "workbench" / "workflowRoom.js").read_text()
    assert "Publish…" in room and "Use a copy" in room
    css = (ROOT / "static" / "style.css").read_text()
    for cls in (".share-dlg", ".doclib-shared-item", ".doc-shared-badge", ".md-comment-by",
                ".md-comment.is-reply", ".wf-published"):
        assert cls in css, cls
