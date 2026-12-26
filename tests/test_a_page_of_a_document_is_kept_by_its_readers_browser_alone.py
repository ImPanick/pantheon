# SPDX-License-Identifier: AGPL-3.0-or-later
"""A page of a person's PDF is kept by their browser alone.

The page's picture is answered to the document's owner and to nobody else, but
it went out marked `public`, which lets a shared cache in front of Pantheon keep
it and hand it to the next caller without asking. It is `private` now, as a
generated image is (`B1922`). Driven through the real app, with the PDF
renderer (an optional dependency) stood in for.
"""
import textwrap

from tests.helpers.gated_app import gated_app_probe

PROBE = textwrap.dedent('''
    import sys, types
    page = types.SimpleNamespace(get_pixmap=lambda **kw: types.SimpleNamespace(tobytes=lambda kind: b"png"))

    class Pdf:
        page_count = 1
        def __getitem__(self, n): return page
        def close(self): pass
    fitz = types.ModuleType("fitz")
    fitz.open = lambda path: Pdf()
    fitz.Matrix = lambda x, y: None
    sys.modules["fitz"] = fitz

    bob = client(MEMBER)
    pdf = b"%PDF-1.4\\n1 0 obj<<>>endobj\\ntrailer<<>>\\n%%EOF"
    up = bob.post("/api/upload", files={"files": ("a.pdf", pdf, "application/pdf")}).json()["files"][0]["id"]
    from core.database import Document, SessionLocal
    db = SessionLocal()
    db.add(Document(id="d1", title="A", language="markdown", owner=MEMBER, is_active=True,
                    current_content='<!-- pdf_source upload_id="%s" -->\\n' % up))
    db.commit(); db.close()
    for who in (MEMBER, ADMIN):
        r = client(who).get("/api/document/d1/page/1.png")
        RESULT[who] = [r.status_code, r.headers.get("cache-control") if r.status_code == 200 else None]
''')


def test_a_page_is_answered_to_its_owner_and_kept_by_their_browser_alone(tmp_path):
    answers = gated_app_probe(tmp_path, PROBE)
    assert answers["bob"] == [200, "private, max-age=3600"]
    assert answers["ada"][0] == 404
