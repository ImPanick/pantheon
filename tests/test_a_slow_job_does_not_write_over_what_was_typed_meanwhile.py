# SPDX-License-Identifier: AGPL-3.0-or-later
"""Words saved while the server was busy with the same document or note stay.

Reading a PDF's text can take a minute, and the text is typed in meanwhile: the
reading then writes nothing and answers with the document as it is. A second
reply draft and a note put back each start from what is stored when they write,
so what was saved a moment before is kept as a version."""
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event

from tests.helpers.signed_in import as_person
from tests.test_documents_research_and_workflows_are_shared import (  # noqa: F401
    _client, _doc, world,
)

PDF = '<!-- pdf_source upload_id="' + "a" * 32 + '.pdf" -->\n\n# Plan\n\n'
MAIL = "To: bo@example.com\nSubject: Re: Hi\nX-Source-UID: 7\nX-Source-Folder: INBOX\n\n---\n\n"


@pytest.fixture
def pdf(world, monkeypatch):  # noqa: F811
    """A document made from a PDF, and a reading of it that does `during` first."""
    import routes.document.document_routes as routes
    import src.document_processor as processor
    during = []
    monkeypatch.setattr(routes, "_resolve_user_upload_path", lambda *a, **kw: "/tmp/plan.pdf")
    monkeypatch.setattr(routes, "_assert_pdf_marker_upload_owned", lambda *a, **kw: None)

    def read(path, owner=None):
        [job() for job in during]
        return "The text in the PDF."
    monkeypatch.setattr(processor, "_process_pdf", read)

    class Uploads:
        def __getattr__(self, name):
            return lambda *a, **kw: {"id": "a"}
    app = FastAPI()
    app.include_router(routes.setup_document_routes(None, Uploads()))
    client = TestClient(as_person(app, "ada", auth_manager=world.am))
    return client, _doc(world, content=PDF + "Old."), during


def _versions(world, doc_id):  # noqa: F811
    db = world.db()
    try:
        return sorted(v.version_number for v in db.query(world.cdb.DocumentVersion)
                      .filter_by(document_id=doc_id))
    finally:
        db.close()


def test_a_pdfs_text_does_not_replace_what_was_typed_while_it_was_read(world, pdf):  # noqa: F811
    client, doc, during = pdf
    typed = PDF + "What Ada typed."

    def save():
        saved = client.put(f"/api/document/{doc}", json={"content": typed})
        assert saved.status_code == 200, saved.text
    during.append(save)
    got = client.post(f"/api/document/{doc}/extract-pdf-text").json()
    assert got["extracted"] is False and got["document"]["current_content"] == typed
    assert client.get(f"/api/document/{doc}").json()["current_content"] == typed
    during.clear()
    assert client.post(f"/api/document/{doc}/extract-pdf-text").json()["extracted"] is True
    assert client.get(f"/api/document/{doc}").json()["current_content"] == PDF + "The text in the PDF.\n"


def _first_after_it_is_read(model, change):
    """`change` is saved by someone else right after the request read the row."""
    came = []

    def loaded(row, _context):
        if not came:
            came.append(row.id)
            change()
    event.listen(model, "load", loaded)
    return came, lambda: event.remove(model, "load", loaded)


def test_a_second_draft_of_one_reply_follows_the_save_before_it(world):  # noqa: F811
    cdb, client = world.cdb, _client(world, "ada")
    db = world.db()
    db.add(cdb.Session(id="s1", name="Mail", owner="ada", endpoint_url="", model=""))
    db.commit()
    first = client.post("/api/document", json={"session_id": "s1", "title": "Re: Hi", "language": "email",
                                               "content": MAIL + "Hello."}).json()
    doc = first["id"]

    def they_save():
        other = world.db()
        other.query(cdb.Document).filter_by(id=doc).update(
            {"current_content": MAIL + "Hello Bo.", "version_count": 2})
        other.add(cdb.DocumentVersion(id=str(uuid.uuid4()), document_id=doc, version_number=2,
                                      content=MAIL + "Hello Bo.", source="user"))
        other.commit()
        other.close()
    came, stop = _first_after_it_is_read(cdb.Document, they_save)
    try:
        got = client.post("/api/document", json={"session_id": "s1", "title": "Re: Hi", "language": "email",
                                                 "content": MAIL + "Dear Bo."})
    finally:
        stop()
    assert came and got.status_code == 200, got.text
    assert got.json()["id"] == doc and "Dear Bo." in got.json()["current_content"]
    assert _versions(world, doc) == [1, 2, 3]


def test_a_note_put_back_keeps_the_words_saved_just_before(world, monkeypatch):  # noqa: F811
    import routes.note.note_routes as routes
    monkeypatch.setattr(routes, "SessionLocal", world.db)
    app = FastAPI()
    app.include_router(routes.setup_note_routes())
    client = TestClient(as_person(app, "ada", auth_manager=world.am))
    note = client.post("/api/notes", json={"title": "List", "content": "milk"}).json()["id"]
    client.put(f"/api/notes/{note}", json={"content": "eggs"})
    version = client.get(f"/api/notes/{note}/versions").json()["versions"][0]["id"]

    def they_save():
        other = world.db()
        other.query(world.cdb.Note).filter_by(id=note).update({"content": "eggs, bread"})
        other.commit()
        other.close()
    came, stop = _first_after_it_is_read(world.cdb.Note, they_save)
    try:
        assert client.post(f"/api/notes/{note}/versions/{version}/restore").status_code == 200
    finally:
        stop()
    kept = [v["content"] for v in client.get(f"/api/notes/{note}/versions").json()["versions"]]
    assert came and "eggs, bread" in kept
    assert client.get(f"/api/notes/{note}").json()["content"] == "milk"
