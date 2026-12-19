# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2592`. Two models and a person write one document, and nobody's words are
lost.

The owner, 2026-12-19: *"LLM + LLM + Human coding all at once"* and *"This isnt
just limited to the IDE though too, but documents etc.. The whole process."*

Before this row a model's whole `update_document` replaced whatever had been
saved since its turn began (the person's autosave, another model's edit), and
the editor, on the model's save, overwrote the person's unsaved typing or put
it in a review that offered to throw it away. Now the turn keeps the text it
started from and merges its whole write onto what is there
(`code_claims.merge_onto`), the editor merges the typing onto the model's save
through `POST /api/document/{id}/merge`, and each version names the model that
wrote it, per run, not whichever model the process last ran.

Driven through the real tools, the real route and a real SQLite file.
"""
import asyncio
import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
import routes.document.document_routes as droutes  # noqa: E402
import src.database as sdb  # noqa: E402
from core.database import Document, DocumentVersion  # noqa: E402
from src.agent_tools import document_tools as dt  # noqa: E402
from src import phone_a_friend as paf  # noqa: E402
from tests.helpers.js_source import js_function

OWNER = "alice"
ROOT = Path(__file__).resolve().parents[1]
PLAN = "# Launch plan\n\nGoals\n- ship the beta\n\nRisks\n- none yet\n"


@pytest.fixture()
def world(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    engine = create_engine(f"sqlite:///{tmp_path / 'docs.db'}",
                           connect_args={"check_same_thread": False}, poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    for module in (cdb, sdb, droutes):
        monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(dt, "_document_updated", lambda doc, owner: None)
    db = factory()
    db.add(Document(id="plan", owner=OWNER, title="Launch plan", language="markdown",
                    current_content=PLAN, version_count=1, is_active=True))
    db.add(DocumentVersion(id="plan-v1", document_id="plan", version_number=1,
                           content=PLAN, summary="Initial version", source="user"))
    db.commit()
    db.close()
    return SimpleNamespace(factory=factory)


def _text(world):
    db = world.factory()
    try:
        return db.query(Document).filter(Document.id == "plan").first().current_content
    finally:
        db.close()


def _versions(world):
    db = world.factory()
    try:
        return [(v.version_number, v.summary) for v in db.query(DocumentVersion)
                .filter(DocumentVersion.document_id == "plan")
                .order_by(DocumentVersion.version_number)]
    finally:
        db.close()


def _save(world, text):
    """Someone else saved: the person's autosave, or another model's edit."""
    db = world.factory()
    db.query(Document).filter(Document.id == "plan").update({"current_content": text})
    db.commit()
    db.close()


async def _as_a_run(model, fn):
    """`fn` inside one model's run: its turn's document and its own name."""
    holder = dt.new_turn_document("plan")
    holder.known["plan"] = _text_cache["start"]
    dt.bind_turn_document(holder)
    paf.bind_friend_context(paf.FriendContext(owner=OWNER, student_model=model))
    try:
        return await fn()
    finally:
        dt.bind_turn_document(None)
        paf.bind_friend_context(None)


_text_cache = {"start": PLAN}


def test_a_whole_update_from_a_turn_keeps_what_was_saved_meanwhile(world):
    mine = PLAN.replace("- ship the beta", "- ship the beta\n- write the docs")

    async def go():
        _save(world, PLAN.replace("- none yet", "- the payment provider is late"))
        return await dt.UpdateDocumentTool().execute(mine, {"owner": OWNER})

    out = asyncio.run(_as_a_run("gemma-27b", go))
    assert out.get("merged") is True and "merged with their changes" in out["note"]
    now = _text(world)
    assert "- the payment provider is late" in now, "what was saved meanwhile stays"
    assert "- write the docs" in now, "the model's change lands"
    assert _versions(world)[-1] == (2, "Updated by gemma-27b (merged with changes saved meanwhile)")


def test_nothing_saved_meanwhile_is_a_plain_update(world):
    mine = PLAN.replace("Risks", "Open risks")
    out = asyncio.run(_as_a_run("gemma-27b", lambda: dt.UpdateDocumentTool().execute(
        mine, {"owner": OWNER})))
    assert "merged" not in out
    assert _text(world) == mine.strip()
    assert _versions(world)[-1] == (2, "Updated by gemma-27b")


def test_two_models_each_name_their_own_version(world):
    async def first():
        return await dt.EditDocumentTool().execute(
            "<<<FIND>>>\n- none yet\n<<<REPLACE>>>\n- vendor delay\n<<<END>>>", {"owner": OWNER})

    async def second():
        return await dt.EditDocumentTool().execute(
            "<<<FIND>>>\n- ship the beta\n<<<REPLACE>>>\n- ship the beta in May\n<<<END>>>",
            {"owner": OWNER})

    dt.set_active_model("whoever-ran-last")
    try:
        asyncio.run(_as_a_run("gemma-27b", first))
        asyncio.run(_as_a_run("frontier-large", second))
    finally:
        dt.set_active_model(None)
    summaries = [s for _n, s in _versions(world)]
    assert summaries[1].startswith("Edited by gemma-27b")
    assert summaries[2].startswith("Edited by frontier-large")
    now = _text(world)
    assert "- vendor delay" in now and "- ship the beta in May" in now


# ── the editor's merge ───────────────────────────────────────────────────────

def _endpoint(method, path):
    router = droutes.setup_document_routes(MagicMock(), None)
    for r in router.routes:
        if getattr(r, "path", None) == path and method in getattr(r, "methods", set()):
            return r.endpoint
    raise RuntimeError(f"{method} {path} not found")


class _Req:
    def __init__(self, body, user=OWNER):
        self._body = body
        self.state = SimpleNamespace(current_user=user)

    async def json(self):
        return self._body


def test_the_editor_merges_the_typing_onto_what_the_model_saved(world):
    merge = _endpoint("POST", "/api/document/{doc_id}/merge")
    typed = PLAN.replace("Goals", "Goals for Q3")
    saved = PLAN.replace("- none yet", "- vendor delay")
    got = asyncio.run(merge("plan", _Req({"base": PLAN, "ours": typed, "theirs": saved})))
    assert got["text"] == PLAN.replace("Goals", "Goals for Q3").replace("- none yet", "- vendor delay")
    # Nothing was saved: the editor's own save is.
    assert _text(world) == PLAN


def test_the_merge_is_for_the_documents_owner_and_takes_three_texts(world):
    from fastapi import HTTPException
    merge = _endpoint("POST", "/api/document/{doc_id}/merge")
    with pytest.raises(HTTPException) as e:
        asyncio.run(merge("plan", _Req({"base": "a", "ours": "b"})))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        asyncio.run(merge("missing", _Req({"base": "a", "ours": "b", "theirs": "c"})))
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        asyncio.run(merge("plan", _Req({"base": "a", "ours": "b", "theirs": "c"}, user="mallory")))
    assert e.value.status_code in (403, 404)


node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _js_function(src, signature):
    """The whole function, signature and all: the shared extractor
    (`tests.helpers.js_source.js_function`, `B876`) gives the body, and the
    text from the signature up to that body is the head."""
    body = js_function(src, signature)
    start = src.index(signature)
    return src[start:src.index(body, start)] + body


@node
def test_the_merge_helper_merges_again_while_the_person_keeps_typing(tmp_path):
    src = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
    helper = _js_function(src, "async function _mergeTypingInto(")
    script = tmp_path / "merge.mjs"
    script.write_text(textwrap.dedent("""
        const API_BASE = '';
        let activeDocId = 'plan';
        const docs = new Map([['plan', { base: 'A', content: 'A' }]]);
        const ta = { value: 'A typed' };
        globalThis.document = { getElementById: () => ta };
        const sent = [];
        let calls = 0;
        globalThis.fetch = async (url, opts) => {
          const body = JSON.parse(opts.body);
          sent.push([url, body]);
          calls += 1;
          if (calls === 1) ta.value = 'A typed more';   // typing while the merge is asked
          return { ok: true, json: async () => ({ text: body.theirs + '|' + body.ours }) };
        };
        const applied = [];
        function handleDocUpdate(d) { applied.push(d); ta.value = d.content; }
        const saved = [];
        async function saveDocument(o) { saved.push(o); return true; }
        const uiModule = { showToast() {} };
        %HELPER%
        await _mergeTypingInto('plan', 'A', 'A model', { doc_id: 'plan', content: 'A model' });
        console.log(JSON.stringify({ sent, applied, saved, base: docs.get('plan').base }));
    """).replace("%HELPER%", helper), encoding="utf-8")
    out = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert [b["ours"] for _u, b in got["sent"]] == ["A typed", "A typed more"]
    assert got["sent"][0][0] == "/api/document/plan/merge"
    assert got["applied"] == [{"doc_id": "plan", "content": "A model|A typed more",
                               "_typingMerged": True}]
    assert got["saved"] == [{"silent": True}], "the typing is saved on top of the model's text"
    assert got["base"] == "A model", "the server holds the model's text"


def test_handle_doc_update_routes_unsaved_typing_to_the_merge():
    src = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
    body = _js_function(src, "export function handleDocUpdate(data)")
    guard = body.index("_mergeTypingInto(docId, openDoc.base, newContent, data);")
    # Asked before the update touches the map or the editor, and a merged
    # update is not offered back as a review of the model's changes.
    assert guard < body.index("doc.content = newContent;")
    assert "const isEdit = !data._typingMerged" in body
