# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3011`, `B3012`: the line under a message passed on, and the agent that
steps aside on Apollo's page. The page's own modules, run in node."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

DOM = r"""
class El {
  constructor(tag, d) { this.tagName = tag; this.ownerDocument = d; this.kids = []; this.attrs = {}; this.style = {}; this.on = {}; this._t = ''; this.className = ''; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  appendChild(n) { this.kids.push(n); n.parentNode = this; return n; }
  addEventListener(k, f) { this.on[k] = f; }
  set textContent(t) { this._t = String(t); this.kids = []; }
  get textContent() { return this._t + this.kids.map((k) => k.textContent).join(' '); }
  querySelectorAll() { return this.kids.filter((k) => k.tagName === 'button'); }
  get isConnected() { return true; }
}
const said = [];
globalThis.CustomEvent = class { constructor(type, o) { this.type = type; this.detail = o.detail; } };
const doc = { createElement: (t) => new El(t, doc), createTextNode: (t) => { const n = new El('#text', doc); n.textContent = t; return n; },
              dispatchEvent: (e) => said.push([e.type, e.detail.act, e.detail.state]) };
const buttons = (n) => n.querySelectorAll().map((b) => b.textContent);
const tick = (ms) => new Promise((r) => setTimeout(r, ms));
"""


def _node(body: str):
    src = (f"import * as A from {json.dumps((ROOT / 'static/js/agentStops.js').as_uri())};\n" + DOM
           + "const out = {};\n" + body + "\nprocess.stdout.write(JSON.stringify(out));")
    r = subprocess.run(["node", "--input-type=module", "-e", src], capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


def test_the_line_says_who_has_it_and_offers_what_can_be_done():
    out = _node(r"""
globalThis.fetch = async () => ({ ok: true, json: async () => ({ passbacks: [] }) });
const n = (o) => { const e = A.agentNoteNode(doc, { type: 'apollo_passback', id: 'p', agent: 'Topic Watcher', session: 's', side: 'agent', ...o }); return [e.kids[0].textContent, buttons(e)]; };
out.with = n({ state: 'with_apollo' });
out.part = n({ state: 'with_apollo', part: 'part' });
out.waiting = n({ state: 'waiting' });
out.offered = n({ state: 'offered' });
out.back = n({ state: 'taken_back' });
out.no = n({ state: 'not_sent', why: 'Pick a model first.' });
out.there = n({ state: 'with_apollo', side: 'apollo' });
out.markup = n({ state: 'taken_back', agent: '<img src=x>' });
""")
    assert out == {
        "with": ["Passed on to Apollo.", ["Open Apollo", "Take it back"]],
        "part": ["Apollo has its part of this.", ["Open Apollo", "Take it back"]],
        "waiting": ["Apollo is busy and takes this next.", ["Take it back"]],
        "offered": ["Was this for Apollo?", ["Pass it on"]],
        "back": ["Taken back. Topic Watcher has it.", []],
        "no": ["Not passed on to Apollo. Pick a model first.", ["Pass it on"]],
        "there": ["You said this to Topic Watcher, who passed it on.", ["Take it back"]],
        "markup": ["Taken back. <img src=x> has it.", []],
    }


def test_an_old_note_is_drawn_as_things_are_now_and_a_press_changes_it():
    out = _node(r"""
const asked = [];
let now = { id: 'p', state: 'with_apollo', agent: 'X', session: 's', from_session: 'f' };
globalThis.fetch = async (url, init) => {
  asked.push((init && init.method || 'GET') + ' ' + url);
  if (init && init.method === 'POST') { now = { ...now, state: 'taken_back', back: 'started' }; return { ok: true, json: async () => now }; }
  return { ok: true, json: async () => ({ passbacks: [now] }) };
};
const a = A.agentNoteNode(doc, { type: 'apollo_passback', id: 'p', agent: 'X', side: 'agent', state: 'offered' });
const b = A.agentNoteNode(doc, { type: 'apollo_passback', id: 'p', agent: 'X', side: 'apollo', state: 'with_apollo' });
await tick(150);
out.asked = asked.slice();
out.a = [a.kids[0].textContent, buttons(a)];
await a.querySelectorAll()[1].on.click();
await tick(150);
out.pressed = [a.kids[0].textContent, buttons(a)];
out.said = said;
out.b = b.kids[0].textContent;
""")
    assert out["asked"][0] == "GET /api/apollo/passbacks?ids=p" and len(out["asked"]) <= 2, "asked together"
    assert out["a"] == ["Passed on to Apollo.", ["Open Apollo", "Take it back"]]
    assert out["pressed"] == ["Taken back. X has it.", []]
    assert out["said"] == [["pantheon:passback", "back", "taken_back"]]


def test_a_press_that_fails_says_why_and_can_be_tried_again():
    out = _node(r"""
globalThis.fetch = async (url, init) => (init && init.method === 'POST'
  ? { ok: false, json: async () => ({ detail: "That message isn't here any more." }) }
  : { ok: true, json: async () => ({ passbacks: [] }) });
const a = A.agentNoteNode(doc, { type: 'apollo_passback', id: 'p', agent: 'X', side: 'agent', state: 'offered' });
await a.querySelectorAll()[0].on.click();
out.t = a.kids.map((k) => k.textContent); out.off = !!a.querySelectorAll()[0].disabled;
""")
    assert out == {"t": ["Was this for Apollo?", "Pass it on", "That message isn't here any more."], "off": False}


def test_the_summoned_agent_steps_aside_on_apollos_page_and_comes_back():
    src = r"""
const kept = new Map();
globalThis.localStorage = { getItem: (k) => (kept.has(k) ? kept.get(k) : null), setItem: (k, v) => kept.set(k, String(v)), removeItem: (k) => kept.delete(k) };
globalThis.window = globalThis;
globalThis.document = { getElementById: () => null, addEventListener() {}, dispatchEvent() {}, querySelector: () => null };
globalThis.CustomEvent = class {};
const S = await import(process.argv[1]);
const out = [];
S.summon({ id: 'topic-watcher', name: 'Topic Watcher' });
S.putAway(); out.push(S.getSummoned());
S.summon({ id: 'logo', name: 'Logo' }); out.push(S.getSummoned().id);   // picked on Apollo's page
S.bringBack(); out.push(S.getSummoned());
S.dismiss(); S.putAway(); S.bringBack(); out.push(S.getSummoned());
process.stdout.write(JSON.stringify(out));
"""
    r = subprocess.run(["node", "--input-type=module", "-e", src, (ROOT / "static/js/summon.js").as_uri()],
                       capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-3000:]
    assert json.loads(r.stdout) == [None, "logo", {"id": "topic-watcher", "name": "Topic Watcher"}, None]
    view = (ROOT / "static/js/apolloView.js").read_text(encoding="utf-8")
    assert view.index("_summoned('putAway')") < view.index("_summoned('bringBack')")
