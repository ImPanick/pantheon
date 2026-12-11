// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/receiptsPanel.js — `B2515`. Run receipts have a door.
//
// `P4-25` records what one reply used (model, tools, skills, rounds, tokens,
// with no message text), `P4-26` re-runs it, `P4-27` exports it as a file a
// person who was not there can read, and `P4-28` compares two runs and sorts
// every difference into chosen, inflicted, outcome and noise. All five routes
// live in `routes/diagnostics_routes.py`, admin-only, and nothing under
// static/ called any of them: the only way to read a receipt was to find a run
// id in the database and curl the route.
//
// This panel is that loop on the page. Pick a run from the recent ones (the
// same list the Evals panel uses), read its receipt, check what a re-run would
// change before spending anything, re-run it (optionally on another model)
// after a confirmation, since that is a model call, compare it with a second
// run, and download it.
//
// Built with textContent and DOM calls: every string here is server-derived,
// and none of it is markup.

import uiModule from './ui.js';

const $ = (id) => document.getElementById(id);

function _node(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = String(text);
  return n;
}

function _say(text) {
  const out = $('receipts-out');
  if (out) { out.replaceChildren(); out.textContent = text || ''; }
}

async function _json(res) {
  try { return await res.json(); } catch (_) { return {}; }
}

function _refusal(res, data) {
  return (data && (data.detail || data.error)) || `HTTP ${res.status}`;
}

function _runLabel(r) {
  const when = r.ts ? String(r.ts).replace('T', ' ').slice(0, 16) : '';
  return [when, r.chat || 'a chat', r.model].filter(Boolean).join(' · ');
}

function _picked(id) {
  return String($(id)?.value || '').trim();
}

function _facts(rows) {
  const dl = _node('dl', 'evals-facts');
  for (const [k, v] of rows) {
    dl.appendChild(_node('dt', '', k));
    dl.appendChild(_node('dd', `receipts-${k.toLowerCase().replace(/\s+/g, '-')}`, v));
  }
  return dl;
}

function _num(n) {
  return Number(n || 0).toLocaleString();
}

/** Point the Download link at the picked run. */
function _syncExport() {
  const a = $('receipts-export');
  if (!a) return;
  const id = _picked('receipts-run');
  if (id) {
    a.href = `/api/diagnostics/receipt/${encodeURIComponent(id)}/export`;
    a.setAttribute('download', `receipt-${id}.md`);
    a.removeAttribute('aria-disabled');
  } else {
    a.removeAttribute('href');
    a.setAttribute('aria-disabled', 'true');
  }
}

/** The newest runs into both pickers. The second one starts on nothing, since
 *  a comparison needs a person to choose what to compare with. */
export async function loadRuns() {
  const run = $('receipts-run');
  const other = $('receipts-other');
  if (!run) return [];
  let data;
  try {
    const res = await fetch('/api/diagnostics/runs?limit=30', { credentials: 'same-origin' });
    data = await _json(res);
    if (!res.ok) { _say(`Could not list recent runs: ${_refusal(res, data)}`); return []; }
  } catch (_) {
    _say('Could not reach this Pantheon.');
    return [];
  }
  const runs = Array.isArray(data.runs) ? data.runs : [];
  run.replaceChildren();
  if (other) {
    other.replaceChildren();
    const none = _node('option', '', 'Pick a second run');
    none.value = '';
    other.appendChild(none);
  }
  if (!runs.length) {
    const opt = _node('option', '', 'No runs recorded yet. Send a message first.');
    opt.value = '';
    run.appendChild(opt);
  }
  for (const r of runs) {
    const opt = _node('option', '', _runLabel(r));
    opt.value = r.run_id;
    run.appendChild(opt);
    if (other) {
      const twin = _node('option', '', _runLabel(r));
      twin.value = r.run_id;
      other.appendChild(twin);
    }
  }
  run.value = runs.length ? runs[0].run_id : '';
  if (other) other.value = '';
  _syncExport();
  return runs;
}

