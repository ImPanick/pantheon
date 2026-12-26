# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the API answers one person is kept by no cache that serves another.

A tunnel or proxy in front of Pantheon may keep what it carries, and by
default keeps a `.png` or a `.pdf` that says nothing about it. An answer under
`/api/` was worked out for the person who asked, so it says `private`: their
own browser may keep it, nothing in between may.

Held through the real app: a page of a person's PDF, a file they uploaded and
its preview, and a list. What is the same for everyone (an emoji) still says
`public`, and the page's own files under `/static` are untouched.
"""
import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
import io, types
from PIL import Image
from core.database import Document, SessionLocal
import routes.document.document_routes as D
import src.pdf_form_doc, src.pdf_runtime

c = client(ADMIN)

def cache(path):
    r = c.get(path)
    return [r.status_code, r.headers.get("cache-control")]

# The page is drawn by PyMuPDF, which a core install does not have: stood in for.
class _Pdf:
    page_count = 1
    def __getitem__(self, i):
        return types.SimpleNamespace(get_pixmap=lambda **k: types.SimpleNamespace(tobytes=lambda kind: b"png"))
    def close(self): pass
src.pdf_runtime.load_pymupdf_for_pdf_viewer = lambda: types.SimpleNamespace(open=lambda p: _Pdf(), Matrix=lambda x, y: None)
D._resolve_user_upload_path = lambda *a, **k: "form.pdf"
src.pdf_form_doc.find_source_upload_id = lambda text: "form"
with SessionLocal() as db:
    db.add(Document(id="doc-1", title="A form", current_content="x", owner=ADMIN))
    db.commit()
RESULT["a page of a document"] = cache("/api/document/doc-1/page/1.png")

png = io.BytesIO(); Image.new("RGB", (8, 8)).save(png, "PNG")
r = c.post("/api/upload", files={"files": ("photo.png", png.getvalue(), "image/png")})
RESULT["upload"] = [r.status_code, r.text[:300]]
fid = r.json()["files"][0]["id"]
RESULT["an upload"] = cache(f"/api/upload/{fid}")
RESULT["its preview"] = cache(f"/api/upload/{fid}?thumb=1")
RESULT["a list"] = cache("/api/sessions")
RESULT["an emoji"] = cache("/api/emoji/1f600.svg")
RESULT["a stylesheet"] = cache("/static/style.css")
'''


@pytest.fixture(scope="module")
def asked(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("caches"), _PROBE)


@pytest.mark.parametrize("what", ["a page of a document", "an upload", "its preview", "a list"])
def test_a_persons_answer_is_for_their_browser_alone(asked, what):
    status, cache = asked[what]
    assert status == 200, asked
    assert "private" in (cache or ""), cache
    assert "public" not in (cache or "")


def test_what_is_the_same_for_everyone_is_as_it_was(asked):
    assert asked["a stylesheet"] == [200, "no-cache"]
    status, cache = asked["an emoji"]
    assert status != 200 or cache.startswith("public")
