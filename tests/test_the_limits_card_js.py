# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2514` — the Limits card, driven under node.

`static/js/settings/limits.js` is mounted on **the card's own markup**, cut out
of `static/index.html` and parsed (`installHtmlParsing`), and fed **the real
report** from `src.limit_panel` — so a renamed id, a moved sign-in row or a
report field the page stops reading fails here rather than passing against a
private copy. `save` is a recording stand-in for `POST /api/auth/settings` that
clamps the way the route does (`clamp_limit_setting`), and the next `load`
reports what it stored.

Sandbox and runner are `tests/test_tool_effect_surfaces_js.py`'s (`Law 14`).
"""
import json
import shutil
from pathlib import Path

import pytest

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LIMITS_JS = ROOT / "static" / "js" / "settings" / "limits.js"
SETTINGS_JS = ROOT / "static" / "js" / "settings.js"
INDEX = ROOT / "static" / "index.html"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _card_markup() -> str:
    html = INDEX.read_text(encoding="utf-8")
    at = html.index('id="settings-limits-rows"')
    start = html.rindex('<div class="admin-card admin-only">', 0, at)
    end = html.index('id="set-limitsMsg"', at)
    end = html.index("</div>", html.index("</div>", end) + 1) + len("</div>")
    return html[start:end]


_SHIM = r"""
import { installDom, installHtmlParsing, Node } from './dom.js';
export const document = installDom();
installHtmlParsing();
export { Node };