function _renderReceipt(rec) {
  const out = $('receipts-out');
  if (!out) return;
  out.replaceChildren();
  if (rec.error) { out.textContent = `That receipt did not load: ${rec.error}`; return; }
  const rounds = Array.isArray(rec.rounds) ? rec.rounds : [];
  const t = rec.totals || {};
  if (!rounds.length && !rec.config) {
    out.textContent = 'That run recorded nothing.';
    return;
  }
  const models = [...new Set(rounds.map((r) => r.model).filter(Boolean))];
  const cfg = rec.config && typeof rec.config === 'object' ? rec.config : {};
  const skills = (Array.isArray(cfg.skills) ? cfg.skills : [])
    .map((s) => (s && s.name) || '').filter(Boolean);
  out.appendChild(_facts([
    ['Model', models.join(', ') || 'not recorded'],
    ['Rounds', _num(t.rounds)],
    ['Tokens', `${_num(t.input_tokens)} in, ${_num(t.output_tokens)} out`],
    ['Tool calls', `${_num(t.tool_calls)}${t.tool_failures ? `, ${_num(t.tool_failures)} failed` : ''}`],
    ['Approvals', _num(t.approvals)],
    ['Skills', skills.join(', ') || 'none'],
  ]));
  const tools = Array.isArray(rec.tools) ? rec.tools : [];
  if (tools.length) {
    const ul = _node('ul', 'receipts-tools');
    for (const x of tools) {
      const ok = (x.outcome || 'ok') === 'ok';
      const ms = x.duration_ms != null ? ` in ${_num(x.duration_ms)} ms` : '';
      ul.appendChild(_node('li', `receipts-tool${ok ? '' : ' is-failed'}`,
        `${x.name || 'a tool'}: ${ok ? 'ok' : (x.outcome || 'failed')}${ms}`));
    }
    out.appendChild(ul);
  }
  const replays = Array.isArray(rec.replays) ? rec.replays : [];
  if (replays.length) {
    out.appendChild(_node('p', 'usage-empty',
      `Re-run ${replays.length} time${replays.length === 1 ? '' : 's'}.`));
  }
}

/** One run's receipt. */
export async function showReceipt() {
  const id = _picked('receipts-run');
  if (!id) { _say('Pick a run first.'); return null; }
  _say('Loading the receipt…');
  let res, data;
  try {
    res = await fetch(`/api/diagnostics/receipt/${encodeURIComponent(id)}`, { credentials: 'same-origin' });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon.');
    return null;
  }
  if (!res.ok) { _say(`Not shown: ${_refusal(res, data)}`); return null; }
  _renderReceipt(data);
  return data;
}

/** What a re-run would use and what has moved since. Spends nothing. */
export async function checkRerun() {
  const id = _picked('receipts-run');
  if (!id) { _say('Pick a run first.'); return null; }
  let res, data;
  try {
    res = await fetch(`/api/diagnostics/rerun/${encodeURIComponent(id)}`, { credentials: 'same-origin' });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon.');
    return null;
  }
  if (!res.ok) { _say(`Not checked: ${_refusal(res, data)}`); return null; }
  const out = $('receipts-out');
  out.replaceChildren();
  out.appendChild(_node('p', 'usage-headline', data.summary || ''));
  const drift = Array.isArray(data.drift) ? data.drift : [];
  if (drift.length) {
    out.appendChild(_node('p', 'usage-empty', 'Changed since that run:'));
    const ul = _node('ul', 'receipts-drift');
    drift.forEach((d) => ul.appendChild(_node('li', '', d)));
    out.appendChild(ul);
  } else if (data.runnable) {
    out.appendChild(_node('p', 'usage-empty', 'Nothing it used has changed since.'));
  }
  return data;
}

/** Run it again. A model call, so it asks first. The replay does not touch
 *  the chat: the new run gets its own receipt and nothing is added to the
 *  conversation. */
