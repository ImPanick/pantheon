# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two people whose editors save the same document or note at the same moment:
one is saved and the other is told it changed, as when the saves are a second
apart. Two agents that edit different lines at once both keep their edit."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.signed_in import as_person
from tests.test_documents_research_and_workflows_are_shared import (  # noqa: F401
    _client, _doc, _share, world,
)


def _together(*jobs):
    out, start = [None] * len(jobs), threading.Barrier(len(jobs))

    def go(i):
        start.wait(10)
        out[i] = jobs[i]()
    threads = [threading.Thread(target=go, args=(i,), daemon=True) for i in range(len(jobs))]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    return out


def _slowly(monkeypatch, where, name):
    """The moment between the question and the write, long enough to meet in."""
    real = getattr(where, name)

    def slow(*a, **kw):
        got = real(*a, **kw)
        time.sleep(0.3)
        return got
    monkeypatch.setattr(where, name, slow)


def test_two_people_saving_one_document_at_once_do_not_overwrite_each_other(world, monkeypatch):  # noqa: F811
    from src import document_access
    doc = _doc(world, content="Start.")
    _share(world, doc, name="bob", role="editor")
    ada, bob = _client(world, "ada"), _client(world, "bob")
    _slowly(monkeypatch, document_access, "base_is_current")
    said = _together(
        lambda: ada.put(f"/api/document/{doc}", json={"content": "Start. Ada.", "base": "Start."}),
        lambda: bob.put(f"/api/document/{doc}", json={"content": "Start. Bob.", "base": "Start."}))
    assert sorted(r.status_code for r in said) == [200, 409], [r.text for r in said]
    won = next(r for r in said if r.status_code == 200).json()["current_content"]
    told = next(r for r in said if r.status_code == 409).json()["detail"]["document"]
    assert told["current_content"] == won == ada.get(f"/api/document/{doc}").json()["current_content"]


@pytest.fixture
def notes(world, monkeypatch):  # noqa: F811
    import routes.note.note_routes as nr
    monkeypatch.setattr(nr, "SessionLocal", world.db)

    def client(who):
        app = FastAPI()
        app.include_router(nr.setup_note_routes())
        return TestClient(as_person(app, who, auth_manager=world.am))
    return client


def test_two_windows_saving_one_note_at_once_do_not_overwrite_each_other(notes, monkeypatch):
    import routes.note.note_routes as nr
    one, two = notes("ada"), notes("ada")
    note = one.post("/api/notes", json={"title": "List", "content": "milk"}).json()
    base = {"title": "List", "content": "milk"}
    _slowly(monkeypatch, nr, "note_base_is_current")
    said = _together(
        lambda: one.put(f"/api/notes/{note['id']}", json={"content": "milk, eggs", "base": base}),
        lambda: two.put(f"/api/notes/{note['id']}", json={"content": "milk, bread", "base": base}))
    assert sorted(r.status_code for r in said) == [200, 409], [r.text for r in said]
    won = next(r for r in said if r.status_code == 200).json()["content"]
    assert one.get(f"/api/notes/{note['id']}").json()["content"] == won


def test_two_agents_editing_different_lines_at_once_both_keep_their_edit(world, monkeypatch):  # noqa: F811
    import src.database as sdb
    from src.agent_tools import document_tools as dt
    monkeypatch.setattr(sdb, "SessionLocal", world.db)
    monkeypatch.setattr(dt, "_document_updated", lambda doc, owner: None)
    doc = _doc(world, content="one\ntwo\nthree\n")
    _slowly(monkeypatch, dt, "_missing_document_upload")

    def edit(find, replace):
        async def go():
            dt.bind_turn_document(dt.new_turn_document(doc))
            return await dt.EditDocumentTool().execute(
                f"<<<FIND>>>\n{find}\n<<<REPLACE>>>\n{replace}\n<<<END>>>", {"owner": "ada"})
        return asyncio.run(go())
    said = _together(lambda: edit("one", "ONE"), lambda: edit("three", "THREE"))
    assert all(s.get("applied") == 1 for s in said), said
    assert _client(world, "ada").get(f"/api/document/{doc}").json()["current_content"] == "ONE\ntwo\nTHREE\n"
