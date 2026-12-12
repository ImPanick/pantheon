# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2485` — document templates: write a document once, start others from it
(`src/document_templates.py`, `routes/document/document_template_routes.py`,
`static/js/docTemplates.js`, and the editor's More menu and slash menu).

What is pinned, and why each is a defect if it breaks:

  * a field is `{{Name}}` or `{{Name|default}}`; the same name twice (any
    case, any spacing) is asked once and filled everywhere, so a client's
    name typed once lands in every place it appears;
  * a blank answer takes the field's default, and `{{today}}` takes the
    writer's own date and is never asked for;
  * a `{{ }}` inside a fenced code block is code (Jinja, Handlebars) and is
    left exactly as written;
  * the new document's title is the Title field's answer, else the
    template's name filled the same way;
  * an empty template, a blank or overlong name, and too many fields are
    refused in words a writer reads;
  * every route asks who may use the template (`src/template_access.py`,
    `B2559`), a taken name answers 409 unless the writer chose to replace it, and filling a template stores nothing but
    its use count: the editor stores the new document through the one door
    a new document comes in by;
  * the editor offers Save as template and New from template, and `/field`
    puts a field at the cursor with its name selected to type over.
"""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "routes/document/document_template_routes.py").read_text(encoding="utf-8")
DOC_ROUTES = (ROOT / "routes/document/document_routes.py").read_text(encoding="utf-8")
DB = (ROOT / "core/database.py").read_text(encoding="utf-8")
DOC_JS = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
TPL_JS = (ROOT / "static/js/docTemplates.js").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_spec = importlib.util.spec_from_file_location("document_templates", ROOT / "src/document_templates.py")
dt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dt)


def _fn(src: str, name: str) -> str:
    start = src.index(f"def {name}(")
    nxt = src.find("\ndef ", start + 10)
    return src[start: nxt if nxt != -1 else len(src)]


def test_the_same_field_is_asked_once_and_filled_everywhere():
    text = "Dear {{Client name}},\n\nThank you, {{ client   NAME }}. Due {{Due date|in 30 days}}."
    fields = dt.fields_in(text)
    assert [f["name"] for f in fields] == ["Client name", "Due date"]
    assert fields[1]["default"] == "in 30 days"
    out = dt.fill(text, {"client name": "Ada"})
    assert out == "Dear Ada,\n\nThank you, Ada. Due in 30 days."


def test_a_later_default_fills_a_field_that_first_had_none():
    fields = dt.fields_in("{{Rate}} then {{Rate|$90}}")
    assert [{k: f[k] for k in ("name", "default", "built_in", "type")} for f in fields] == \
        [{"name": "Rate", "default": "$90", "built_in": False, "type": "text"}]   # `B2560`: and its type
    assert dt.fill("{{Rate}} then {{Rate|$90}}", {}) == "$90 then $90"


def test_today_is_the_writers_date_and_never_asked():
    fields = dt.fields_in("Written {{today}} for {{Name}}")
    assert [f["built_in"] for f in fields] == [True, False]
    assert dt.fill("Written {{today}}", {}, today="December 9, 2026") == "Written December 9, 2026"
    # A writer who does type a date gets theirs.
    assert dt.fill("Written {{today}}", {"today": "tomorrow"}, today="December 9, 2026") == "Written tomorrow"


def test_braces_in_a_code_block_are_code():
    text = "Hi {{Name}}\n\n```jinja\n{{ user.name }}\n```\n\n~~~\n{{Name}}\n~~~\nBye {{Name}}"
    assert [f["name"] for f in dt.fields_in(text)] == ["Name"]
    out = dt.fill(text, {"Name": "Ada"})
    assert "{{ user.name }}" in out
    assert "~~~\n{{Name}}\n~~~" in out
    assert out.startswith("Hi Ada") and out.endswith("Bye Ada")
    # An unclosed fence runs to the end, as a renderer draws it.
    assert dt.fields_in("```\n{{x}}") == []


def test_text_that_only_looks_like_a_field_is_left_alone():
    text = "a {{}} b {{line\nbreak}} c {{{x}}} d"
    # `{{{x}}}` holds the field `{{x}}` inside one more pair of braces.
    assert dt.fill(text, {}) == "a {{}} b {{line\nbreak}} c {} d"
    assert [f["name"] for f in dt.fields_in(text)] == ["x"]


def test_the_title_is_the_title_field_else_the_name_filled():
    assert dt.title_for("Letter", "{{Title}}", {"title": "  To  Ada "}) == "To Ada"
    assert dt.title_for("Invoice for {{Client}}", "", {"Client": "Ada"}) == "Invoice for Ada"
    assert dt.title_for("Notes {{today}}", "", {}, today="Dec 9") == "Notes Dec 9"
    assert dt.title_for("{{x}}", "", {}) == "Untitled"


def test_what_cannot_be_kept_is_refused_in_plain_words():
    for bad in ("", "   ", None):
        with pytest.raises(dt.TemplateError, match="name"):
            dt.clean_name(bad)
    with pytest.raises(dt.TemplateError, match="80"):
        dt.clean_name("x" * 81)
    assert dt.clean_name("  Cover \n letter ") == "Cover letter"
    with pytest.raises(dt.TemplateError, match="no text"):
        dt.clean_content("  \n ")
    with pytest.raises(dt.TemplateError, match="60"):
        dt.clean_content(" ".join(f"{{{{f{i}}}}}" for i in range(61)))
    assert dt.clean_content(" ".join(f"{{{{f{i}}}}}" for i in range(60)))
    with pytest.raises(dt.TemplateError, match="too long"):
        dt.fill("{{a}}", {"a": "x" * (dt.MAX_VALUE + 1)})
    assert dt.same_name("Cover  letter", "cover letter")
    assert not dt.same_name("Cover letter", "Cover letters")


def test_templates_are_their_own_table_and_every_route_asks_who_may_use_it():
    assert 'class DocumentTemplate(TimestampMixin, Base)' in DB
    assert '__tablename__ = "document_templates"' in DB
    assert "ix_document_templates_owner_name" in DB
    # `B2559`: a template is its owner's, shared, a group's or everyone's;
    # every route that opens one asks `template_access.find` (not found to
    # anyone it does not reach), and the list is `template_access.visible`.
    for name in ("_get", "_change", "_delete", "_fill", "_publish", "_copy", "_own_personal"):
        assert "ta.find(db, auth, user, template_id" in _fn(ROUTES, name), name
    assert "ta.visible(db, auth, user)" in _fn(ROUTES, "_list")
    # Saving keeps the caller's own templates only (`B2551`: account id first).
    assert "_owned(DocumentTemplate, owner)" in _fn(ROUTES, "_save")
    # Reading goes through the reader check, every change through the writer's.
    assert ROUTES.count("_reader(request)") == 4
    assert ROUTES.count("_writer(request)") == 10
    assert "register_document_template_routes(router, upload_handler)" in DOC_ROUTES


def test_a_taken_name_asks_before_replacing():
    body = _fn(ROUTES, "_save")
    assert "if taken and not req.replace" in body
    assert "HTTPException(409" in body
    assert "dt.same_name(t.name, name)" in body
    # The editor asks, then saves again with `replace`.
    save = TPL_JS[TPL_JS.index("export async function saveAsTemplate"):TPL_JS.index("export function openTemplates")]
    assert "e.status !== 409" in save
    assert "styledConfirm" in save
    assert "post(true)" in save


def test_filling_stores_no_document_and_counts_the_use():
    body = _fn(ROUTES, "_fill")
    assert "db.add(" not in body
    assert "use_count" in body
    assert '"title": title, "content": content' in body
    # The editor stores the filled text through POST /api/document.
    opener = DOC_JS[DOC_JS.index("async function _openAsNewDocument"):DOC_JS.index("function _openTemplates")]
    assert "`${API_BASE}/api/document`" in opener
    assert "provenance: 'authored_here'" in opener
    assert "addDocToTabs(created" in opener and "switchToDoc(created.id)" in opener
    assert "today: todayText()" in TPL_JS


def test_the_editor_offers_both_and_the_slash_menu_inserts_a_field():
    menu = DOC_JS[DOC_JS.index("function showExportMenu"):DOC_JS.index("function _exportBodyHtml")]
    assert "fn: _saveAsTemplate" in menu
    assert "fn: _openTemplates" in menu
    assert "import docTemplates from './docTemplates.js'" in DOC_JS
    pick = DOC_JS[DOC_JS.index("function _slashPick"):DOC_JS.index("function _insertTemplateField")]
    assert "cmd.insert === 'field'" in pick
    ins = DOC_JS[DOC_JS.index("function _insertTemplateField"):DOC_JS.index("function _saveAsTemplate")]
    assert "_replaceRange(ta, at, at, '{{Field}}')" in ins
    assert "setSelectionRange(at + 2, at + 7)" in ins


@node
def test_slash_field_and_the_writers_date_under_node():
    script = (
        "const s = await import(process.argv[1]);"
        "const t = await import(process.argv[2]);"
        "const f = s.SLASH_COMMANDS.find(c => c.id === 'field');"
        "console.log(JSON.stringify({ insert: f && f.insert,"
        " found: s.filterSlash('field').map(c => c.id)[0],"
        " date: t.todayText(new Date(2026, 11, 9)),"
        " hasDay: /9/.test(t.todayText(new Date(2026, 11, 9))) }));"
    )
    out = subprocess.run(
        ["node", "--input-type=module", "-e", script,
         (ROOT / "static/js/mdSlash.js").as_uri(), (ROOT / "static/js/docTemplates.js").as_uri()],
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout
    got = json.loads(out)
    assert got["insert"] == "field"
    assert got["found"] == "field"
    assert got["hasDay"] and "2026" in got["date"]
