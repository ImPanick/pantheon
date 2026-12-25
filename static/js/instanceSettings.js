// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/instanceSettings.js — `B2515`. Instance settings that had no field.
//
// Each of these is read by the server and clamped or checked by
// `POST /api/auth/settings`, and none had a place on any page: the only ways
// to change them were the assistant's `manage_settings`, the settings file or
// a hand-written request. They are the instance's own numbers and addresses,
// not a person's (a role's limits are on the Roles card), so the card is
// admin-only, as writing settings is.
//
// The numbers' ranges come from the server (`GET /api/auth/settings/ranges`,
// `int_setting_ranges`), the route that clamps a save, so the page keeps no
// second copy of them (`Law 7`). Every field saves when it changes and then
// shows what was kept, read back, so a clamped number says so.
//
// Built with textContent and DOM calls: labels are this file's, values are
// the server's, and none of it is markup.

import { invalidateSettings } from './appConfig.js';
import { readRefusal } from './workbench/refusal.js';

const $ = (id) => document.getElementById(id);

/** [key, label, kind, extra]. Kinds: number, url, select, map. */
export const GROUPS = [
  ['Apollo', [
    ['apollo_goal_token_cap', 'Most tokens one goal may spend on paid models (0 is no cap; local models are never capped)', 'number'],
  ]],
  ['Uploads', [
    ['upload_burst_limit', 'Uploads one person may start in a burst', 'number'],
    ['upload_burst_window_seconds', 'The burst window, in seconds', 'number'],
  ]],
  ['Approvals', [
    ['approval_timeout_seconds', 'How long an approval card waits before it closes as denied, in seconds', 'number'],
    ['workflow_approval_timeout_seconds', 'How long a workflow waits on an approval, in seconds', 'number'],
  ]],
  // `B2741`: held in `core/api_tokens.py`; the menu in the token form is cut to it.
  ['API tokens', [
    ['api_token_max_days', 'Longest a new API token may last, in days (0 is no limit; tokens already made keep theirs)', 'number'],
  ]],
  ['Knowledge index', [
    ['index_max_file_mb', 'Largest file the index reads, in MB (0 is no limit)', 'number'],
    ['index_budget_mb', 'Most memory the index may use, in MB (0 is no limit)', 'number'],
  ]],
  ['Workflows and tasks', [
    ['min_task_interval_minutes', 'Shortest gap between runs of a scheduled task, in minutes (0 is no floor)', 'number'],
    ['workflow_max_steps', 'Most steps one workflow may hold', 'number'],
    ['workflow_node_record_max_chars', 'Most characters kept from each step’s record', 'number'],
    ['workflow_prompt_values_max_chars', 'Most characters an AI step’s model is shown of the values it reads', 'number'],
    ['trigger_payload_max_chars', 'Most characters a trigger may hand a workflow', 'number'],
  ]],
  ['Images in replies and mail', [
    ['remote_images', 'Images that someone else wrote into a reply, a document or a mail', 'select', [
      ['ask', 'Ask before loading each one'],
      ['proxy', 'Load them through this Pantheon'],
      ['block', 'Never load them'],
    ]],
  ]],
  ['Links', [
    ['source_url', 'Where this copy’s source code lives (blank is this project’s own)', 'url'],
    ['issue_tracker_url', 'Where Report a bug points (blank is this project’s own issues page)', 'url'],
  ]],
  ['Metrics push (OpenTelemetry)', [
    ['otlp_endpoint', 'Collector address (blank sends nothing)', 'url'],
    ['otlp_interval_seconds', 'Seconds between pushes', 'number'],
    ['otlp_headers', 'Headers the collector needs, such as an API key', 'map', { secret: true }],
    ['otlp_resource_attributes', 'Resource attributes, such as service.instance.id', 'map', {}],
  ]],
];

let _ranges = {};

function _node(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = String(text);
  return n;
}

function _say(msg, text, bad) {
  if (!msg) return;
  msg.textContent = text || '';
  msg.style.color = bad ? 'var(--color-error)' : '';
}

