# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2476` — the admin's row for a model's own temperature and top-p.

Under each model's checkbox in Settings > Models > Added Models is a line that
says what is set ("Model defaults", or "Set: temperature 0.6, top-p 0.95") and,
behind it, two boxes with Save and Clear. The boxes are read into what the
PATCH takes, refusing a typo before the round trip; an empty box is not set.

Driven (`Law 20`): the real `static/js/modelSettings.js` under node, and the
row's markup cut out of `static/js/admin.js` with `tests/helpers/js_source`
and run beside the real escaper.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_binding, js_code, js_definition

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
ADMIN = (JS / "admin.js").read_text(encoding="utf-8")
ADMIN_CODE = js_code(ADMIN)


def _run(body: str):
    harness = f"""
import {{ readModelSettingsForm, summarizeModelSettings }} from {json.dumps((JS / "modelSettings.js").as_uri())};
import {{ esc as _esc }} from {json.dumps((JS / "util" / "escapeHtml.js").as_uri())};
const uiModule = {{ esc: _esc }};
function esc(s) {{ return uiModule.esc(s); }}
{js_binding(ADMIN, "_GEN_INPUT_STYLE")};
{js_definition(ADMIN, ADMIN_CODE.index("function _modelGenerationRowHtml"))}
const out = (() => {{ {body} }})();
console.log(JSON.stringify(out));
"""
    done = subprocess.run(["node", "--input-type=module", "-e", harness],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_line_says_what_is_set():
    assert _run("""return [summarizeModelSettings({}), summarizeModelSettings(null),
        summarizeModelSettings({temperature: 0.6}),
        summarizeModelSettings({temperature: 0.6, top_p: 0.95})];""") == [
        "Model defaults", "Model defaults", "Set: temperature 0.6",
        "Set: temperature 0.6, top-p 0.95"]


def test_the_boxes_become_the_entry_the_patch_takes():
    assert _run("""return [readModelSettingsForm({temperature: '0.6', top_p: ''}),
        readModelSettingsForm({temperature: ' ', top_p: '0.9'}),
        readModelSettingsForm({})];""") == [
        {"entry": {"temperature": 0.6}}, {"entry": {"top_p": 0.9}}, {"entry": {}}]


@pytest.mark.parametrize("values, word", [
    ({"temperature": "warm"}, "Temperature must be a number"),
    ({"temperature": "2.5"}, "Temperature must be between 0 and 2"),
    ({"top_p": "1.2"}, "Top-p must be between 0 and 1"),
    ({"top_p": "0"}, "Top-p must be above 0"),
])
def test_a_typo_is_named_before_the_round_trip(values, word):
    got = _run(f"return readModelSettingsForm({json.dumps(values)});")
    assert got == {"error": word + "."}


def test_the_row_shows_the_saved_values_and_escapes_the_model_id():
    html = _run("""return _modelGenerationRowHtml({id: 'm"<x>', settings: {temperature: 0.6}});""")
    assert 'data-ep-model-gen="m&quot;&lt;x&gt;"' in html
    assert "Set: temperature 0.6" in html
    assert 'value="0.6" data-ep-gen-field="temperature"' in html
    assert 'value="" data-ep-gen-field="top_p"' in html
    assert "data-ep-gen-save" in html and "data-ep-gen-clear" in html


def test_every_model_row_carries_the_generation_row():
    """Wired (`Law 13`): the list the panel draws puts the row under each
    model's checkbox, and the panel binds it after drawing."""
    assert "${_modelGenerationRowHtml(m)}" in ADMIN
    assert "_bindModelGenerationRows(epId, panel);" in ADMIN


# ── `B2477`: the context window, in the same row ───────────────────────────

def test_the_context_window_is_a_whole_number_in_the_same_row():
    assert _run("""return [summarizeModelSettings({context_window: 32768}),
        readModelSettingsForm({context_window: '32768'}),
        readModelSettingsForm({context_window: '4096.5'}),
        readModelSettingsForm({context_window: '100'})];""") == [
        "Set: context 32,768", {"entry": {"context_window": 32768}},
        {"error": "Context window must be a whole number."},
        {"error": "Context window must be between 512 and 10,000,000."}]
    html = _run("""return _modelGenerationRowHtml({id: 'm', settings: {context_window: 8192}});""")
    assert 'value="8192" data-ep-gen-field="context_window"' in html
