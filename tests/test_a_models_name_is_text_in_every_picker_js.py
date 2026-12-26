# SPDX-License-Identifier: AGPL-3.0-or-later
"""A model's name is whatever its server lists, and every picker shows it as text.

The names come from an endpoint's own model list, a cached model's folder or a
server found on the network, and are shown to everyone the endpoint is shared
with. Each place below builds markup around one; each escapes it.

Every piece is cut out of the shipped module and run as it stands.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition
from tests.helpers.source_text import blank_text

_JS = Path(__file__).resolve().parents[1] / "static" / "js"
_ESC = (_JS / "util" / "escapeHtml.js").as_uri()

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not on PATH")


def _between(name: str, start: str, end: str, nth: int = 0) -> str:
    src = (_JS / name).read_text(encoding="utf-8")
    at = -1
    for _ in range(nth + 1):
        at = src.index(start, at + 1)
    return src[at:src.index(end, at) + len(end)]


def _function(name: str, anchor: str) -> str:
    src = (_JS / name).read_text(encoding="utf-8")
    code = blank_text(src, "js")
    assert code.count(anchor) == 1, anchor
    return js_definition(src, code.index(anchor))


def _run(body: str) -> str:
    run = subprocess.run(["node", "--input-type=module", "-e",
                          f"import {{ esc }} from '{_ESC}';\nconst uiModule = {{ esc }};\n" + body],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


_NAME = json.dumps('lab"><i>x</i>')


def test_the_model_menus_group_heading():
    html = _run(f"""
        const _PROVIDER_NAMES = {{}};
        {_function("modelPicker.js", "function _providerDisplayName(")}
        {_function("modelPicker.js", "function _providerGroupName(")}
        const chevronIcon = () => '', isCollapsed = false, models = [1], provider = {_NAME}, header = {{}};
        {_between("modelPicker.js", "header.innerHTML =", "</span>`;")}
        console.log(JSON.stringify(header.innerHTML));
    """)
    assert "<i>" not in html and "&lt;i&gt;x" in html


def test_the_model_button_in_the_composer():
    html = _run(f"""
        const label = {{}}, logo = '<svg></svg>', displayName = {_NAME};
        {_between("modelPicker.js", "label.innerHTML = '<span class", ";")}
        console.log(JSON.stringify(label.innerHTML));
    """)
    assert "<i>" not in html and "&lt;i&gt;x" in html


@pytest.mark.parametrize("nth", [0, 1])
def test_a_groups_model_and_character_lists(nth):
    html = _run(f"""
        const models = [{{ mid: {_NAME}, display: 'A' }}], characters = [{{ id: {_NAME}, name: 'B' }}];
        const a = {_between("group.js", "models.map(m => '<option", ".join('')", nth)};
        const b = {_between("group.js", "characters.map(c => '<option", ".join('')", nth)};
        console.log(JSON.stringify(a + b));
    """)
    assert "<i>" not in html and html.count('value="lab&quot;&gt;&lt;i&gt;') == 2


def test_the_forges_cached_model_card():
    meta = _run(f"""
        const metaParts = [], m = {{ repo_id: {_NAME} + '/m', size: '<i>1 GB</i>' }};
        {_between("cookbookServe.js", "if (m.repo_id.includes('/')) metaParts.push(", "if (m.path)")[:-len("if (m.path)")]}
        console.log(JSON.stringify(metaParts.join(' ')));
    """)
    assert "<i>" not in meta and "&lt;i&gt;1 GB" in meta


def test_a_scan_for_servers_names_what_it_found():
    names = _run(f"""
        const _PROVIDER_DISPLAY = {{}}, items = [{{ provider: 'p', url: 'http://' + {_NAME} }}];
        {_between("admin.js", "const serverNames = items.map(i =>", ");")}
        console.log(JSON.stringify(serverNames.join(', ')));
    """)
    assert "<i>" not in names and "&lt;i&gt;x" in names
