# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2510` — Settings → AI → Model hand-offs, driven under node.

The real `static/js/modelSwapSettings.js` against the card's own element ids
read from the shipped `static/index.html`, a recorded `fetch` that keeps the
two settings as `POST /api/auth/settings` keeps them (the switch a yes/no, the
memory clamped to 1–4096 or unset by null), and a stub `appConfig.js` that
counts invalidations.

What is pinned: the card draws what is stored (blank memory is "measure"); a
change saves exactly that key; a blank number saves null; it then draws what
the server KEPT; a refusal is the server's sentence and the card goes back to
the stored value; and the shared settings snapshot is invalidated after a save.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

IDS = ["swap-unloadToggle", "swap-memoryInput", "swap-settingsResult"]

_SHIM = r"""
class El {
  constructor(id) { this.id = id; this.checked = false; this.value = ''; this.hidden = true;
    this.textContent = ''; this._on = {}; this._cls = new Set();
    this.classList = { toggle: (c, on) => { on ? this._cls.add(c) : this._cls.delete(c); },
                       contains: (c) => this._cls.has(c) }; }
  addEventListener(type, fn) { (this._on[type] ||= []).push(fn); }
  fire(type) { (this._on[type] || []).forEach((fn) => fn({ target: this })); }
}
export const els = Object.fromEntries(%IDS%.map((id) => [id, new El(id)]));
globalThis.document = { getElementById: (id) => els[id] || null };
export const server = { stored: { model_swap_unload: true, model_swap_memory_gb: null }, posts: [], invalidated: 0 };
globalThis.fetch = async (url, opts = {}) => {
  const reply = (status, payload) => ({ ok: status < 300, status, json: async () => payload });
  if ((opts.method || 'GET') === 'GET') return reply(200, { ...server.stored, other: 'x' });
  const body = JSON.parse(opts.body);
  server.posts.push({ ...body });
  if ('model_swap_unload' in body && typeof body.model_swap_unload !== 'boolean')
    return reply(400, { detail: 'model_swap_unload must be true or false' });
  if (body.model_swap_memory_gb != null)
    body.model_swap_memory_gb = Math.min(4096, Math.max(1, body.model_swap_memory_gb));
  Object.assign(server.stored, body);
  return reply(200, { ok: true });
};
export const settle = () => new Promise((r) => setTimeout(r, 20));
"""

_PREAMBLE = (
    "import { els, server, settle } from './shim.js';\n"
    "const mod = await import('./modelSwapSettings.js');\n"
    "const out = (o) => { console.log(JSON.stringify(o)); process.exit(0); };\n"
)


def test_the_cards_ids_are_the_pages():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    start = html.index('<div data-settings-panel="ai"')
    end = html.index('<div data-settings-panel=', start + 10)
    assert set(IDS) <= set(re.findall(r'\bid="([^"]+)"', html[start:end]))


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    d = tmp_path_factory.mktemp("model-swap-settings")
    (d / "shim.js").write_text(_SHIM.replace("%IDS%", json.dumps(IDS)))
    (d / "appConfig.js").write_text(
        "import { server } from './shim.js';\nexport function invalidateSettings() { server.invalidated += 1; }\n")
    shutil.copy(ROOT / "static" / "js" / "modelSwapSettings.js", d / "modelSwapSettings.js")
    return d


def _run(sandbox, script):
    (sandbox / "case.mjs").write_text(_PREAMBLE + textwrap.dedent(script))
    proc = subprocess.run(["node", "case.mjs"], cwd=sandbox, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_it_draws_what_is_stored_and_the_switch_saves_its_one_key(sandbox):
    out = _run(sandbox, """
        await mod.open();
        const drawn = [els['swap-unloadToggle'].checked, els['swap-memoryInput'].value];
        els['swap-unloadToggle'].checked = false; els['swap-unloadToggle'].fire('change'); await settle();
        out({ drawn, posts: server.posts, stored: server.stored.model_swap_unload,
              said: els['swap-settingsResult'].textContent, invalidated: server.invalidated });
    """)
    assert out == {"drawn": [True, ""], "posts": [{"model_swap_unload": False}], "stored": False,
                   "said": "Pantheon only says when a model has to unload; you unload it.",
                   "invalidated": 1}


def test_a_number_shows_what_was_kept_and_blank_goes_back_to_measuring(sandbox):
    out = _run(sandbox, """
        await mod.open();
        els['swap-memoryInput'].value = '9000'; els['swap-memoryInput'].fire('change'); await settle();
        const kept = [els['swap-memoryInput'].value, els['swap-settingsResult'].textContent];
        els['swap-memoryInput'].value = ''; els['swap-memoryInput'].fire('change'); await settle();
        const blank = [els['swap-memoryInput'].value, els['swap-settingsResult'].textContent];
        els['swap-memoryInput'].value = 'lots'; els['swap-memoryInput'].fire('change'); await settle();
        out({ kept, blank, posts: server.posts, said: els['swap-settingsResult'].textContent });
    """)
    assert out == {
        "kept": ["4096", "Saved: the model server may fill 4096 GB."],
        "blank": ["", "Pantheon measures this machine when the model server runs on it."],
        "posts": [{"model_swap_memory_gb": 9000}, {"model_swap_memory_gb": None}],
        "said": "Type a whole number of GB, or leave it blank.",
    }


def test_a_refusal_is_the_servers_sentence_and_the_card_goes_back(sandbox):
    out = _run(sandbox, """
        await mod.open();
        await mod.save({ model_swap_unload: 'no' });
        out({ said: els['swap-settingsResult'].textContent,
              error: els['swap-settingsResult'].classList.contains('agents-settings-error'),
              checked: els['swap-unloadToggle'].checked, invalidated: server.invalidated });
    """)
    assert out == {"said": "model_swap_unload must be true or false", "error": True, "checked": True,
                   "invalidated": 0}


def test_opening_twice_wires_once(sandbox):
    out = _run(sandbox, """
        await mod.open(); await mod.open();
        els['swap-unloadToggle'].checked = false; els['swap-unloadToggle'].fire('change'); await settle();
        out(server.posts.length);
    """)
    assert out == 1
