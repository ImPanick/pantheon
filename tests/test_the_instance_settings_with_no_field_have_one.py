# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2515` — the instance settings the server reads had no field.

Apollo's per-goal cap, the upload burst gate, both approval timeouts, the
index ceilings, the workflow caps, the remote-image mode, the source and
bug-report links and the metrics push were each read by the server and
settable only through `manage_settings`, the settings file or a hand-written
request. `static/js/instanceSettings.js` draws one admin card for them.

Checked three ways:

  * the card's list against the server's: every key it names is a setting,
    every number it offers is one `int_setting_ranges` clamps, and the remote
    image choices are the modes `routes/image_proxy_routes.py` reads;
  * the route (`tests/helpers/gated_app.py`): `remote_images` and
    `issue_tracker_url` are held to what they can mean, which they were not —
    any word and any string were kept with a 200;
  * the card under node: it draws each group, shows a number's range from the
    server, says when a save was clamped, refuses a non-web address before it
    is sent, and saves a header map whose values are hidden as typed.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.gated_app import gated_app_probe

ROOT = Path(__file__).resolve().parent.parent
_JS = ROOT / "static" / "js" / "instanceSettings.js"


def _card_rows():
    """[(key, kind)] as the card lists them, read from its source."""
    src = _JS.read_text(encoding="utf-8")
    return re.findall(r"\['([a-z_]+)', '[^']*', '(number|url|select|map)'", src)


def test_every_row_is_a_real_setting_and_every_number_is_one_the_server_clamps():
    from src.settings import DEFAULT_SETTINGS, int_setting_ranges

    rows = _card_rows()
    assert len(rows) >= 18
    ranges = int_setting_ranges()
    for key, kind in rows:
        assert key in DEFAULT_SETTINGS, key
        if kind == "number":
            assert key in ranges, f"{key} has no range for the field to show"


def test_the_image_choices_are_the_modes_the_proxy_reads():
    src = _JS.read_text(encoding="utf-8")
    block = src[src.index("['remote_images'"):src.index("]],", src.index("['remote_images'"))]
    assert re.findall(r"\['(ask|proxy|block)', ", block) == ["ask", "proxy", "block"]
    proxy = (ROOT / "routes" / "image_proxy_routes.py").read_text(encoding="utf-8")
    assert 'VALID_MODES = (MODE_ASK, MODE_PROXY, MODE_BLOCK)' in proxy


def test_the_card_is_admin_only_and_set_up_with_the_other_admin_cards():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    i = html.index('id="set-instanceSettings"')
    card = html.rindex('<div class="admin-card', 0, i)
    assert html[card:].startswith('<div class="admin-card admin-only">')
    assert "More instance settings" in html[card:i]
    settings = (ROOT / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert "initInstanceSettings();" in settings


# ── the route ───────────────────────────────────────────────────────────────

_PROBE = r'''
admin = client(ADMIN)
def save(body):
    r = admin.post("/api/auth/settings", json=body)
    return [r.status_code, (r.json() or {}).get("detail") if r.status_code != 200 else None]
RESULT["image_bad"] = save({"remote_images": "sometimes"})
RESULT["image_ok"] = save({"remote_images": "Proxy"})
RESULT["image_kept"] = admin.get("/api/auth/settings").json().get("remote_images")
RESULT["tracker_bad"] = save({"issue_tracker_url": "javascript:alert(1)"})
RESULT["tracker_ok"] = save({"issue_tracker_url": "  https://git.example.com/ops/issues  "})
RESULT["tracker_kept"] = admin.get("/api/auth/settings").json().get("issue_tracker_url")
RESULT["tracker_blank"] = save({"issue_tracker_url": ""})
RESULT["cap_clamped"] = [save({"apollo_goal_token_cap": -5})[0],
                         admin.get("/api/auth/settings").json().get("apollo_goal_token_cap")]
'''


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("b2515-settings"), _PROBE)


def test_an_image_mode_the_proxy_does_not_know_is_refused(probe):
    status, detail = probe["image_bad"]
    assert status == 400 and "remote_images must be one of: ask, proxy, block" in detail
    assert probe["image_ok"] == [200, None]
    assert probe["image_kept"] == "proxy"


def test_the_bug_report_link_must_be_a_web_address(probe):
    status, detail = probe["tracker_bad"]
    assert status == 400 and detail.startswith("issue_tracker_url: must be an absolute http")
    assert probe["tracker_ok"] == [200, None]
    assert probe["tracker_kept"] == "https://git.example.com/ops/issues"
    assert probe["tracker_blank"] == [200, None]


def test_a_number_out_of_range_is_kept_at_its_floor(probe):
    assert probe["cap_clamped"] == [200, 0]


# ── the card ────────────────────────────────────────────────────────────────

