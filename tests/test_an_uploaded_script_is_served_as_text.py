# SPDX-License-Identifier: AGPL-3.0-or-later
"""An uploaded file is something to download, never something a page can run.

`THREAT_MODEL.md` says uploads are inert, and `Content-Disposition` and the
upload's own policy make them so when one is opened. Neither applies to a file
loaded by a `<script src>`: there only the type counts, and this app's pages
allow scripts from this origin. A script is served as plain text, with the
name and the bytes it was given.
"""

import io

import pytest

from tests.test_an_uploaded_document_keeps_its_name import env  # noqa: F401 - the real routers


@pytest.mark.parametrize("name,sent", [
    ("tool.js", "application/javascript"),
    ("tool.js", "text/javascript"),
    ("tool.mjs", "text/javascript; charset=utf-8"),
    ("tool.txt", "application/x-javascript"),
    ("tool.txt", "text/ecmascript"),
])
def test_a_script_comes_back_as_text(env, name, sent):  # noqa: F811
    body = b"console.log('hello')\n"
    client = env.client
    up = client.post("/api/upload", files={"files": (name, io.BytesIO(body), sent)})
    assert up.status_code == 200, up.text
    got = client.get("/api/upload/" + up.json()["files"][0]["id"])
    assert got.status_code == 200
    assert got.content == body
    assert got.headers["content-type"].split(";")[0] == "text/plain"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert name in got.headers["content-disposition"]


def test_every_other_file_keeps_its_type():
    from routes.upload_routes import _inert_type
    for kept in ("image/png", "application/json", "text/css", "application/pdf", "text/html", "text/x-java"):
        assert _inert_type(kept) == kept
