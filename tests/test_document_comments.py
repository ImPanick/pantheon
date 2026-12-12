# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2488` — comments on a document: a remark pinned to some words, kept
beside the document (`src/document_comments.py`,
`routes/document/document_comment_routes.py`, `static/js/mdComments.js`, and
the ribbon's and selection bar's Comments menu in `static/js/document.js`).

What is pinned, and why each is a defect if it breaks:

  * a comment needs words and a remark; an empty one, an overlong one and a
    position that is not a number are refused in words a writer reads, and a
    long selection or context is cut to what finding it again needs;
  * open comments come first, in the order their words come in the document;
  * a comment finds its words again after the text moves: the copy with the
    same words before it, then the nearest copy; and says when they are gone;
  * every comment is reached through the document check (`B2557`: its
    owner and the people it is shared with), reads go through the reader
    check and changes through the writer's;
  * comments go with their document: the foreign key cascades, and both
    wipes that clear a document's versions clear its comments;
  * comments never enter the document's text, so no export or template or
    assistant call sees them;
  * the ribbon and the selection bar open the Comments menu.
"""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "routes/document/document_comment_routes.py").read_text(encoding="utf-8")
DOC_ROUTES = (ROOT / "routes/document/document_routes.py").read_text(encoding="utf-8")
DB = (ROOT / "core/database.py").read_text(encoding="utf-8")
WIPE = (ROOT / "routes/admin_wipe/admin_wipe_routes.py").read_text(encoding="utf-8")
NOBODY = (ROOT / "src/nobody_mode.py").read_text(encoding="utf-8")
DOC_JS = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
RIBBON_JS = (ROOT / "static/js/mdRibbon.js").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_spec = importlib.util.spec_from_file_location("document_comments", ROOT / "src/document_comments.py")
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)


def _fn(src: str, name: str) -> str:
    start = src.index(f"def {name}(")
    nxt = src.find("\ndef ", start + 10)
    return src[start: nxt if nxt != -1 else len(src)]


class _Row:
    def __init__(self, position, resolved=False):
        self.position, self.resolved = position, resolved


def test_a_comment_needs_words_and_a_remark():
    assert dc.clean_body("  Check this date.  ") == "Check this date."
    with pytest.raises(dc.CommentError, match="Write the comment"):
        dc.clean_body("   ")
    with pytest.raises(dc.CommentError, match="too long"):
        dc.clean_body("x" * (dc.MAX_BODY + 1))
    with pytest.raises(dc.CommentError, match="Select the words"):
        dc.clean_anchor(" \n ", "", 0)
    with pytest.raises(dc.CommentError, match="not a number"):
        dc.clean_anchor("words", "", "here")


def test_a_long_selection_keeps_what_finding_it_needs():
    a = dc.clean_anchor("q" * (dc.MAX_QUOTE + 50), "p" * 10 + "END", -4)
    assert len(a["quote"]) == dc.MAX_QUOTE
    assert a["prefix"].endswith("END") and len(a["prefix"]) <= dc.MAX_PREFIX
    assert a["position"] == 0
    long_prefix = "x" * 100 + "the words just before"
    assert dc.clean_anchor("q", long_prefix, 3)["prefix"] == long_prefix[-dc.MAX_PREFIX:]


def test_open_comments_come_first_in_document_order():
    rows = [_Row(50, True), _Row(30), _Row(10, True), _Row(5)]
    assert [(r.position, r.resolved) for r in dc.ordered(rows)] == [(5, False), (30, False), (10, True), (50, True)]
    assert [r.position for r in dc.ordered(rows, include_resolved=False)] == [5, 30]


def test_every_comment_is_reached_through_the_document_check():
    """`B2557`: a document's comments are its owner's and the people it is
    shared with; `src/document_access.py` says who may do what."""
    assert "da.document_access(db, user, doc_id, at_least)" in _fn(ROUTES, "_run")
    assert '_run(user, doc_id, "viewer"' in _fn(ROUTES, "_list")
    assert '_run(user, doc_id, "commenter", work)' in _fn(ROUTES, "_create")
    for name in ("_update", "_delete"):
        assert '_run(user, doc_id, "viewer", work' in _fn(ROUTES, name), name
    for name in ("_shares", "_share", "_unshare"):
        assert '_run(user, doc_id, "owner"' in _fn(ROUTES, name), name
    assert ROUTES.count("_reader(request)") == 3
    assert ROUTES.count("_writer(request)") == 5
    assert "register_document_comment_routes(router)" in DOC_ROUTES
    # A failed save says so in words, and keeps the exception in the log.
    run = _fn(ROUTES, "_run")
    assert 'HTTPException(500, "That didn\'t save. Try again.")' in run
    assert "{e}" not in run.split("logger.warning")[0]


def test_comments_go_with_their_document():
    model = DB[DB.index("class DocumentComment("):DB.index("class DocumentPlan(")]
    assert '__tablename__ = "document_comments"' in model
    assert 'ForeignKey("documents.id", ondelete="CASCADE")' in model
    assert "db.query(DocumentComment).delete()" in WIPE
    assert WIPE.index("db.query(DocumentComment).delete()") < WIPE.index("db.query(Document).delete()")
    assert "DocumentComment.document_id.in_(doc_ids)" in NOBODY
    assert NOBODY.index("DocumentComment.document_id.in_(doc_ids)") < NOBODY.index(
        "db.query(Document).filter(Document.id.in_(doc_ids)).delete")


def test_the_ribbon_and_selection_bar_open_the_comments_menu():
    assert "{ dd: 'comments'," in RIBBON_JS and "comment: svg(" in RIBBON_JS
    assert "import mdComments from './mdComments.js';" in DOC_JS
    assert "if (kind === 'comments') _fillCommentsMenu(menu);" in DOC_JS
    assert "comments: []," in DOC_JS
    assert "note.dataset.dd = 'comments';" in DOC_JS
    menu = DOC_JS[DOC_JS.index("function _fillCommentsMenu("):DOC_JS.index("function _selectAndShow(")]
    # The menu reads and writes comments only through their own calls: the
    # document's text is never touched to keep one.
    assert "mdComments.commentsApi(API_BASE, docId)" in menu
    assert "_replaceRange" not in menu and "ta.value =" not in menu


SCRIPT = r"""
import C from './mdComments.js';
const out = {};
const doc = 'One cat sat. Two cat sat. Three cat sat.';
const second = doc.indexOf('cat', doc.indexOf('Two'));
const anchor = C.anchorOf(doc, second, second + 3);
out.anchor = anchor;
out.same = C.locate(doc, anchor);
const edited = 'Intro added here. ' + doc;
out.moved = C.locate(edited, anchor);
out.movedWord = edited.slice(out.moved.from, out.moved.to);
out.movedBefore = edited.slice(out.moved.from - 4, out.moved.from);
out.noPrefix = C.locate(edited, { quote: 'cat', prefix: 'nothing like it', position: second + 18 });
out.gone = C.locate('No animals now.', anchor);
out.empty = C.locate(doc, { quote: '' });
out.reversed = C.anchorOf('abcdef', 4, 1);
out.snippet = C.snippet('  a\n\nlong   line ' + 'x'.repeat(100), 20);
const calls = [];
const fake = (url, opts = {}) => {
  calls.push([url, opts.method || 'GET', opts.body ? JSON.parse(opts.body) : null]);
  return Promise.resolve({ ok: true, json: () => Promise.resolve({ comments: [{ id: 'c1' }] }) });
};
const api = C.commentsApi('/base', 'doc 1', fake);
out.list = await api.list();
await api.create(anchor, 'Check');
await api.update('c/1', { resolved: true });
await api.remove('c1');
out.calls = calls;
const bad = C.commentsApi('', 'd', () => Promise.resolve({ ok: false, status: 400, json: () => Promise.resolve({ detail: 'Write the comment first.' }) }));
out.error = await bad.create(anchor, '').then(() => null, (e) => e.message);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("comments")
    shutil.copy(ROOT / "static/js/mdComments.js", d / "mdComments.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    proc = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@node
def test_an_anchor_keeps_the_words_and_what_comes_before(result):
    a = result["anchor"]
    assert a["quote"] == "cat"
    assert a["prefix"].endswith("sat. Two ")
    assert result["same"] == {"from": a["position"], "to": a["position"] + 3, "moved": False}
    assert result["reversed"] == {"quote": "bcd", "prefix": "a", "position": 1}


@node
def test_a_comment_finds_its_words_after_the_text_moves(result):
    assert result["movedWord"] == "cat"
    assert result["movedBefore"] == "Two "
    assert result["moved"]["moved"] is True
    # With no copy behind the same words, the nearest copy wins.
    assert result["noPrefix"]["from"] == result["anchor"]["position"] + 18
    assert result["gone"] is None
    assert result["empty"] is None


@node
def test_the_list_line_is_one_short_line(result):
    assert result["snippet"] == "a long line xxxxxxx…"
    assert len(result["snippet"]) == 20


@node
def test_the_calls_reach_the_comment_routes(result):
    assert result["list"] == [{"id": "c1"}]
    calls = result["calls"]
    assert calls[0] == ["/base/api/document/doc%201/comments", "GET", None]
    assert calls[1][:2] == ["/base/api/document/doc%201/comments", "POST"]
    assert calls[1][2]["body"] == "Check" and calls[1][2]["quote"] == "cat"
    assert calls[2] == ["/base/api/document/doc%201/comments/c%2F1", "PATCH", {"resolved": True}]
    assert calls[3] == ["/base/api/document/doc%201/comments/c1", "DELETE", None]
    assert result["error"] == "Write the comment first."
