# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2560`. A template's fields say what they take, number themselves and
add up.

Team collaboration plan, phase 6b, third part (the owner, 2026-12-11: *"A
user (or group) should be able to create templates as well for themselves or
their group, or organization to use as a whole… Be it invoice templates,
letterheads etc.."*). What holds:

* a field can be a date, a number, money, one of a few choices, a person or
  a contact, and required; what is typed is checked and written as an
  invoice writes it;
* `{{seq:invoice}}` gives the next number of its scope's series (a person's,
  a group's or the install's), never the same one twice and never one back,
  each written down with who took it; a preview only looks at the next one,
  and a fill that is refused takes none;
* a table row of `Items.…` fields is a line item, repeated for each row the
  writer adds; `{{Items.Amount = …}}` works each row out and
  `{{Total = …}}` the totals, in decimal, rounded to the cent per row; a sum
  that names nothing in the template, or works itself out from itself, is
  refused when the template is saved, and an old template's `{{a=b}}` is
  still the plain field it was;
* `{{me.name}}` is the writer's own profile, `{{group.address}}` the brand
  kit's, a contact's address fills from the pick, and a signature line is a
  place to sign that nothing fills;
* erasing an account takes its own series, keeps the numbers it took in a
  group's, and its data export lists every number it took;
* the fill screen draws each kind of field, a line item's rows and the
  server's totals; the slash menu inserts an invoice number, line items and
  a signature line that the server reads.
