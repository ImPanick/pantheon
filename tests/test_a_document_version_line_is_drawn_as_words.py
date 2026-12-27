# SPDX-License-Identifier: AGPL-3.0-or-later
"""The words on a document's version line are drawn as words.

A version's summary is written by whoever saved it: an editor the document is
shared with, or the model. Version history draws it for everyone who opens the
document, so what it says is shown and none of it is markup.

Driven end to end: an editor saves through the real route, the owner reads the
versions back, and the shipped `loadVersionHistory` draws them under node. What
it drew is read by Python's HTML parser.
"""
import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition
from tests.test_documents_research_and_workflows_are_shared import _client, _doc, _share, world  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = 'Fixed <b>two</b> rows & a "total" <button class="x">Open</button>'


class _Seen(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.text = [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs).get("class")))

    def handle_data(self, data):
        self.text.append(data)


def _drawn(versions):
    src = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
    parts = [js_definition(src, src.index(f"function {name}(")) for name in ("_buildDiffSummary", "_escHtml")]
    parts.append(js_definition(src, src.index("async function loadVersionHistory(")))
    script = f"""
    const {{ esc }} = await import({json.dumps((ROOT / 'static/js/util/escapeHtml.js').as_uri())});
    const uiModule = {{ esc }}; const API_BASE = ''; const activeDocId = 'd';
    const list = {{ innerHTML: '', querySelectorAll: () => [] }};
    globalThis.document = {{ getElementById: () => list }};
    globalThis.fetch = async () => ({{ json: async () => ({json.dumps(versions)}) }});
    {chr(10).join(parts)}
    await loadVersionHistory();
    process.stdout.write(list.innerHTML);
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    seen = _Seen()
    seen.feed(res.stdout)
    return seen


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_an_editors_summary_is_shown_and_is_not_markup(world):  # noqa: F811
    w = world
    doc_id = _doc(w)
    _share(w, doc_id, name="bob", role="editor")
    res = _client(w, "bob").put(f"/api/document/{doc_id}",
                                json={"content": "Second words.", "summary": SUMMARY, "force_version": True})
    assert res.status_code == 200, res.text
    versions = _client(w, "ada").get(f"/api/document/{doc_id}/versions").json()
    assert versions[0]["summary"] == SUMMARY, "the words are kept as they were written"

    seen = _drawn(versions)
    assert SUMMARY in "".join(seen.text)
    assert ("button", "x") not in seen.tags and not [t for t in seen.tags if t[0] == "b"], seen.tags
    assert ("div", "doc-version-summary") in seen.tags