export async function rerun() {
  const id = _picked('receipts-run');
  if (!id) { _say('Pick a run first.'); return null; }
  const model = _picked('receipts-model');
  const on = model ? ` on ${model}` : ' on the model it used';
  const yes = await uiModule.styledConfirm(
    `Run this reply again${on}? It's one model call, and the chat it came from stays as it is.`,
    { title: 'Re-run', confirmText: 'Re-run' });
  if (!yes) return null;
  _say(`Running it again${on}…`);
  let res, data;
  try {
    res = await fetch(`/api/diagnostics/rerun/${encodeURIComponent(id)}`
      + (model ? `?model=${encodeURIComponent(model)}` : ''), {
      method: 'POST', credentials: 'same-origin',
    });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon.');
    return null;
  }
  if (!res.ok) { _say(`Not run: ${_refusal(res, data)}`); return null; }
  const out = $('receipts-out');
  out.replaceChildren();
  if (data.error || !data.run_id) {
    const why = data.error || (data.plan && data.plan.drift || []).join('; ') || 'it could not be re-run';
    out.appendChild(_node('p', 'usage-headline', `Not run: ${why}`));
    return data;
  }
  out.appendChild(_node('p', 'usage-headline', 'Ran it again. The new run is in the list, and picked under Compare with.'));
  if (data.output) out.appendChild(_node('p', 'receipts-output', data.output));
  await loadRuns();
  const run = $('receipts-run');
  const other = $('receipts-other');
  if (run) run.value = id;
  if (other) other.value = data.run_id;
  _syncExport();
  return data;
}

const _KIND_WORDS = {
  chosen: 'Chosen',
  inflicted: 'Changed by itself',
  outcome: 'Outcome',
};

function _show(v) {
  if (v === null || v === undefined || v === '') return 'nothing';
  return typeof v === 'object' ? JSON.stringify(v) : String(v);
}

/** What changed between the picked run and a second one. */
export async function compare() {
  const before = _picked('receipts-run');
  const after = _picked('receipts-other');
  if (!before || !after) { _say('Pick a run, and a second run under Compare with.'); return null; }
  if (before === after) { _say('Pick two different runs.'); return null; }
  let res, data;
  try {
    res = await fetch(`/api/diagnostics/diff/${encodeURIComponent(before)}/${encodeURIComponent(after)}`,
      { credentials: 'same-origin' });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon.');
    return null;
  }
  if (!res.ok) { _say(`Not compared: ${_refusal(res, data)}`); return null; }
  const out = $('receipts-out');
  out.replaceChildren();
  out.appendChild(_node('p', 'usage-headline', data.headline || (data.error ? `Not compared: ${data.error}` : '')));
  const diffs = Array.isArray(data.differences) ? data.differences : [];
  if (diffs.length) {
    const ul = _node('ul', 'receipts-diff');
    for (const d of diffs) {
      let line = `${_KIND_WORDS[d.kind] || d.kind}: ${d.what}, ${_show(d.before)} to ${_show(d.after)}`;
      if (d.note) line += ` (${d.note})`;
      ul.appendChild(_node('li', `receipts-diff-row is-${d.kind}`, line));
    }
    out.appendChild(ul);
  } else if (!data.error) {
    out.appendChild(_node('p', 'usage-empty', 'Nothing that matters differs.'));
  }
  if (data.noise_count) {
    out.appendChild(_node('p', 'usage-empty',
      `${data.noise_count} small difference${data.noise_count === 1 ? '' : 's'} left out, such as times.`));
  }
  return data;
}

let _wired = false;

/** Called by Diagnostics when the panel is first opened. */
export async function open() {
  if (!_wired) {
    _wired = true;
    $('receipts-run')?.addEventListener('change', _syncExport);
    $('receipts-show')?.addEventListener('click', () => { showReceipt(); });
    $('receipts-plan')?.addEventListener('click', () => { checkRerun(); });
    $('receipts-rerun')?.addEventListener('click', () => { rerun(); });
    $('receipts-compare')?.addEventListener('click', () => { compare(); });
  }
  await loadRuns();
}
