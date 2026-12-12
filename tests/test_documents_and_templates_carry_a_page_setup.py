# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2558`. A document and a template carry a page setup.

Team collaboration plan, phase 6b, first part (the owner, 2026-12-11: *"A
user (or group) should be able to create templates as well for themselves or
their group, or organization to use as a whole… Be it invoice templates,
letterheads etc.."*). A letterhead needs a header and footer, a different
first page, the paper, margins and page numbers. Before this, *Export as
Word* took the paper from the locale and wrote no header, footer or number,
and *Print as PDF* printed every page at a fixed 14 mm margin. What holds:

* a layout is checked before it is kept (paper, which way round, margins in
  range, a header of bounded length), and a stored layout a later version
  cannot read is no layout rather than a document that will not open;
* a document is created with a layout, and its owner or an editor changes
  it; a viewer cannot, a stranger is told "not found", and an editor cannot
  add a picture to a shared document's header, as in its text;
* a template keeps the layout it was saved with; a field in its header or
  footer is asked for and filled like one in the text, and its default comes
  through from wherever it was given;
* *Export as Word* writes the paper, orientation, margins, header, footer,
  a different first page and page numbers into the `.docx` (run against the
  real vendored `docx` library), and without a layout writes what it did;
* *Print as PDF* prints the same as `@page` rules, and nothing in a header can
  end the `<style>` it is printed in;
* the editor offers Page setup to whoever may change it, and saving a
  document as a template, or opening one, carries the layout along;
* an old database gains the columns.
"""
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import page_layout
from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
LOGO = "/api/upload/0123456789abcdef0123456789abcdef.png"


# ── the layout itself ───────────────────────────────────────────────────────

def test_a_layout_is_checked_and_filled_in():
    assert page_layout.clean(None) is None and page_layout.clean({}) is None
    got = page_layout.clean({"size": "A4", "header": "Acme\r\n", "first_header": "Only when different"})
    assert got["size"] == "a4" and got["orientation"] == "portrait"
    assert got["margins"] == {"top": 25, "right": 25, "bottom": 25, "left": 25}
    assert got["header"] == "Acme" and got["first_header"] == ""   # not a different first page
    assert got["page_numbers"] == "none" and got["number_at"] == "footer-center"
    for bad, words in (({"size": "tabloid"}, "paper"), ({"margins": {"top": 2}}, "top margin"),
                       ({"margins": {"left": "wide"}}, "millimetres"), ({"header": "x" * 2001}, "2000"),
                       ({"orientation": "sideways"}, "round"), ({"header": 5}, "text"), ("not json", "read")):
        with pytest.raises(page_layout.LayoutError, match=words):
            page_layout.clean(bad)
    # A row a later version cannot read opens as no layout.
    assert page_layout.loads('{"size": "tabloid"}') is None and page_layout.loads("{") is None
    kept = page_layout.dumps(got)
    assert page_layout.loads(kept) == got


def test_the_header_and_footer_are_read_as_words_and_filled_in():
    layout = page_layout.clean({"header": "{{Client}}", "footer": "Page by {{Me}}", "different_first": True,
                                "first_header": "Dear {{Client}}"})
    assert page_layout.regions(layout) == ["{{Client}}", "Page by {{Me}}", "Dear {{Client}}"]
    filled = page_layout.map_regions(layout, lambda t: t.replace("{{Client}}", "Acme"))
    assert filled["header"] == "Acme" and filled["first_header"] == "Dear Acme" and layout["header"] == "{{Client}}"
    assert page_layout.map_regions(None, str.upper) is None and page_layout.regions(None) == []


# ── a document's layout ─────────────────────────────────────────────────────

@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.document.document_comment_routes as croutes
    import routes.document.document_routes as droutes
    import routes.document.document_template_routes as troutes
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    for mod in (cdb, droutes, croutes, troutes):
        monkeypatch.setattr(mod, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    yield SimpleNamespace(db=SessionLocal, am=manager, cdb=cdb)
    engine.dispose()


def _client(w, who):
    import routes.document.document_routes as droutes
    app = FastAPI()
    app.include_router(droutes.setup_document_routes(None, None))
    return TestClient(as_person(app, who, auth_manager=w.am))


def _made(w, layout=None, who="ada"):
    res = _client(w, who).post("/api/document", json={"title": "Letter", "content": "Body.", "layout": layout})
    assert res.status_code == 200, res.text
    return res.json()


def test_a_document_is_made_with_a_layout_and_its_owner_changes_it(world):
    w = world
    plain = _made(w)
    assert plain["layout"] is None
    doc = _made(w, {"size": "legal", "header": f"![Logo]({LOGO}) Acme", "page_numbers": "n_of_m"})
    assert doc["layout"]["size"] == "legal" and doc["layout"]["page_numbers"] == "n_of_m"
    ada = _client(w, "ada")
    assert ada.get(f"/api/document/{doc['id']}").json()["layout"]["header"].endswith("Acme")
    res = ada.put(f"/api/document/{doc['id']}/layout", json={"layout": {"orientation": "landscape"}})
    assert res.status_code == 200, res.text
    assert res.json()["layout"]["orientation"] == "landscape" and res.json()["layout"]["header"] == ""
    bad = ada.put(f"/api/document/{doc['id']}/layout", json={"layout": {"margins": {"top": 90}}})
    assert bad.status_code == 400 and "between 5 and 60" in bad.text
    assert _client(w, "ada").post("/api/document", json={"title": "x", "content": "y",
                                                         "layout": {"size": "b5"}}).status_code == 400
    # Back to the defaults.
    assert ada.put(f"/api/document/{doc['id']}/layout", json={"layout": None}).json()["layout"] is None


def test_an_editor_sets_the_page_but_a_viewer_and_a_stranger_cannot(world):
    w = world
    doc = _made(w, {"header": f"![Logo]({LOGO})"})
    ada = _client(w, "ada")
    for name, role in (("bob", "editor"), ("carol", "viewer")):
        assert ada.post(f"/api/document/{doc['id']}/shares", json={"name": name, "role": role}).status_code == 200
    url = f"/api/document/{doc['id']}/layout"
    keeps_logo = {"header": f"![Logo]({LOGO}) Acme", "page_numbers": "n"}
    assert _client(w, "bob").put(url, json={"layout": keeps_logo}).status_code == 200
    assert _client(w, "carol").put(url, json={"layout": keeps_logo}).status_code == 403
    assert _client(w, "dave").put(url, json={"layout": keeps_logo}).status_code == 404
    other = "/api/upload/fedcba9876543210fedcba9876543210.png"
    res = _client(w, "bob").put(url, json={"layout": {"footer": f"![x]({other})", "header": f"![Logo]({LOGO})"}})
    assert res.status_code == 403 and "ada" in res.text
    assert ada.get(f"/api/document/{doc['id']}").json()["layout"]["page_numbers"] == "n"


# ── a template's layout ─────────────────────────────────────────────────────

def _tpl_client(w, who="ada"):
    from routes.document.document_template_routes import register_document_template_routes
    from fastapi import APIRouter
    router = APIRouter()
    register_document_template_routes(router)
    app = FastAPI()
    app.include_router(router)
    return TestClient(as_person(app, who, auth_manager=w.am))


def test_a_template_keeps_its_page_and_fills_its_header(world):
    w = world
    c = _tpl_client(w)
    layout = {"size": "a4", "header": "**{{Company|Acme Ltd}}**", "footer": "Invoice for {{Client}}",
              "different_first": True, "first_header": "{{Company}} · {{Address}}", "page_numbers": "n_of_m"}
    saved = c.post("/api/document-templates", json={"name": "Invoice", "content": "Dear {{Client}},",
                                                   "layout": layout})
    assert saved.status_code == 200, saved.text
    names = [f["name"] for f in saved.json()["fields"]]
    assert names[0] == "Client" and {"Company", "Address"} <= set(names)
    assert saved.json()["layout"]["page_numbers"] == "n_of_m"
    tid = saved.json()["id"]
    assert c.get(f"/api/document-templates/{tid}").json()["layout"]["first_header"].startswith("{{Company}}")
    made = c.post(f"/api/document-templates/{tid}/fill", json={"values": {"Client": "Globex", "Address": "1 Main St"}})
    assert made.status_code == 200, made.text
    got = made.json()
    assert got["content"] == "Dear Globex,"
    assert got["layout"]["header"] == "**Acme Ltd**" and got["layout"]["footer"] == "Invoice for Globex"
    # The default given in the header reaches the first page's header too.
    assert got["layout"]["first_header"] == "Acme Ltd · 1 Main St"
    # The copy is a document like any other, page and all.
    doc = _client(w, "ada").post("/api/document", json={"title": got["title"], "content": got["content"],
                                                         "layout": got["layout"]})
    assert doc.json()["layout"]["footer"] == "Invoice for Globex"
    bad = c.post("/api/document-templates", json={"name": "Bad", "content": "x", "layout": {"size": "b5"}})
    assert bad.status_code == 400


def test_a_template_without_a_page_fills_as_before(world):
    c = _tpl_client(world)
    tid = c.post("/api/document-templates", json={"name": "Note", "content": "Hi {{Name}}"}).json()["id"]
    got = c.post(f"/api/document-templates/{tid}/fill", json={"values": {"Name": "Bo"}}).json()
    assert got["content"] == "Hi Bo" and got["layout"] is None


def test_an_old_database_gains_the_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    import core.database as cdb
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE documents (id TEXT PRIMARY KEY, title TEXT)"))
        conn.execute(text("CREATE TABLE document_templates (id TEXT PRIMARY KEY, name TEXT)"))
    cdb._migrate_add_page_layout_columns(engine)
    cdb._migrate_add_page_layout_columns(engine)   # twice is harmless
    for table in ("documents", "document_templates"):
        assert "layout" in {c["name"] for c in inspect(engine).get_columns(table)}
    src = (ROOT / "core" / "database.py").read_text()
    assert src.index("_migrate_add_page_layout_columns()") > src.index("_migrate_add_collab_document_columns()")
    engine.dispose()


# ── on paper ────────────────────────────────────────────────────────────────

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _node(tmp_path, body):
    case = tmp_path / "case.mjs"
    case.write_text(
        "globalThis.self = globalThis; globalThis.window = globalThis;\n"
        "import { createRequire } from 'module';\n"
        "const require = createRequire(import.meta.url);\n"
        f"const docx = require({json.dumps(str(ROOT / 'static' / 'lib' / 'docx.umd.min.js'))});\n"
        "const fs = require('fs');\n"
        f"const md = await import({json.dumps((ROOT / 'static' / 'js' / 'mdDocx.js').as_uri())});\n"
        f"const pl = (await import({json.dumps((ROOT / 'static' / 'js' / 'pageLayout.js').as_uri())})).default;\n"
        + body)
    proc = subprocess.run(["node", str(case)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _docx(tmp_path, layout, code=""):
    out = tmp_path / "out.docx"
    _node(tmp_path, (
        f"const doc = await md.buildDocument(docx, '# Title\\n\\nBody text.', "
        f"{{ locale: 'en-GB', code: {json.dumps(code)}, layout: {json.dumps(layout)} }});\n"
        f"fs.writeFileSync({json.dumps(str(out))}, await docx.Packer.toBuffer(doc));\n"))
    z = zipfile.ZipFile(out)
    parts = {n: z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("word/") and n.endswith(".xml")}
    return parts


@needs_node
def test_the_word_export_writes_the_page(tmp_path):
    layout = page_layout.clean({
        "size": "letter", "orientation": "landscape", "margins": {"top": 10, "right": 20, "bottom": 30, "left": 40},
        "header": "**Acme Ltd** · 1 Main St", "footer": "Thank you", "different_first": True,
        "first_header": "Letterhead", "page_numbers": "n_of_m", "number_at": "footer-right"})
    parts = _docx(tmp_path, layout)
    body = parts["word/document.xml"]
    assert re.search(r'<w:pgSz w:w="15840" w:h="12240" w:orient="landscape"/>', body)
    assert re.search(r'<w:pgMar w:top="567" w:right="1134" w:bottom="1701" w:left="2268"', body)
    assert "<w:titlePg/>" in body
    headers = " ".join(v for k, v in parts.items() if "header" in k)
    footers = [v for k, v in parts.items() if "footer" in k]
    assert "Acme Ltd" in headers and "1 Main St" in headers and "Letterhead" in headers
    numbered = [f for f in footers if "NUMPAGES" in f]
    assert len(numbered) == 1 and "Thank you" in numbered[0] and 'w:val="right"' in numbered[0]
    # The first page's footer carries no number.
    assert any("NUMPAGES" not in f and "PAGE" not in f for f in footers)


@needs_node
def test_without_a_layout_the_word_export_is_as_it_was(tmp_path):
    parts = _docx(tmp_path, None)
    body = parts["word/document.xml"]
    assert '<w:pgSz w:w="11906" w:h="16838"' in body and "<w:titlePg/>" not in body
    assert not [k for k in parts if "header" in k or "footer" in k]
    code = _docx(tmp_path, page_layout.clean({"size": "legal", "footer": "Listing"}), code="python")
    assert '<w:pgSz w:w="12240" w:h="20160"' in code["word/document.xml"]
    assert any("Listing" in v for k, v in code.items() if "footer" in k)


@needs_node
def test_print_as_pdf_prints_the_page_and_a_header_cannot_end_its_style(tmp_path):
    layout = page_layout.clean({
        "size": "a4", "orientation": "landscape", "margins": {"top": 20, "right": 15, "bottom": 20, "left": 15},
        "header": f"![Logo]({LOGO})\n**Acme** </style><script>x()</script>", "footer": "",
        "different_first": True, "first_header": "Dear \"you\"", "page_numbers": "n", "number_at": "header-right"})
    out = _node(tmp_path, f"console.log(pl.printCss({json.dumps(layout)}, {{ locale: 'en-US' }}));\n"
                          f"console.log(pl.printCss(null));\n"
                          f"console.log(pl.printCss({json.dumps(page_layout.clean({'footer': 'x'}))}, {{ locale: 'en-US' }}));\n")
    css, none, letter = out.strip().split("\n")
    assert "size:297mm 210mm" in css and "margin:20mm 15mm 20mm 15mm" in css
    assert f'url("{LOGO}")' in css and "Acme" in css
    assert "</style" not in css and "<script" not in css and "\\3C /style\\3E " in css
    assert "@top-right{content:counter(page)" in css
    first = css.split("@page :first", 1)[1]
    assert 'Dear \\"you\\"' in first and "counter(page)" not in first
    assert none == "@page{margin:14mm}"
    assert "size:215.9mm 279.4mm" in letter   # "your usual paper" in the United States


# ── the screens ─────────────────────────────────────────────────────────────

def test_the_editor_offers_page_setup_and_templates_carry_it():
    doc = (ROOT / "static" / "js" / "document.js").read_text()
    assert "openPageSetup" in doc and "Page setup\\u2026" in doc
    assert "/layout`" in doc and "method: 'PUT'" in doc
    assert "shared.role === 'editor'" in doc
    assert "pageLayout.printCss(layout" in doc and "layout: docs.get(activeDocId)?.layout" in doc
    assert "layout: doc.layout || null" in doc
    assert re.search(r"provenance: 'authored_here', layout(, template_id)? \}", doc)
    dialog = (ROOT / "static" / "js" / "pageSetupDialog.js").read_text()
    for words in ("Paper", "Orientation", "Margins (mm)", "Header", "Footer", "Different first page",
                  "Page numbers", "Use the defaults"):
        assert words in dialog
    tpl = (ROOT / "static" / "js" / "docTemplates.js").read_text()
    assert "replace, layout })" in tpl and "layout: full.layout" in tpl
    css = (ROOT / "static" / "style.css").read_text()
    assert ".page-dlg-input" in css and "var(--border-control, var(--border))" in css
