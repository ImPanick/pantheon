# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2515` — run receipts have a door.

`P4-25` records what one reply used, `P4-26` re-runs it, `P4-27` exports it and
`P4-28` compares two runs, all through admin-only routes in
`routes/diagnostics_routes.py`, and nothing under `static/` called any of them.
The panel (`static/js/receiptsPanel.js`) is driven here under node, the way
`tests/test_an_operator_runs_an_eval_without_leaving_the_page.py` drives the
Evals panel: it lists the recent runs, draws one receipt, checks a re-run
without spending anything, asks before it re-runs (a model call), compares two
runs in the server's own classes, and points Download at the export.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_UI = """
export const asked = [];
export let answer = true;
export function setAnswer(v) { answer = v; }
export default { styledConfirm: async (text, opts) => { asked.push([text, opts && opts.confirmText]); return answer; } };
"""

_CASE = """
import { installDom, Node } from './dom.js';
import { asked, setAnswer } from './ui.js';
const document = installDom();
Node.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
const calls = [];
const RUNS = { runs: [
  { run_id: 'r-new', ts: '2026-12-09T20:00:00Z', chat: 'Harbour notes', model: 'qwen3' },
  { run_id: 'r-old', ts: '2026-12-08T09:00:00Z', chat: '', model: 'llama3' } ] };
const RECEIPT = { run_id: 'r-new', config: { skills: [{ name: 'tide-tables', confidence: 0.9 }] },
  rounds: [{ model: 'qwen3', input_tokens: 1200, output_tokens: 300 },
           { model: 'qwen3', input_tokens: 1500, output_tokens: 80 }],
  tools: [{ name: 'web_search', outcome: 'ok', duration_ms: 812 },
          { name: 'read_file', outcome: 'error', duration_ms: 3 }],
  retrievals: [], approvals: [], replays: [],
  totals: { rounds: 2, input_tokens: 2700, output_tokens: 380, tool_calls: 2, tool_failures: 1, approvals: 0 } };
const PLAN = { run_id: 'r-new', runnable: true, drift: ['tool web_search schema changed'],
  messages: [{ role: 'user', content: 'SECRET MESSAGE TEXT' }],
  summary: 'Re-run r-new: 1 message(s), model qwen3' };
const DIFF = { before: 'r-old', after: 'r-new', noise_count: 2, error: null,
  headline: '1 inflicted: tool:web_search',
  differences: [{ kind: 'inflicted', what: 'tool:web_search', before: 'aa11', after: 'bb22', note: 'the schema changed' },
                { kind: 'chosen', what: 'model', before: 'llama3', after: 'qwen3', note: 'requested for this run' }] };
globalThis.fetch = async (url, init = {}) => {
  calls.push([(init.method || 'GET'), url]);
  const ok = (body) => ({ ok: true, status: 200, json: async () => body });
  if (url === '/api/diagnostics/runs?limit=30') return ok(RUNS);
  if (url === '/api/diagnostics/receipt/r-new') return ok(RECEIPT);
  if (url === '/api/diagnostics/rerun/r-new' && (init.method || 'GET') === 'GET') return ok(PLAN);
  if (url.startsWith('/api/diagnostics/rerun/r-new') && init.method === 'POST')
    return ok({ replay_of: 'r-new', run_id: 'r-fresh', output: 'The tide turns at four.', error: null, plan: PLAN });
  if (url === '/api/diagnostics/diff/r-new/r-old') return ok(DIFF);
  throw new Error('unexpected ' + url);
};
const mk = (tag, id) => { const n = document.body.appendChild(document.createElement(tag)); n.setAttribute('id', id); return n; };
const run = mk('select', 'receipts-run');
const other = mk('select', 'receipts-other');
mk('input', 'receipts-model');
for (const id of ['receipts-show', 'receipts-plan', 'receipts-compare', 'receipts-rerun']) mk('button', id);
const link = mk('a', 'receipts-export');
mk('div', 'receipts-out');
const panel = await import('./receiptsPanel.js');
await panel.open();
const out = { options: run.childNodes.map((o) => [o.value, o.textContent]),
              others: other.childNodes.map((o) => o.value),
              picked: run.value, href: link.href };