"""
import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import document_templates as dt
from src import template_fields as tf
from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "static" / "js"

INVOICE = (
    "# Invoice {{seq:invoice|INV-YYYY-####}}\n\n"
    "Bill to {{contact: Client*}}  \n{{Client.address}}\n\n"
    "Due {{date: Due date}} · {{choice(Net 15, Net 30): Terms|Net 30}}\n\n"
    "| Item | Qty | Rate | Amount |\n|---|---|---|---|\n"
    "| {{Items.Description}} | {{number: Items.Qty}} | {{currency(USD): Items.Rate}} "
    "| {{Items.Amount = Items.Qty * Items.Rate}} |\n\n"
    "Subtotal {{Subtotal = sum(Items.Amount)}}  \n"
    "Tax {{Tax = Subtotal * Tax rate / 100}} at {{number: Tax rate|8}}%  \n"
    "**Total {{Total = Subtotal + Tax}}**\n\n"
    "{{signature: Received by}}\n\nFrom {{me.name}}, {{me.title}}, {{group.name}}\n"
)
ROWS = {"Items": [{"Items.Description": "Design", "Items.Qty": "3", "Items.Rate": "$1,250.50"},
                  {"Items.Description": "Hosting", "Items.Qty": "1", "Items.Rate": "0.10"},
                  {}]}


# ── what a field takes ──────────────────────────────────────────────────────

def test_each_kind_of_field_is_read_with_what_it_takes():
    fields = {f["name"]: f for f in dt.fields_in(INVOICE)}
    assert fields["Client"]["type"] == "contact" and fields["Client"]["required"]
    assert fields["Client.address"]["type"] == "text" and not fields["Client.address"]["rows"]
    assert fields["Due date"]["type"] == "date"
    assert fields["Terms"]["choices"] == ["Net 15", "Net 30"] and fields["Terms"]["default"] == "Net 30"
    assert fields["Items.Qty"]["rows"] == "items" and fields["Items.Rate"]["currency"] == "USD"
    for worked in ("Items.Amount", "Subtotal", "Tax", "Total"):
        assert fields[worked]["kind"] == "computed" and fields[worked]["built_in"], worked
        assert fields[worked]["type"] == "currency" and fields[worked]["currency"] == "USD", worked
    assert fields["seq:invoice"]["built_in"] and fields["seq:invoice"]["series"] == "invoice"
    for never_asked in ("Received by", "me.name", "me.title", "group.name"):
        assert fields[never_asked]["built_in"], never_asked
    asked = [f["name"] for f in dt.fields_in(INVOICE) if not f["built_in"]]
    assert asked == ["Client", "Client.address", "Due date", "Terms", "Items.Description",
                     "Items.Qty", "Items.Rate", "Tax rate"]


def test_an_invoice_fills_numbers_rows_and_totals():
    filled = dt.resolve([INVOICE], {"Client": "Acme", "Client.address": "1 Main St", "Due date": "2026-12-31"},
                        rows=ROWS, shown={"Due date": "December 31, 2026"}, numbers={"invoice": 42}, year=2026,
                        built={"me.name": "Ada Lovelace", "me.title": "Partner", "brand.name": "Ops Ltd"})
    out = dt.render(INVOICE, filled)
    assert out.startswith("# Invoice INV-2026-0042\n\nBill to Acme  \n1 Main St\n\nDue December 31, 2026 · Net 30")
    assert "| Design | 3 | $1,250.50 | $3,751.50 |\n| Hosting | 1 | $0.10 | $0.10 |\n\n" in out
    assert "Subtotal $3,751.60  \nTax $300.13 at 8%  \n**Total $4,051.73**" in out
    assert "Received by: ______________________________" in out
    assert out.endswith("From Ada Lovelace, Partner, Ops Ltd\n")
    assert filled.computed() == {"Subtotal": "$3,751.60", "Tax": "$300.13", "Total": "$4,051.73"}
    assert filled.row_values() == {"items": [{"Items.Amount": "$3,751.50"}, {"Items.Amount": "$0.10"}]}


def test_no_rows_leaves_the_table_its_heading():
    text = "a\n| X |\n|---|\n| {{Items.X}} |\nb {{N = sum(Items.X)}}"
    with pytest.raises(dt.TemplateError, match="number or currency"):
        dt.clean_content(text)
    text = "a\n| X |\n|---|\n| {{number: Items.X}} |\nb {{N = sum(Items.X)}}"
    assert dt.fill(text, {}, rows={"items": []}) == "a\n| X |\n|---|\nb 0"
    # With no rows sent, the one row takes the plain answers, as before line items.
    assert dt.fill(text, {"Items.X": "4"}) == "a\n| X |\n|---|\n| 4 |\nb 4"


def test_numbers_and_money_are_read_as_people_type_them():
    assert tf.read_number("$1,250.50", "Rate") == Decimal("1250.50")
    assert tf.read_number("12,5", "Qty") == Decimal("12.5")
    assert tf.read_number("1,234", "Qty") == Decimal("1234")
    assert tf.read_number("  ", "Qty") is None
    with pytest.raises(tf.FieldError, match="Qty takes a number"):
        tf.read_number("three", "Qty")
    assert dt.fill("{{currency(JPY): N}}", {"N": "1234.6"}) == "¥1,235"
    assert dt.fill("{{currency(CHF): N}}", {"N": "-3"}) == "-CHF 3.00"
    assert dt.fill("{{currency: N}}", {"N": "7"}) == "7.00"
    assert dt.fill("{{n = 0.1 + 0.2}}", {}) == "0.3"
    assert dt.fill("{{n = round(10 / 3, 1)}} {{m = max(2, 5%)}}", {}) == "3.3 2"


def test_a_typed_field_refuses_what_it_does_not_take():
    with pytest.raises(dt.TemplateError, match="Terms is one of: Net 15, Net 30"):
        dt.fill("{{choice(Net 15, Net 30): Terms}}", {"Terms": "Net 60"})
    assert dt.fill("{{choice(Net 15, Net 30): Terms}}", {"Terms": "net 15"}) == "Net 15"
    with pytest.raises(dt.TemplateError, match="Due takes a date"):
        dt.fill("{{date: Due}}", {"Due": "next week"})
    assert dt.fill("{{date: Due}}", {"Due": "2026-12-31"}) == "2026-12-31"
    with pytest.raises(dt.TemplateError, match="Fill in Client: it's required"):
        dt.fill("Dear {{Client*}}", {})
    assert dt.fill("Dear {{Client*|Sir}}", {}) == "Dear Sir"
    with pytest.raises(dt.TemplateError, match="divides by nothing"):
        dt.fill("{{number: N}} {{x = 1 / N}}", {})


def test_a_sum_that_cannot_work_is_refused_when_saved():
    for text, words in (
        ("{{Total = Foo + 1}}", "no number or currency field"),
        ("{{a = b}} {{b = a}}", "works itself out from itself"),
        ("{{choice(x): y}}", "at least two choices"),
        ("{{currency(EURO): x}}", "three letters"),
        ("{{currency(USD): a}} {{currency(EUR): b}}", "one currency"),
        ("| {{number: Items.Qty}} |\n{{Items.Qty}}", "put it in its table row"),
        ("| {{number: Items.Qty}} |\n{{x = Items.Qty}}", r"sum\(Items\.Qty\)"),
        ("{{number: n}} {{x = sum(n)}}", "line item's field"),
        ("{{date: d}} {{date(x): e}}", "nothing in brackets"),
    ):
        with pytest.raises(dt.TemplateError, match=words):
            dt.clean_content(text)
    # What was a field before sums and types stays the field it was.
    kept = {f["name"]: f for f in dt.fields_in("{{a=a}} {{x=y}} {{choice: z}} {{Note: soon}}")}
    assert {k: f["built_in"] for k, f in kept.items()} == {"a=a": False, "x=y": False, "choice: z": False,
                                                         "Note: soon": False}
    assert dt.fill("{{x=y}}", {"x=y": "hi"}) == "hi"


def test_a_contacts_parts_and_a_dotted_name_outside_a_table_are_plain_fields():
    text = "{{contact: Client}}\n| {{Client.email}} |\n{{Mr. Smith}}"
    fields = {f["name"]: f for f in dt.fields_in(text)}
    assert fields["Client.email"]["rows"] is None and fields["Mr. Smith"]["rows"] is None


def test_a_number_is_shaped_by_its_series():
    assert tf.numbered(42, "INV-YYYY-####", 2026) == "INV-2026-0042"
    assert tf.numbered(7, "Q-YY/", 2026) == "Q-26/7"
    assert tf.numbered(12345, "#-##", 2026) == "12345-##"
    assert tf.numbered(3, "", 2026) == "3"
    assert dt.series_in(["{{seq:Invoice}} {{seq: Quote Book|Q-#}} {{seq:invoice}}"]) == ["invoice", "quote-book"]


# ── the routes ──────────────────────────────────────────────────────────────

class Uploads:
    def validate_upload_id(self, upload_id):
        return False

    def reserve_upload(self, *a, **k):
        return None

    def _load_upload_index(self):
        return {}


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
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    ops = groups.create(manager, "ada", "Ops")["id"]
    groups.add_member(manager, "ada", ops, "bob", "manager")
    groups.add_member(manager, "ada", ops, "carol", "member")
    yield SimpleNamespace(db=SessionLocal, am=manager, cdb=cdb, ops=ops)
    engine.dispose()


def _client(w, who):
    import routes.document.document_routes as droutes
    app = FastAPI()
    app.include_router(droutes.setup_document_routes(None, Uploads()))
    return TestClient(as_person(app, who, auth_manager=w.am))


def _template(w, who, content, name="Invoice"):
    res = _client(w, who).post("/api/document-templates", json={"name": name, "content": content})
    assert res.status_code == 200, res.text
    return res.json()


def _numbers(w):
    db = w.db()
    try:
        return [(r.scope_key.split(":")[0], r.series, r.number, r.text)
                for r in db.query(w.cdb.TemplateNumber).order_by(w.cdb.TemplateNumber.taken_at,
                                                                 w.cdb.TemplateNumber.number).all()]
    finally:
        db.close()


def test_each_copy_takes_the_next_number_and_a_preview_takes_none(world):
    w = world
    t = _template(w, "bob", "Invoice {{seq:invoice|INV-YYYY-####}} for {{Client*}}",
                  name="Invoice {{seq:invoice|INV-YYYY-####}}")
    bob = _client(w, "bob")
    url = f"/api/document-templates/{t['id']}/fill"
    peek = bob.post(url, json={"preview": True}).json()
    assert peek["preview"] is True and peek["numbers"]["invoice"].endswith("-0001")
    assert bob.post(url, json={"preview": True}).json()["numbers"]["invoice"].endswith("-0001")
    refused = bob.post(url, json={})
    assert refused.status_code == 400 and "Fill in Client" in refused.text
    first = bob.post(url, json={"values": {"Client": "Acme"}}).json()
    second = bob.post(url, json={"values": {"Client": "Zed"}}).json()
    year = first["numbers"]["invoice"].split("-")[1]
    assert first["content"] == f"Invoice INV-{year}-0001 for Acme" and first["title"] == f"Invoice INV-{year}-0001"
    assert second["numbers"]["invoice"] == f"INV-{year}-0002"
    assert [n[2:] for n in _numbers(w)] == [(1, f"INV-{year}-0001"), (2, f"INV-{year}-0002")]
    got = bob.get(f"/api/document-templates/{t['id']}").json()
    assert got["numbers"][0]["series"] == "invoice" and got["numbers"][0]["next"] == 3
    assert [(r["text"], r["by"]) for r in got["numbers"][0]["recent"]] == [
        (f"INV-{year}-0002", "bob"), (f"INV-{year}-0001", "bob")]
    db = w.db()
    try:
        assert db.get(w.cdb.DocumentTemplate, t["id"]).use_count == 2
    finally:
        db.close()


def test_a_shared_template_counts_in_its_owners_series_and_a_groups_in_the_groups(world):
    w = world
    bob, carol = _client(w, "bob"), _client(w, "carol")
    mine = _template(w, "bob", "No. {{seq:invoice}}")
    bob.post(f"/api/document-templates/{mine['id']}/shares", json={"name": "carol", "role": "viewer"})
    assert bob.post(f"/api/document-templates/{mine['id']}/fill", json={}).json()["content"] == "No. 1"
    assert carol.post(f"/api/document-templates/{mine['id']}/fill", json={}).json()["content"] == "No. 2"
    # Carol's own copy counts in her own series.
    own = carol.post(f"/api/document-templates/{mine['id']}/copy").json()
    assert carol.post(f"/api/document-templates/{own['id']}/fill", json={}).json()["content"] == "No. 1"
    # A group's two invoice templates draw from the group's one series.
    pub = [bob.post(f"/api/document-templates/{_template(w, 'bob', f'{n} {{{{seq:invoice}}}}', name=n)['id']}/publish",
                    json={"scope": "group", "group": w.ops}).json() for n in ("Short", "Long")]
    said = [carol.post(f"/api/document-templates/{p['id']}/fill", json={}).json()["content"] for p in pub]
    said.append(bob.post(f"/api/document-templates/{pub[0]['id']}/fill", json={}).json()["content"])
    assert said == ["Short 1", "Long 2", "Short 3"]
    assert [n[0] for n in _numbers(w)] == ["person", "person", "person", "group", "group", "group"]
    # Carol uses the group's template but may not see who took its numbers.
    assert "numbers" not in carol.get(f"/api/document-templates/{pub[0]['id']}").json()


def test_a_number_is_never_given_twice(world):
    from src import template_numbers
    w = world
    db = w.db()
    try:
        taken = [template_numbers.take(db, "group:g", "invoice") for _ in range(5)]
        db.commit()
        assert taken == [1, 2, 3, 4, 5] and template_numbers.peek(db, "group:g", "invoice") == 6
        template_numbers.log(db, "group:g", "invoice", 5, "5", template=None, account_id=None)
        db.commit()
        template_numbers.log(db, "group:g", "invoice", 5, "5", template=None, account_id=None)
        with pytest.raises(Exception):
            db.commit()
    finally:
        db.rollback()
        db.close()


def test_the_writers_profile_and_the_groups_kit_fill_the_letterhead(world):
    w = world
    w.am.update_profile("carol", {"first_name": "Carol", "last_name": "Cho", "title": "Accountant"})
    bob, carol = _client(w, "bob"), _client(w, "carol")
    bob.put(f"/api/brand-kits/group/{w.ops}", json={"name": "Ops Ltd", "address": "1 Main St\nAnchorage"})
    mine = _template(w, "bob", "{{me.name}}, {{me.title}}\n\n{{group.name}}  \n{{group.address}}\n\n{{signature: Approved}}")
    pub = bob.post(f"/api/document-templates/{mine['id']}/publish", json={"scope": "group", "group": w.ops}).json()
    assert [f["name"] for f in pub["fields"] if not f["built_in"]] == []
    filled = carol.post(f"/api/document-templates/{pub['id']}/fill", json={"values": {"me.name": "Someone else"}}).json()
    assert filled["content"] == ("Carol Cho, Accountant\n\nOps Ltd  \n1 Main St  \nAnchorage\n\n"
                                 "Approved: ______________________________")


def test_line_items_and_totals_come_back_for_the_fill_screen(world):
    w = world
    t = _template(w, "bob", INVOICE)
    res = _client(w, "bob").post(f"/api/document-templates/{t['id']}/fill", json={
        "values": {"Client": "Acme", "Due date": "2026-12-31"}, "rows": ROWS,
        "shown": {"Due date": "December 31, 2026"}, "preview": True})
    assert res.status_code == 200, res.text
    got = res.json()
    assert got["computed"] == {"Subtotal": "$3,751.60", "Tax": "$300.13", "Total": "$4,051.73"}
    assert got["row_computed"]["items"][0] == {"Items.Amount": "$3,751.50"}
    bad = _client(w, "bob").post(f"/api/document-templates/{t['id']}/fill",
                                 json={"rows": {"Items": [{"Items.Qty": "many"}]}, "preview": True})
    assert bad.status_code == 400 and "Items.Qty takes a number" in bad.text
    saved = _client(w, "bob").post("/api/document-templates", json={"name": "Bad", "content": "{{x = y}}"})
    assert saved.status_code == 400 and "no number or currency field" in saved.text
    assert _numbers(w) == []


def test_erasing_an_account_takes_its_series_and_keeps_the_groups(world):
    from src import account_data, template_numbers
    w = world
    bob = _client(w, "bob")
    mine = _template(w, "bob", "{{seq:invoice}}")
    bob.post(f"/api/document-templates/{mine['id']}/fill", json={})
    pub = bob.post(f"/api/document-templates/{mine['id']}/publish", json={"scope": "group", "group": w.ops}).json()
    bob.post(f"/api/document-templates/{pub['id']}/fill", json={})
    bob_id = w.am.account_id("bob")
    assert [n["series"] for n in template_numbers.export_for(bob_id)] == ["invoice", "invoice"]
    assert template_numbers.forget_account(bob_id) == 1
    assert [n[0] for n in _numbers(w)] == ["group"]
    assert template_numbers.given(w.db(), SimpleNamespace(username_for_id=lambda i: None), f"group:{w.ops}",
                                  ["invoice"])[0]["recent"][0]["by"] == "Former member"
    erase = (ROOT / "routes" / "auth_routes.py").read_text()
    assert "forget_series(account_id)" in erase
    assert "_export_template_numbers(zf, name, auth_manager, manifest)" in \
        (ROOT / "src" / "account_data.py").read_text()
    assert account_data   # the export door is the one every other table uses


# ── the screens ─────────────────────────────────────────────────────────────

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _node(tmp_path, body):
    case = tmp_path / "case.mjs"
    case.write_text(
        "globalThis.self = globalThis; globalThis.window = globalThis;\n"
        f"const tpl = await import({json.dumps((JS / 'docTemplates.js').as_uri())});\n"
        f"const slash = await import({json.dumps((JS / 'mdSlash.js').as_uri())});\n"
        + body)
    proc = subprocess.run(["node", str(case)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@needs_node
def test_the_fill_screen_draws_each_kind_and_says_the_totals(tmp_path):
    fields = dt.fields_in(INVOICE)
    out = _node(tmp_path, (
        f"const fields = {json.dumps(fields)};\n"
        "const plan = tpl.fillPlan(fields);\n"
        "const by = Object.fromEntries(fields.map((f) => [f.name, f]));\n"
        "console.log(JSON.stringify({\n"
        "  single: plan.single.map((f) => f.name), groups: plan.groups.map((g) => [g.name, g.columns.map(tpl.columnName),"
        " g.worked.map(tpl.columnName)]), totals: plan.totals, series: plan.series,\n"
        "  date: tpl.controlHtml(by['Due date'], 'd'), choice: tpl.controlHtml(by['Terms'], 'c'),\n"
        "  money: tpl.controlHtml(by['Items.Rate'], 'm', { inRow: true, label: 'Rate, row 1' }),\n"
        "  client: tpl.controlHtml(by['Client'], 'k'), label: tpl.labelFor(by['Items.Rate'], 'Rate'),\n"
        "  required: tpl.labelFor(by['Client']),\n"
        "  parts: tpl.contactParts(plan, 'Client', { name: 'Acme', address: '1 Main St', emails: ['a@acme.test'] }),\n"
        "  line: tpl.totalsLine({ computed: { Subtotal: '$1.00', Tax: '$0.08', Total: '$1.08' },"
        " numbers: { invoice: 'INV-2026-0042' } }, plan),\n"
        "  onlyNumber: tpl.totalsLine({ numbers: { invoice: '7' } }, { totals: [] }),\n"
        "  day: tpl.dayText('2026-12-31'), noDay: tpl.dayText('soon'),\n"
        "  acts: tpl.actionsFor({ role: 'owner', scope: 'personal', fields }, {}),\n"
        "  sharedActs: tpl.actionsFor({ role: 'viewer', scope: 'personal', fields }, {}),\n"
        "  snippets: Object.fromEntries(Object.entries(slash.TEMPLATE_SNIPPETS).map(([k, s]) =>"
        " [k, { text: s.text, picked: s.select ? s.text.slice(...s.select) : '' }])),\n"
        "}));\n"))
    assert out["single"] == ["Client", "Client.address", "Due date", "Terms", "Tax rate"]
    assert out["groups"] == [["Items", ["Description", "Qty", "Rate"], ["Amount"]]]
    assert out["totals"] == ["Subtotal", "Tax", "Total"] and out["series"] == ["invoice"]
    assert 'type="date"' in out["date"]
    assert "<option selected>Net 30</option>" in out["choice"] and "Choose" not in out["choice"]
    assert 'inputmode="decimal"' in out["money"] and 'aria-label="Rate, row 1"' in out["money"]
    assert 'data-pick="contact"' in out["client"] and "required" in out["client"]
    assert out["label"] == "Rate (USD)" and out["required"] == "Client *"
    assert out["parts"] == {"Client.address": "1 Main St"}
    assert out["line"] == ("Subtotal $1.00 · Tax $0.08 · Total $1.08. "
                           "Number INV-2026-0042 is given when you create the document.")
    assert out["onlyNumber"] == "Number 7 is given when you create the document."
    assert "2026" in out["day"] and out["noDay"] == ""
    assert out["acts"] == ["use", "edit", "share", "numbers", "delete"]
    assert out["sharedActs"] == ["use", "copy"]
    snippets = out["snippets"]
    assert snippets["seq"]["picked"] == "invoice" and snippets["signature"]["picked"] == "Signed by"
    # What the slash menu puts in is what the server reads.
    for snip in snippets.values():
        assert dt.clean_content(snip["text"])
    items = dt.fill(snippets["items"]["text"], {"Tax rate": "10"},
                    rows={"Items": [{"Items.Description": "A", "Items.Qty": "2", "Items.Rate": "5"}]})
    assert "| A | 2 | 5.00 | 10.00 |" in items and "**Total:** 11.00" in items


def test_the_screens_are_wired():
    tpl = (JS / "docTemplates.js").read_text()
    for piece in ("preview: true", "row_computed", "/api/contacts/search?q=", "findPeople(q)",
                  "on('numbers', () => showNumbers(t))", "numbersHtml(full.numbers)", "shown[el.dataset.field]"):
        assert piece in tpl, piece
    doc = (JS / "document.js").read_text()
    assert "_insertTemplateSnippet(ta, from, cmd.insert)" in doc
    assert "mdSlash.TEMPLATE_SNIPPETS[which]" in doc
    css = (ROOT / "static" / "style.css").read_text()
    for cls in (".doc-templates-items", ".doc-templates-totals", ".doc-templates-input.is-cell"):
        assert cls in css
    routes = (ROOT / "routes" / "document" / "document_template_routes.py").read_text()
    assert "template_numbers.take" in routes and "check_required=not req.preview" in routes