export const posts = [];
let stored = {};
/** The route's clamp, for the keys this card saves (`clamp_limit_setting`). */
export function fakeServer(report) {
  const ranges = {};
  report.rows.forEach((r) => { ranges[r.key] = [r.min, r.max]; });
  return {
    async load() {
      const rows = report.rows.map((r) => {
        const s = Object.prototype.hasOwnProperty.call(stored, r.key) ? stored[r.key] : r.stored;
        return Object.assign({}, r, s === null || s === undefined
          ? { stored: null }
          : { stored: s, effective: s, source: 'setting' });
      });
      return { groups: report.groups, rows };
    },
    async save(body) {
      posts.push(body);
      Object.keys(body).forEach((k) => {
        const v = body[k];
        stored[k] = v === null ? null : Math.max(ranges[k][0], Math.min(v, ranges[k][1]));
      });
      return { ok: true };
    },
  };
}
export function change(input, value) {
  input.value = value;
  input.dispatchEvent({ type: 'change' });
}
export function click(node) {
  node.dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} });
}
export const settle = () => new Promise((r) => setTimeout(r, 0));
"""


def _report(**overrides):
    from src.limit_panel import limit_panel_report
    from src.rate_limiter import RateLimiter

    report = limit_panel_report(auth_limiters=(
        RateLimiter(15, 60, limit_key="auth_login_rate_limit",
                    window_key="auth_login_rate_window_seconds"),
        RateLimiter(3, 300, limit_key="auth_signup_rate_limit",
                    window_key="auth_signup_rate_window_seconds"),
        RateLimiter(3, 300, limit_key="auth_setup_rate_limit",
                    window_key="auth_setup_rate_window_seconds"),
    ))
    for row in report["rows"]:
        row.update(overrides.get(row["key"], {}))
    return report


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("limitscard"), LIMITS_JS, _SHIM, {})


def _card(sandbox, report, script, *, fail_load=False):
    preamble = (
        "import { document, posts, fakeServer, change, click, settle } from './shim.js';\n"
        "const L = await import('./limits.js');\n"
        f"document.body.innerHTML = {json.dumps(_card_markup())};\n"
        "const host = document.getElementById('settings-limits-rows');\n"
        "const msg = document.getElementById('set-limitsMsg');\n"
        f"const server = fakeServer({json.dumps(report)});\n"
        "const placed = {};\n"
        "['auth_login_rate_limit','auth_login_rate_window_seconds','auth_signup_rate_limit',"
        "'auth_signup_rate_window_seconds','auth_setup_rate_limit','auth_setup_rate_window_seconds']"
        ".forEach((k) => { placed[k] = document.getElementById('set-limit-' + k); });\n"
        "const notSaved = (e) => (e && e.sentence) ? e.sentence : 'Not saved: Pantheon did not answer.';\n"
        "await L.mountInstanceLimits({ host, msg, placed, notSaved, save: server.save,\n"
        + ("  load: async () => { throw new Error('403'); } });\n" if fail_load
           else "  load: server.load });\n")
        + "const row = (k) => host.querySelector('[data-limit-row=\"' + k + '\"]');\n"
        "const line = (k) => row(k).querySelector('[data-limit-line]').textContent;\n"
        "const input = (k) => document.getElementById('set-limit-' + k);\n"
        "const clear = (k) => row(k).querySelector('[data-limit-clear]');\n"
    )
    return _run(sandbox, preamble, script)


def test_every_row_is_drawn_once_in_four_groups_in_order(sandbox):
    report = _report()
    out = _card(sandbox, report, """
        const groups = host.children.map((g) => g.getAttribute('data-limit-group'));
        const rows = host.querySelectorAll('[data-limit-row]').map((r) => r.getAttribute('data-limit-row'));
        const ids = document.querySelectorAll('input').map((i) => i.id);
        console.log(JSON.stringify({ groups, rows, ids, hidden: !!host.hidden,
          headings: host.querySelectorAll('.admin-rag-section-label').map((h) => h.textContent) }));
    """)
    assert out["groups"] == ["uploads", "upload_pace", "sign_in", "message"]
    assert sorted(out["rows"]) == sorted(r["key"] for r in report["rows"])
    assert len(out["rows"]) == len(set(out["rows"])), "a key was drawn twice"
    assert len(out["ids"]) == len(set(out["ids"])) == len(report["rows"])
    assert out["headings"] == ["Uploads", "Upload pace", "Sign-in throttles",
                               "What goes into a message"]
    assert out["hidden"] is False


def test_each_line_names_the_number_and_who_decided_it(sandbox):
    mb = 1024 * 1024
    report = _report(
        chat_upload_max_bytes={"effective": 50 * mb, "source": "env", "env_set": True},
        gallery_upload_max_bytes={"stored": 50 * mb, "effective": 50 * mb, "source": "setting"},
    )
    out = _card(sandbox, report, """
        console.log(JSON.stringify({
          chat: line('chat_upload_max_bytes'),
          gallery: line('gallery_upload_max_bytes'),
          font: line('font_upload_max_bytes'),
          files: line('upload_max_files_per_request'),
          login: line('auth_login_rate_limit'),
          text: line('context_text_file_chars'),
          galleryInput: input('gallery_upload_max_bytes').value,
          fontInput: input('font_upload_max_bytes').value,
          fontPlaceholder: input('font_upload_max_bytes').placeholder,
          galleryClear: clear('gallery_upload_max_bytes').hidden,
          fontClear: clear('font_upload_max_bytes').hidden,
          fontLabel: row('font_upload_max_bytes').querySelector('label').textContent,
          loginLabel: row('auth_login_rate_limit').querySelector('label').textContent,
        }));
    """)
    assert out["chat"].startswith("Now 50 MB, from PANTHEON_CHAT_UPLOAD_MAX_BYTES.")
    assert out["gallery"].startswith("Set here: 50 MB.")
    assert out["font"].startswith("Now 25 MB, the built-in default.")
    assert "Allowed 1 to 1,000." in out["files"]
    assert out["login"].startswith("Now 15, the built-in default.")
    assert "Held to the message total (24,000 characters)" in out["text"]
    assert (out["galleryInput"], out["fontInput"], out["fontPlaceholder"]) == ("50", "", "25")
    assert (out["galleryClear"], out["fontClear"]) == (False, True)
    assert out["fontLabel"] == "One custom font file, in MB"
    assert out["loginLabel"] == "Sign-in attempts per address", "the markup's label was replaced"


def test_a_size_typed_in_mb_is_stored_in_bytes_and_read_back(sandbox):
    out = _card(sandbox, _report(), """
        change(input('chat_upload_max_bytes'), '1.5');
        await settle();
        console.log(JSON.stringify({ posts, line: line('chat_upload_max_bytes'),
          value: input('chat_upload_max_bytes').value, clear: clear('chat_upload_max_bytes').hidden }));
    """)
    assert out["posts"] == [{"chat_upload_max_bytes": 1572864}]
    assert out["line"].startswith("Set here: 1.5 MB.")
    assert out["value"] == "1.5"
    assert out["clear"] is False


def test_the_server_clamp_is_said_out_loud(sandbox):
    out = _card(sandbox, _report(), """
        change(input('context_skill_index_chars'), '50');
        await settle();
        console.log(JSON.stringify({ posts, line: line('context_skill_index_chars') }));
    """)
    assert out["posts"] == [{"context_skill_index_chars": 50}]
    assert "50 characters is outside the range, so it was kept at 200 characters." in out["line"]


def test_blank_and_use_default_both_store_null(sandbox):
    report = _report(upload_rate_limit={"stored": 90, "effective": 90, "source": "setting"},
                     auth_login_rate_limit={"stored": 20, "effective": 20, "source": "setting"})
    out = _card(sandbox, report, """
        change(input('upload_rate_limit'), '');
        await settle();
        const afterBlank = { clear: clear('upload_rate_limit').hidden, value: input('upload_rate_limit').value };
        click(clear('auth_login_rate_limit'));
        await settle();
        console.log(JSON.stringify({ posts, afterBlank, msg: msg.textContent,
          loginClear: clear('auth_login_rate_limit').hidden }));
    """)
    assert out["posts"] == [{"upload_rate_limit": None}, {"auth_login_rate_limit": None}]
    assert out["afterBlank"] == {"clear": True, "value": ""}
    assert out["loginClear"] is True
    assert "uses the default again" in out["msg"]


def test_zero_or_less_never_reaches_the_server(sandbox):
    out = _card(sandbox, _report(), """
        change(input('auth_signup_rate_limit'), '0');
        change(input('gallery_upload_max_bytes'), '-3');
        change(input('upload_max_files_per_request'), '2.5');
        await settle();
        console.log(JSON.stringify({ posts, a: line('auth_signup_rate_limit'),
          b: line('gallery_upload_max_bytes'), c: line('upload_max_files_per_request'),
          min: input('auth_signup_rate_limit').min }));
    """)
    assert out["posts"] == []
    assert "0 or less" in out["a"] and "0 or less" in out["b"]
    assert out["c"].startswith("A whole number.")
    assert out["min"] == "1"


def test_a_refused_save_says_so_and_leaves_the_value(sandbox):
    out = _card(sandbox, _report(), """
        const server2 = { save: async () => { const e = new Error('x'); e.sentence = 'Admin only.'; throw e; } };
        // Re-mount with a save that refuses, on a fresh copy of the card.
        document.body.innerHTML = %s;
        const host2 = document.getElementById('settings-limits-rows');
        await L.mountInstanceLimits({ host: host2, msg, notSaved, save: server2.save, load: server.load });
        const i = host2.querySelector('[data-limit-row="ics_max_bytes"]').querySelector('input');
        change(i, '40');
        await settle();
        console.log(JSON.stringify({ line: host2.querySelector('[data-limit-row="ics_max_bytes"]')
          .querySelector('[data-limit-line]').textContent, value: i.value }));
    """ % json.dumps(_card_markup()))
    assert out["line"] == "Admin only. Left unchanged."
    assert out["value"] == ""


def test_a_refused_read_draws_nothing(sandbox):
    out = _card(sandbox, _report(), """
        console.log(JSON.stringify({ hidden: !!host.hidden, posts }));
    """, fail_load=True)
    assert out == {"hidden": True, "posts": []}


def test_settings_wires_the_card_into_the_admin_inits():
    """`Law 13`: the module is reached. The init is in the admin-only list and
    hands over the six sign-in controls by the ids the agent's refusal names.
    Scoped to the function and the list, not the file (`Law 20`)."""
    src = SETTINGS_JS.read_text(encoding="utf-8")
    body = src.split("async function initInstanceLimits(", 1)[1].split("\n}\n", 1)[0]
    assert "'/api/auth/settings/limit-sources'" in body
    assert "mountInstanceLimits(" in body
    for key in ("auth_login_rate_limit", "auth_login_rate_window_seconds",
                "auth_signup_rate_limit", "auth_signup_rate_window_seconds",
                "auth_setup_rate_limit", "auth_setup_rate_window_seconds"):
        assert f"el('set-limit-{key}')" in body, key
    inits = src.split("viewerMayAdminister().then((may) => {", 1)[1].split("});", 1)[0]
    assert "initInstanceLimits();" in inits