const text = () => document.getElementById('receipts-out').readable;
%(then)s
out.calls = calls;
out.asked = asked;
out.text = text();
out.dd = document.getElementById('receipts-out').querySelectorAll('dd').map((d) => [d.className, d.textContent]);
console.log(JSON.stringify(out));
"""


def _drive(tmp_path, then=""):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    from test_tool_effect_surfaces_js import _DOM

    (tmp_path / "dom.js").write_text(_DOM)
    (tmp_path / "ui.js").write_text(_UI)
    shutil.copy(ROOT / "static" / "js" / "receiptsPanel.js", tmp_path / "receiptsPanel.js")
    (tmp_path / "case.mjs").write_text(_CASE % {"then": then})
    out = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_recent_runs_are_offered_and_the_newest_is_picked(tmp_path):
    out = _drive(tmp_path)
    assert out["options"] == [["r-new", "2026-12-09 20:00 · Harbour notes · qwen3"],
                              ["r-old", "2026-12-08 09:00 · a chat · llama3"]]
    assert out["picked"] == "r-new"
    # The second picker starts on nothing: a comparison is a person's choice.
    assert out["others"] == ["", "r-new", "r-old"]
    assert out["href"] == "/api/diagnostics/receipt/r-new/export"


def test_a_receipt_says_what_the_reply_used(tmp_path):
    out = _drive(tmp_path, "await panel.showReceipt();")
    facts = dict(out["dd"])
    assert facts["receipts-model"] == "qwen3"
    assert facts["receipts-rounds"] == "2"
    assert facts["receipts-tokens"] == "2,700 in, 380 out"
    assert facts["receipts-tool-calls"] == "2, 1 failed"
    assert facts["receipts-skills"] == "tide-tables"
    assert "web_search: ok in 812 ms" in out["text"]
    assert "read_file: error in 3 ms" in out["text"]


def test_checking_a_re_run_spends_nothing_and_shows_no_message_text(tmp_path):
    out = _drive(tmp_path, "await panel.checkRerun();")
    assert ["GET", "/api/diagnostics/rerun/r-new"] in out["calls"]
    assert not any(m == "POST" for m, _ in out["calls"])
    assert "Re-run r-new: 1 message(s), model qwen3" in out["text"]
    assert "tool web_search schema changed" in out["text"]
    assert "SECRET MESSAGE TEXT" not in out["text"]


def test_a_re_run_asks_first_and_runs_on_the_model_named(tmp_path):
    out = _drive(tmp_path, """
document.getElementById('receipts-model').value = 'llama3';
await panel.rerun();
out.after = [run.value, other.value];
""")
    (question,) = out["asked"]
    assert "on llama3" in question[0] and "one model call" in question[0]
    assert question[1] == "Re-run"
    assert ["POST", "/api/diagnostics/rerun/r-new?model=llama3"] in out["calls"]
    assert "The tide turns at four." in out["text"]


def test_a_re_run_that_is_declined_sends_nothing(tmp_path):
    out = _drive(tmp_path, "setAnswer(false); await panel.rerun();")
    assert len(out["asked"]) == 1
    assert not any(m == "POST" for m, _ in out["calls"])


def test_two_runs_are_compared_in_the_servers_own_classes(tmp_path):
    out = _drive(tmp_path, """
other.value = 'r-old';
await panel.compare();
""")
    assert ["GET", "/api/diagnostics/diff/r-new/r-old"] in out["calls"]
    assert "1 inflicted: tool:web_search" in out["text"]
    assert "Changed by itself: tool:web_search, aa11 to bb22 (the schema changed)" in out["text"]
    assert "Chosen: model, llama3 to qwen3 (requested for this run)" in out["text"]
    assert "2 small differences left out" in out["text"]


def test_compare_needs_a_second_run(tmp_path):
    out = _drive(tmp_path, "await panel.compare();")
    assert out["text"] == "Pick a run, and a second run under Compare with."
    assert not any("/diff/" in u for _, u in out["calls"])


def test_the_panel_is_an_admin_door_opened_like_the_others():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    i = html.index('<details id="receipts-panel"')
    assert 'class="usage-panel admin-only"' in html[i:i + 80]
    admin = (ROOT / "static" / "js" / "admin.js").read_text(encoding="utf-8")
    assert "['receipts-panel', () => import('./receiptsPanel.js')]" in admin