async function _read() {
  const res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function _save(body) {
  let res;
  try {
    res = await fetch('/api/auth/settings', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } finally {
    invalidateSettings();
  }
  if (!res.ok) {
    const refusal = await readRefusal(res, 'Not saved.');
    throw new Error(refusal.sentence);
  }
  return res;
}

function _rangeText(key) {
  const b = _ranges[key];
  return b ? `Allowed: ${Number(b[0]).toLocaleString()} to ${Number(b[1]).toLocaleString()}.` : '';
}

function _notSaved(e) {
  const said = String((e && e.message) || '').trim() || 'Pantheon did not answer.';
  return `Not saved: ${/[.!?]$/.test(said) ? said : `${said}.`} Left unchanged.`;
}

// ── one row of each kind ────────────────────────────────────────────────────

function _numberRow(key, label, stored) {
  const row = _node('div', 'settings-col inst-row');
  row.dataset.instKey = key;
  const top = _node('div', 'settings-row');
  const lab = _node('label', 'settings-label', label);
  lab.htmlFor = `set-inst-${key}`;
  const input = document.createElement('input');
  input.type = 'number';
  input.id = `set-inst-${key}`;
  input.className = 'settings-input inst-number';
  input.step = '1';
  input.inputMode = 'numeric';
  const b = _ranges[key];
  if (b) { input.min = String(b[0]); input.max = String(b[1]); }
  top.appendChild(lab);
  top.appendChild(input);
  const msg = _node('div', 'inst-msg');
  row.appendChild(top);
  row.appendChild(msg);
  let kept = stored == null || stored === '' ? '' : Number(stored);
  const show = (n) => { kept = n; input.value = n === '' ? '' : String(n); _say(msg, _rangeText(key)); };
  show(kept);
  input.addEventListener('change', async () => {
    const asked = Number(input.value);
    if (input.value.trim() === '' || !Number.isInteger(asked)) {
      input.value = kept === '' ? '' : String(kept);
      _say(msg, `A whole number. ${_rangeText(key)}`, true);
      return;
    }
    try {
      await _save({ [key]: asked });
      const now = (await _read())[key];
      show(now == null ? '' : Number(now));
      _say(msg, now !== asked
        ? `Saved as ${Number(now).toLocaleString()}: ${asked.toLocaleString()} is outside the range. ${_rangeText(key)}`
        : `Saved. ${_rangeText(key)}`);
    } catch (e) {
      input.value = kept === '' ? '' : String(kept);
      _say(msg, _notSaved(e), true);
    }
  });
  return row;
}

function _textRow(key, label, stored) {
  const row = _node('div', 'settings-col inst-row');
  row.dataset.instKey = key;
  const lab = _node('label', 'settings-label', label);
  lab.htmlFor = `set-inst-${key}`;
  const input = document.createElement('input');
  input.type = 'url';
  input.id = `set-inst-${key}`;
  input.className = 'settings-input inst-url';
  input.placeholder = 'https://';
  input.autocomplete = 'off';
  input.spellcheck = false;
  const msg = _node('div', 'inst-msg');
  row.appendChild(lab);
  row.appendChild(input);
  row.appendChild(msg);
  let kept = String(stored || '');
  input.value = kept;
  input.addEventListener('change', async () => {
    const asked = input.value.trim();
    if (asked && !/^https?:\/\/[^\s/]+/i.test(asked)) {
      input.value = kept;
      _say(msg, 'An address starting with http:// or https://, or blank.', true);
      return;
    }
    try {
      await _save({ [key]: asked });
      kept = String((await _read())[key] || '');
      input.value = kept;
      _say(msg, kept ? 'Saved.' : 'Cleared.');
    } catch (e) {
      input.value = kept;
      _say(msg, _notSaved(e), true);
    }
  });
  return row;
}

function _selectRow(key, label, stored, choices) {
  const row = _node('div', 'settings-col inst-row');
  row.dataset.instKey = key;
  const top = _node('div', 'settings-row');
  const lab = _node('label', 'settings-label', label);
  lab.htmlFor = `set-inst-${key}`;
  const sel = document.createElement('select');
  sel.id = `set-inst-${key}`;
  sel.className = 'settings-select inst-select';
  for (const [value, words] of choices) {
    const opt = _node('option', '', words);
    opt.value = value;
    sel.appendChild(opt);
  }
  top.appendChild(lab);
  top.appendChild(sel);
  const msg = _node('div', 'inst-msg');
  row.appendChild(top);
  row.appendChild(msg);
  let kept = String(stored || choices[0][0]);
  sel.value = kept;
  sel.addEventListener('change', async () => {
    const asked = sel.value;
    try {
      await _save({ [key]: asked });
      kept = String((await _read())[key] || '');
      sel.value = kept;
      _say(msg, 'Saved.');
    } catch (e) {
      sel.value = kept;
      _say(msg, _notSaved(e), true);
    }
  });
  return row;
}

function _pairRow(list, name, value, secret) {
  const pair = _node('div', 'settings-row inst-pair');
  const n = document.createElement('input');
  n.type = 'text';
  n.className = 'settings-input inst-pair-name';
  n.placeholder = 'Name';
  n.autocomplete = 'off';
  n.spellcheck = false;
  n.value = name;
  n.setAttribute('aria-label', 'Name');
  const v = document.createElement('input');
  v.type = secret ? 'password' : 'text';
  v.className = 'settings-input inst-pair-value';
  v.placeholder = 'Value';
  v.autocomplete = secret ? 'new-password' : 'off';
  v.spellcheck = false;
  v.value = value;
  v.setAttribute('aria-label', 'Value');
  const drop = _node('button', 'admin-btn-sm inst-pair-drop', 'Remove');
  drop.type = 'button';
  drop.addEventListener('click', () => { pair.remove(); });
  pair.appendChild(n);
  pair.appendChild(v);
  pair.appendChild(drop);
  list.appendChild(pair);
  return pair;
}

function _mapRow(key, label, stored, opts) {
  const row = _node('div', 'settings-col inst-row');
  row.dataset.instKey = key;
  row.appendChild(_node('div', 'settings-label', label));
  const list = _node('div', 'settings-col inst-pairs');
  row.appendChild(list);
  const fill = (map) => {
    list.replaceChildren();
    for (const [k, v] of Object.entries(map && typeof map === 'object' ? map : {})) {
      _pairRow(list, k, String(v), opts.secret);
    }
  };
  fill(stored);
  const actions = _node('div', 'settings-row');
  const add = _node('button', 'admin-btn-sm inst-pair-add', 'Add');
  add.type = 'button';
  const save = _node('button', 'admin-btn-add inst-pair-save', 'Save');
  save.type = 'button';
  actions.appendChild(add);
  actions.appendChild(save);
  row.appendChild(actions);
  const msg = _node('div', 'inst-msg');
  row.appendChild(msg);
  add.addEventListener('click', () => { _pairRow(list, '', '', opts.secret).querySelector('.inst-pair-name')?.focus?.(); });
  save.addEventListener('click', async () => {
    const map = {};
    for (const pair of list.querySelectorAll('.inst-pair')) {
      const name = String(pair.querySelector('.inst-pair-name')?.value || '').trim();
      const value = String(pair.querySelector('.inst-pair-value')?.value || '');
      if (!name && !value) continue;
      if (!name) { _say(msg, 'Each value needs a name.', true); return; }
      if (Object.prototype.hasOwnProperty.call(map, name)) { _say(msg, `${name} is listed twice.`, true); return; }
      map[name] = value;
    }
    try {
      await _save({ [key]: map });
      const now = (await _read())[key];
      fill(now);
      const count = Object.keys(now || {}).length;
      _say(msg, count ? `Saved ${count}.` : 'Saved, with none.');
    } catch (e) {
      _say(msg, _notSaved(e), true);
    }
  });
  return row;
}

/** Draw the card from what the server holds now. */
export async function initInstanceSettings() {
  const host = $('set-instanceSettings');
  if (!host) return null;
  try {
    const r = await fetch('/api/auth/settings/ranges', { credentials: 'same-origin' });
    if (r.ok) _ranges = ((await r.json()) || {}).ranges || {};
  } catch (_) { /* the fields still save; the server still clamps */ }
  let settings;
  try {
    settings = await _read();
  } catch (_) {
    host.textContent = 'These settings did not load. Reload the page and try again.';
    return null;
  }
  host.replaceChildren();
  for (const [title, rows] of GROUPS) {
    host.appendChild(_node('h3', 'inst-group', title));
    for (const [key, label, kind, extra] of rows) {
      const stored = settings[key];
      if (kind === 'number') host.appendChild(_numberRow(key, label, stored));
      else if (kind === 'url') host.appendChild(_textRow(key, label, stored));
      else if (kind === 'select') host.appendChild(_selectRow(key, label, stored, extra));
      else if (kind === 'map') host.appendChild(_mapRow(key, label, stored, extra || {}));
    }
  }
  return settings;
}
