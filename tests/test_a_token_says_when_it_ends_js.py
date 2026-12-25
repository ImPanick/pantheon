# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2741`, the page's half: `static/js/settings/tokenExpiry.js` under node.

The list and the forms say when a token stops working, the form that makes one
offers what the server allows, and one that has ended is given longer where it
is listed instead of being replaced on whatever holds it.
"""
import shutil
from pathlib import Path

import pytest

from test_tool_effect_surfaces_js import _DOM, _run  # noqa: E402
from tests.helpers.esc_stub import esc_source

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_PRE = r"""
import { installDom, installHtmlParsing, Node } from './dom.js';
const document = installDom(); installHtmlParsing();
const T = await import('./settings/tokenExpiry.js');
const DAYS = { choices: [30, 90, 365, 0], default: 90, longest: 0 };
const tick = () => new Promise((r) => setTimeout(r, 0));
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("tokenends")
    (tmp / "settings").mkdir()
    (tmp / "workbench").mkdir()
    (tmp / "dom.js").write_text(_DOM)
    (tmp / "ui.js").write_text(esc_source() + "\nexport default { esc };\n")
    shutil.copy(JS / "settings" / "tokenExpiry.js", tmp / "settings")
    shutil.copy(JS / "workbench" / "refusal.js", tmp / "workbench")
    return lambda script: _run(tmp, _PRE, script)


def test_what_is_said_of_a_token(page):
    out = page("""
        console.log(JSON.stringify([
          T.endsText({ expires_at: '2027-03-25T12:00:00', expired: false }),
          T.endsText({ expires_at: '2026-01-03T12:00:00', expired: true }),
          T.endsText({ expires_at: null }), T.endsText({}),
          [30, 90, 365, 730, 0].map(T.daysLabel),
        ]));
    """)
    assert out[0].startswith("works until ") and "2027" in out[0]
    assert out[1].startswith("ended ") and out[2] == out[3] == ""
    assert out[4] == ["30 days", "90 days", "1 year", "2 years", "No end date"]


def test_the_menu_offers_what_the_admin_allows(page):
    out = page("""
        const menu = (d) => { document.body.innerHTML = `<select id="x">${T.lastsOptions(d)}</select>`;
          const m = document.getElementById('x'); return [m.options.map((o) => o.value), m.value]; };
        console.log(JSON.stringify([menu(DAYS), menu({ ...DAYS, longest: 60 }), menu({ ...DAYS, longest: 365 })]));
    """)
    assert out[0] == [["30", "90", "365", "0"], "90"]
    assert out[1] == [["30", "60"], "60"]
    assert out[2] == [["30", "90", "365"], "90"]


def test_one_that_has_ended_is_given_longer_in_place(page):
    out = page("""
        const sent = []; let refuse = false;
        globalThis.fetch = async (url, opts) => { sent.push([url, opts.method, JSON.parse(opts.body)]);
          return refuse ? { ok: false, status: 400, json: async () => ({ detail: 'No.' }), text: async () => '{"detail":"No."}' }
            : { ok: true, json: async () => ({ id: 'a/b', expires_at: '2027-03-25T12:00:00', expired: false }) }; };
        const tok = { id: 'a/b', expires_at: '2026-01-03T12:00:00', expired: true };
        const root = document.body.appendChild(new Node('div'));
        root.innerHTML = T.endsRow(tok, DAYS);
        const said = []; let done = 0;
        T.wireEnds(root, tok, (text, bad) => said.push([text, !!bad]), () => { done += 1; });
        const line = root.querySelector('#uf-token-ends-text'), menu = root.querySelector('#uf-token-extend');
        const before = line.textContent;
        const choose = async (v) => { menu.value = v; menu.dispatchEvent({ type: 'change' }); await tick(); await tick(); };
        await choose('90');
        const after = line.textContent;
        refuse = true; await choose('30');
        console.log(JSON.stringify({ before, after, sent, said, done, menu: menu.value }));
    """)
    assert out["before"].startswith("Ended ") and out["after"].startswith("Works until ")
    assert out["sent"][0] == ["/api/tokens/a%2Fb", "PATCH", {"expires_in_days": 90}]
    assert out["said"][0][1] is False and out["said"][1][1] is True
    assert out["done"] == 1 and out["menu"] == ""