_CASE = """
import { installDom } from './dom.js';
const document = installDom();
const posted = [];
let stored = { apollo_goal_token_cap: 2000000, upload_burst_limit: 3, remote_images: 'ask',
  source_url: '', issue_tracker_url: '', otlp_endpoint: '', otlp_interval_seconds: 60,
  otlp_headers: { 'x-api-key': 'k-123' }, otlp_resource_attributes: {} };
const RANGES = { ranges: { apollo_goal_token_cap: [0, 1000000000], upload_burst_limit: [1, 10000],
  otlp_interval_seconds: [10, 86400] }, unset_by_null: [] };
globalThis.fetch = async (url, init = {}) => {
  const ok = (body) => ({ ok: true, status: 200, json: async () => body });
  if (url === '/api/auth/settings/ranges') return ok(RANGES);
  if (url === '/api/auth/settings' && !init.method) return ok(stored);
  if (url === '/api/auth/settings' && init.method === 'POST') {
    const body = JSON.parse(init.body);
    posted.push(body);
    for (const [k, v] of Object.entries(body)) {
      const r = RANGES.ranges[k];
      stored[k] = r ? Math.max(r[0], Math.min(r[1], v)) : v;
    }
    return ok(stored);
  }
  throw new Error('unexpected ' + url);
};
const host = document.body.appendChild(document.createElement('div'));
host.setAttribute('id', 'set-instanceSettings');
const card = await import('./instanceSettings.js');
await card.initInstanceSettings();
const row = (key) => host.querySelectorAll('.inst-row').find((r) => r.dataset.instKey === key);
const field = (key) => row(key).querySelectorAll('input').concat(row(key).querySelectorAll('select'))[0];
const msg = (key) => row(key).querySelectorAll('.inst-msg')[0].textContent;
const change = async (key, value) => {
  const f = field(key); f.value = value;
  for (const fn of f.listeners.change || []) await fn({ type: 'change' });
};
const out = { groups: host.querySelectorAll('.inst-group').map((h) => h.textContent),
              rows: host.querySelectorAll('.inst-row').map((r) => r.dataset.instKey) };
%(then)s
out.posted = posted;
console.log(JSON.stringify(out));
"""


def _drive(tmp_path, then=""):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    from test_tool_effect_surfaces_js import _DOM

    (tmp_path / "dom.js").write_text(_DOM)
    (tmp_path / "workbench").mkdir()
    for name in ("instanceSettings.js", "appConfig.js"):
        shutil.copy(ROOT / "static" / "js" / name, tmp_path / name)
    shutil.copy(ROOT / "static" / "js" / "workbench" / "refusal.js", tmp_path / "workbench" / "refusal.js")
    (tmp_path / "case.mjs").write_text(_CASE % {"then": then})
    out = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_each_group_is_drawn_with_its_fields(tmp_path):
    out = _drive(tmp_path)
    assert out["groups"][0] == "Apollo"
    assert "Metrics push (OpenTelemetry)" in out["groups"]
    assert [k for k, _ in _card_rows()] == out["rows"]


def test_a_number_shows_its_range_and_says_when_a_save_was_clamped(tmp_path):
    out = _drive(tmp_path, """
out.before = [field('apollo_goal_token_cap').value, field('apollo_goal_token_cap').min, msg('apollo_goal_token_cap')];
await change('upload_burst_limit', '50000');
out.after = [field('upload_burst_limit').value, msg('upload_burst_limit')];
""")
    assert out["before"] == ["2000000", "0", "Allowed: 0 to 1,000,000,000."]
    assert out["posted"] == [{"upload_burst_limit": 50000}]
    value, said = out["after"]
    assert value == "10000"
    assert said.startswith("Saved as 10,000: 50,000 is outside the range.")


def test_an_address_that_is_not_a_web_address_is_not_sent(tmp_path):
    out = _drive(tmp_path, """
await change('otlp_endpoint', 'collector:4318');
out.said = msg('otlp_endpoint');
await change('issue_tracker_url', 'https://git.example.com/ops/issues');
""")
    assert out["said"] == "An address starting with http:// or https://, or blank."
    assert out["posted"] == [{"issue_tracker_url": "https://git.example.com/ops/issues"}]


def test_the_image_mode_is_a_choice_of_three(tmp_path):
    out = _drive(tmp_path, """
out.options = field('remote_images').childNodes.map((o) => o.value);
await change('remote_images', 'block');
""")
    assert out["options"] == ["ask", "proxy", "block"]
    assert out["posted"] == [{"remote_images": "block"}]


def test_a_header_map_is_saved_whole_with_its_values_hidden(tmp_path):
    out = _drive(tmp_path, """
const r = row('otlp_headers');
out.hidden = r.querySelectorAll('.inst-pair-value').map((v) => v.type);
r.querySelectorAll('.inst-pair-add')[0].click();
const pairs = r.querySelectorAll('.inst-pair');
pairs[1].querySelectorAll('.inst-pair-name')[0].value = 'x-tenant';
pairs[1].querySelectorAll('.inst-pair-value')[0].value = 'ops';
for (const fn of r.querySelectorAll('.inst-pair-save')[0].listeners.click) await fn({ type: 'click' });
out.said = r.querySelectorAll('.inst-msg')[0].textContent;
""")
    assert out["hidden"] == ["password"]
    assert out["posted"] == [{"otlp_headers": {"x-api-key": "k-123", "x-tenant": "ops"}}]
    assert out["said"] == "Saved 2."
