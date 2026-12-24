// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2721`, `B2723`. Settings → My infrastructure: the machines, clouds, network
// gear and services a person has, what runs inside what, and the way to each,
// as a list or as a drawn map.
//
// The owner, 2026-12-24: "I want users to be able to define their entire
// infrastructure inside of the settings.. annotating endpoints, services within
// it by Port etc.."
//
// One list from `GET /api/infrastructure`; every change answers with the whole
// of it again, so the list and the drawing are always what is stored. Every
// rule lives in Python (`src/infra.py`), and every refusal is its sentence. A
// password typed here is sent once, to the vault, and its field is emptied
// whatever the answer.

import uiModule from './ui.js';
import { registerMenuDismiss } from './escMenuStack.js';
import { topPortalZ } from './toolWindowZOrder.js';
import { STATES, iconPath, mountMap, spoken, where } from './infraMap.js';
import { inside } from './infraLayout.js';

const $ = (id) => document.getElementById(id);
const KIND_WORDS = ['internet', 'cloud', 'site', 'firewall', 'router', 'switch', 'wifi', 'server', 'hypervisor',
  'storage', 'vm', 'container', 'database', 'service', 'computer', 'phone', 'camera', 'printer', 'power'];
const VIEW_KEY = 'pantheon-infra-view';

let _data = { entries: [], suggestions: [], changes: [], logins: [], networks: [], learn: true };
let _wired = false;
let _map = null;
let _view = 'list';
let _open = null;          // the entry whose details are open
let _line = null;          // or the line, `[a, b]`
let _form = null;          // `{id | null, preset}` while one is being added or edited
let _unwide = null;

// ── asking ──────────────────────────────────────────────────────────────────

// Every path is spelled whole where it is called, so `check-unreachable.py`
// sees each route's caller.
async function _ask(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (_) {
    return { ok: false, sentence: "Pantheon's server did not answer. Nothing was changed." };
  }
  const data = await res.json().catch(() => null);
  if (!res.ok) return { ok: false, sentence: (data && typeof data.detail === 'string' && data.detail) || `The server answered ${res.status}.` };
  return { ok: true, data };
}

/** Take an answer: the new map, or the sentence saying why not. */
function _took(r, { undo = '' } = {}) {
  if (!r.ok) { _say(r.sentence, true); return false; }
  _say('');
  if (Array.isArray(r.data.entries)) _data = r.data;
  _render();
  const words = undo || r.data.done;
  if (words) {
    const change = r.data.change;
    uiModule.showToast(words, change ? { duration: 7000, action: 'Undo', onAction: () => _answer(change, 'undo') } : 3500);
  }
  return true;
}

function _say(text, bad = false) {
  const out = $('infra-result');
  if (!out) return;
  out.textContent = text || '';
  out.hidden = !text;
  out.classList.toggle('infra-bad', bad);
}

async function _answer(id, verb) {
  _took(await _ask('POST', `/api/infrastructure/changes/${encodeURIComponent(id)}/${verb}`));
}

/** The chat card's Undo, Add it and Dismiss (`agentThread.js`): the sentence
 *  to show in their place. */
export async function answerChange(id, verb) {
  const r = await _ask('POST', `/api/infrastructure/changes/${encodeURIComponent(id)}/${verb}`);
  if (r.ok && _wired) { _data = r.data; _render(); }
  return r.ok ? (r.data.done || 'Done.') : r.sentence;
}

async function _check(id) {
  const label = id ? (_entry(id) || {}).name : 'everything';
  _say(`Checking ${label}…`);
  const buttons = document.querySelectorAll('[data-infra-check]');
  buttons.forEach((b) => { b.disabled = true; });
  const r = await _ask('POST', '/api/infrastructure/check', id ? { id } : {});
  buttons.forEach((b) => { b.disabled = false; });
  if (!r.ok) { _say(r.sentence, true); return; }
  _data = r.data;
  _render();
  const n = (s) => r.data.found.filter((f) => f.state === s).length;
  const words = [[n('up'), 'up'], [n('error'), 'not right'], [n('down'), 'down'], [n('blocked'), 'not checked']]
    .filter(([k]) => k).map(([k, w]) => `${k} ${w}`).join(', ');
  _say(id ? '' : `Checked from ${r.data.from}: ${words}.${r.data.left ? ` ${r.data.left} more were left for another check.` : ''}`);
}

// ── small parts ─────────────────────────────────────────────────────────────

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}

function _btn(label, onClick, cls = '') {
  const b = _el('button', `memory-toolbar-btn${cls ? ` ${cls}` : ''}`, label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

const _entry = (id) => _data.entries.find((e) => e.id === id);

function _icon(kind) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'infra-kind-icon');
  svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', iconPath(kind));
  svg.appendChild(p);
  return svg;
}

function _when(iso) {
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (!Number.isFinite(s)) return '';
  if (s < 90) return 'just now';
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function _status(e) {
  const st = e.seen && STATES[e.seen.state];
  const n = _el('span', `infra-state infra-state-${st ? e.seen.state : 'none'}`, st ? { up: 'Up', error: 'Not right', down: 'Down', blocked: 'Not checked' }[e.seen.state] : 'Not checked');
  if (st) n.title = `${e.seen.said} (${_when(e.seen.at)})`;
  return n;
}

// ── the list ────────────────────────────────────────────────────────────────

function _drawList() {
  const host = $('infra-list');
  host.replaceChildren();
  const kids = new Map();
  for (const e of _data.entries) {
    if (!kids.has(e.inside)) kids.set(e.inside, []);
    kids.get(e.inside).push(e);
  }
  const walk = (parent, depth) => {
    for (const e of kids.get(parent) || []) {
      host.appendChild(_row(e, depth));
      if (_view === 'list' && _open === e.id) host.appendChild(_details(e));
      walk(e.id, depth + 1);
    }
  };
  walk(null, 0);
}

function _row(e, depth) {
  const row = _el('button', `infra-row${_open === e.id ? ' infra-row-open' : ''}`);
  row.type = 'button';
  row.style.setProperty('--infra-depth', Math.min(depth, 8));
  row.setAttribute('aria-expanded', String(_open === e.id));
  row.setAttribute('aria-label', spoken(e));
  row.dataset.infraRow = e.id;
  row.append(_icon(e.shown_kind), _el('span', 'infra-row-name', e.name), _el('span', 'infra-row-where', where(e)));
  if (e.network && !depth) row.appendChild(_el('span', 'infra-chip', e.network.name));
  if (e.login) row.appendChild(_el('span', 'infra-chip', 'login'));
  row.appendChild(_status(e));
  row.addEventListener('click', () => { _open = _open === e.id ? null : e.id; _form = null; _render(); _focusRow(e.id); });
  return row;
}

function _focusRow(id) {
  $('infra-list').querySelector(`[data-infra-row="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
}

// ── one thing's details, under its row or under the drawing ─────────────────

function _fact(box, label, value) {
  if (!value) return;
  const line = _el('div', 'infra-fact');
  line.append(_el('span', 'infra-fact-label', label), typeof value === 'string' ? _el('span', '', value) : value);
  box.appendChild(line);
}

function _details(e) {
  const box = _el('div', 'infra-details');
  box.setAttribute('role', 'region');
  box.setAttribute('aria-label', e.name);
  if (_form && _form.id === e.id) { box.appendChild(_editor(e)); return box; }
  if (_view === 'map') {
    const head = _el('div', 'infra-details-head');
    head.append(_icon(e.shown_kind), _el('strong', '', e.name), _el('span', 'infra-row-where', where(e)), _status(e));
    box.appendChild(head);
  }
  if (e.seen) _fact(box, 'Last check', `${e.seen.said} Checked ${_when(e.seen.at)} from ${e.seen.from || 'your workstation'}.`);
  if (e.inside_names.length) _fact(box, 'Runs inside', e.inside_names.join(', in '));
  if (e.network) _fact(box, 'Network', `${e.network.name}${e.network.trust === 'untrusted' ? ' (untrusted, so nothing here is ever connected to)' : ''}`);
  _fact(box, 'Note', e.notes);
  _fact(box, 'Login', _loginFact(e));
  if (e.host) _fact(box, 'Host access', `Apollo can ask this machine how it is (“${e.host}” in Host access).`);
  _fact(box, 'Connected to', _linksFact(e));
  const acts = _el('div', 'infra-acts');
  if (e.at) {
    const b = _btn('Check', () => _check(e.id));
    b.dataset.infraCheck = '';
    acts.appendChild(b);
  }
  if (e.url) {
    const a = _el('a', 'memory-toolbar-btn infra-open', 'Open');
    a.href = e.url;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    acts.appendChild(a);
  }
  acts.append(_btn('Edit', () => { _form = { id: e.id }; _render(); }),
    _btn('Add inside', () => _add({ inside: e.id })),
    _btn('Remove', () => _remove(e), 'infra-remove'));
  box.appendChild(acts);
  return box;
}

function _linksFact(e) {
  const wrap = _el('span', 'infra-links');
  for (const l of e.links) {
    const chip = _el('span', 'infra-chip infra-link', l.label ? `${l.name} · ${l.label}` : l.name);
    const x = _el('button', 'infra-link-x', '×');
    x.type = 'button';
    x.setAttribute('aria-label', `Take off the line to ${l.name}`);
    x.addEventListener('click', () => _disconnect(e.id, l.to));
    chip.appendChild(x);
    wrap.appendChild(chip);
  }
  const free = _data.entries.filter((o) => o.id !== e.id && !e.links.some((l) => l.to === o.id));
  if (free.length) {
    const pick = _el('select', 'settings-select infra-link-pick');
    pick.setAttribute('aria-label', `Connect ${e.name} to`);
    pick.appendChild(new Option('Connect to…', ''));
    free.forEach((o) => pick.appendChild(new Option(o.name, o.id)));
    pick.addEventListener('change', () => { if (pick.value) _connect(e.id, pick.value); });
    wrap.appendChild(pick);
  }
  return wrap.childNodes.length ? wrap : null;
}

function _loginFact(e) {
  const wrap = _el('span', 'infra-login');
  const words = { linked: '', address: ', found by this address', network: ', from its network' };
  if (e.login) {
    wrap.appendChild(_el('span', '', `“${e.login.label}” in your vault${words[e.login.how]}`
      + (e.login.here || !e.url ? '' : '. It does not name this address yet')));
  } else {
    wrap.appendChild(_el('span', '', e.login_missing ? 'The linked login is no longer in your vault' : 'None'));
  }
  const pick = _el('select', 'settings-select infra-login-pick');
  pick.setAttribute('aria-label', `Login for ${e.name}`);
  pick.appendChild(new Option(e.login ? 'Change…' : 'Link one…', ''));
  if (e.url || e.at) pick.appendChild(new Option('New login…', ':new'));
  _data.logins.forEach((l) => pick.appendChild(new Option(l.label, l.id)));
  if ((e.login && e.login.how === 'linked') || e.login_missing) pick.appendChild(new Option('No login', ':none'));
  pick.addEventListener('change', async () => {
    if (pick.value === ':new') { wrap.replaceChildren(_newLogin(e)); wrap.querySelector('input').focus(); return; }
    if (pick.value) _took(await _ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}/login`, { item: pick.value === ':none' ? '' : pick.value }));
  });
  wrap.appendChild(pick);
  return wrap;
}

function _newLogin(e) {
  const form = _el('form', 'infra-new-login');
  form.autocomplete = 'off';
  const field = (label, type, name) => {
    const cell = _el('label', 'networks-cell');
    const input = _el('input', 'settings-select');
    input.type = type;
    input.name = name;
    input.autocomplete = type === 'password' ? 'new-password' : 'off';
    input.spellcheck = false;
    cell.append(_el('span', 'networks-cell-label', label), input);
    form.appendChild(cell);
    return input;
  };
  const user = field('User name', 'text', 'infra-user');
  const secret = field('Password', 'password', 'infra-secret');
  const totp = field('One-time code key (optional)', 'password', 'infra-totp');
  const save = _btn('Save to vault', () => {});
  save.type = 'submit';
  form.append(save, _btn('Cancel', () => _render()));
  form.append(_el('span', 'infra-hint', 'Kept in your vault, sealed. Apollo uses it by name and never sees it.'));
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const body = { username: user.value.trim(), secret: secret.value };
    if (totp.value.trim()) body.totp = totp.value.trim();
    secret.value = '';
    totp.value = '';
    _took(await _ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}/login`, body));
  });
  return form;
}

async function _connect(a, b) {
  const r = await _ask('PUT', `/api/infrastructure/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}`, {});
  _took(r, { undo: `Connected ${(_entry(a) || {}).name} and ${(_entry(b) || {}).name}.` });
}

async function _disconnect(a, b) {
  if (_line) _line = null;
  _took(await _ask('DELETE', `/api/infrastructure/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}`));
}

async function _remove(e) {
  const n = inside(_data.entries.map((x) => ({ id: x.id, e: x })), e.id).length - 1;
  if (n && !await uiModule.styledConfirm(`Remove “${e.name}” and the ${n} inside it?`, { title: 'Remove', confirmText: 'Remove', danger: true })) return;
  if (_open === e.id) _open = null;
  _took(await _ask('DELETE', `/api/infrastructure/${encodeURIComponent(e.id)}`));
}

function _lineDetails([a, b]) {
  const [ea, eb] = [_entry(a), _entry(b)];
  const l = ea && ea.links.find((k) => k.to === b);
  if (!l || !eb) return null;
  const box = _el('div', 'infra-details');
  box.appendChild(_el('strong', '', `${ea.name} – ${eb.name}`));
  const form = _el('form', 'infra-acts');
  const input = _el('input', 'settings-select');
  input.value = l.label;
  input.maxLength = 40;
  input.placeholder = 'What joins them, such as 10G fiber or VPN';
  input.setAttribute('aria-label', 'What joins them');
  const save = _btn('Save', () => {});
  save.type = 'submit';
  form.append(input, save, _btn('Remove line', () => _disconnect(a, b), 'infra-remove'));
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    _took(await _ask('PUT', `/api/infrastructure/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}`, { label: input.value.trim() }));
  });
  box.appendChild(form);
  return box;
}

// ── adding and editing ──────────────────────────────────────────────────────

function _add(preset = {}) {
  _form = { id: null, preset };
  _line = null;
  _render();
  $('infra-add-form').querySelector('input')?.focus();
  $('infra-add-form').scrollIntoView?.({ block: 'nearest' });
}

/** The form for one thing. Name and address do; the rest is folded away. */
function _editor(e, preset = {}) {
  const v = e || preset;
  const form = _el('form', 'infra-form');
  form.autocomplete = 'off';
  const cell = (label, input, grow) => {
    const c = _el('label', `networks-cell${grow ? ' infra-grow' : ''}`);
    c.append(_el('span', 'networks-cell-label', label), input);
    return c;
  };
  const input = (value, placeholder = '', max = 200) => {
    const i = _el('input', 'settings-select');
    Object.assign(i, { type: 'text', value: value ?? '', placeholder, maxLength: max, autocomplete: 'off', spellcheck: false });
    return i;
  };
  const name = input(v.name, 'What you call it', 60);
  name.required = true;
  const address = input(v.address, 'IP, host name or a pasted link');
  const port = input(v.port, 'Port', 5);
  port.inputMode = 'numeric';
  port.classList.add('infra-port');
  const parent = _el('select', 'settings-select');
  parent.appendChild(new Option('Nothing, it stands on its own', ''));
  const without = e ? new Set(inside(_data.entries.map((x) => ({ id: x.id, e: x })), e.id)) : new Set();
  for (const o of _data.entries) {
    if (!without.has(o.id)) parent.appendChild(new Option([...o.inside_names].reverse().concat(o.name).join(' › '), o.id));
  }
  parent.value = v.inside || '';
  const kind = input(v.kind, e ? e.shown_kind : 'server, router, cloud… or your own word', 30);
  kind.setAttribute('list', 'infra-kinds');
  const scheme = _el('select', 'settings-select');
  [['', 'Find out when checked'], ['https', 'A web page, https'], ['http', 'A web page, http'],
    ['tcp', 'Not a web page (TCP)'], ['udp', 'Not a web page (UDP)']].forEach(([k, w]) => scheme.appendChild(new Option(w, k)));
  scheme.value = v.scheme || '';
  const path = input(v.path, '/health');
  const notes = input(v.notes, 'Anything Apollo should know about it', 500);
  const line = _el('div', 'infra-form-line');
  line.append(cell('Name', name, true), cell('Address', address, true), cell('Port', port), cell('Runs inside', parent, true));
  const more = _el('details', 'infra-more');
  const moreLine = _el('div', 'infra-form-line');
  moreLine.append(cell('What it is', kind, true), cell('It answers as', scheme, true), cell('Page that says it is well', path, true), cell('Note', notes, true));
  more.append(_el('summary', '', 'More'), moreLine);
  more.open = !!(e && (e.kind || e.scheme || e.path || e.notes));
  const acts = _el('div', 'infra-acts');
  const save = _btn(e ? 'Save' : 'Add it', () => {}, 'active');
  save.type = 'submit';
  acts.append(save, _btn('Cancel', () => { _form = null; _render(); }));
  form.append(line, more, acts);
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const typed = address.value.trim();
    // A pasted link carries its own port, page and way of answering; a field
    // the person also filled wins (`infra.clean`).
    const body = { name: name.value.trim(), address: typed, port: port.value.trim(), inside: parent.value,
      kind: kind.value.trim(), scheme: scheme.value, path: path.value.trim(), notes: notes.value.trim() };
    if (e) {
      if (_took(await _ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}`, body))) { _form = null; _render(); }
      return;
    }
    if (preset.at) body.at = preset.at;
    const r = await _ask('POST', '/api/infrastructure', body);
    if (r.ok) { _form = null; _open = r.data.entry; }
    _took(r, { undo: r.ok ? `Added “${body.name}”.` : '' });
  });
  return form;
}

// ── what waits, and what changed ────────────────────────────────────────────

function _changeWords(c) {
  const v = c.after || {};
  const bits = [v.address && `at ${v.address}${v.port ? `:${v.port}` : ''}`, !v.address && v.port && `on port ${v.port}`,
    v.inside && `inside ${v.inside}`, v.notes && `note “${v.notes}”`].filter(Boolean).join(', ');
  return bits;
}

function _drawSuggestions() {
  const box = $('infra-suggestions');
  box.replaceChildren();
  box.hidden = !_data.suggestions.length;
  if (box.hidden) return;
  box.appendChild(_el('div', 'infra-fact-label', 'Apollo suggests these. It did not hear them from you, so they wait here.'));
  for (const c of _data.suggestions) {
    const row = _el('div', 'infra-suggestion');
    row.append(_el('span', 'infra-grow', `${c.action === 'add' ? 'Add' : 'Change'} “${c.name}” ${_changeWords(c)}`),
      _btn(c.action === 'add' ? 'Add it' : 'Change it', () => _answer(c.id, 'accept'), 'active'),
      _btn('Dismiss', () => _answer(c.id, 'dismiss')));
    box.appendChild(row);
  }
}

function _drawChanges() {
  const box = $('infra-changes');
  const list = $('infra-changes-list');
  box.hidden = !_data.changes.length;
  list.replaceChildren();
  const verb = { add: 'added', update: 'changed', remove: 'removed' };
  for (const c of _data.changes) {
    const row = _el('div', 'infra-suggestion');
    const who = c.by === 'apollo' ? 'Apollo' : 'You';
    const what = c.login_changed ? `${c.login_linked ? 'linked a login to' : 'took the login off'}` : c.links_changed ? 'changed what is connected to' : verb[c.action];
    row.appendChild(_el('span', 'infra-grow', `${who} ${what} “${c.name}”${c.more ? ` and ${c.more} inside it` : ''}${c.by === 'apollo' && c.session_id ? ', from a chat' : ''}, ${_when(c.at)}`));
    row.appendChild(c.state === 'undone' ? _el('span', 'infra-hint', 'undone') : _btn('Undo', () => _answer(c.id, 'undo')));
    list.appendChild(row);
  }
}

// ── the drawing ─────────────────────────────────────────────────────────────

function _drawMap() {
  if (!_map) {
    _map = mountMap($('infra-map'), {
      select: (id) => { _open = id; _line = null; _form = null; _drawUnder(); },
      selectLine: (a, b) => { _line = [a, b]; _open = null; _form = null; _drawUnder(); },
      moved: async (places) => {
        for (const [id, [x, y]] of Object.entries(places)) Object.assign(_entry(id) || {}, { x, y });
        _map.draw(_data.entries);
        const r = await _ask('PUT', '/api/infrastructure/positions', { positions: places });
        if (!r.ok) _say(r.sentence, true);
      },
      putInside: async (id, parent, spot) => {
        const e = _entry(id);
        if (!parent) await _ask('PUT', '/api/infrastructure/positions', { positions: { [id]: spot } });
        const r = await _ask('PUT', `/api/infrastructure/${encodeURIComponent(id)}`, { inside: parent });
        if (!r.ok) _map.draw(_data.entries);
        _took(r, { undo: parent ? `Put “${e.name}” inside “${(_entry(parent) || {}).name}”.` : `“${e.name}” stands on its own now.` });
      },
      connected: _connect,
      addAt: (p, prefix) => _add({ at: [p.x, p.y], address: prefix }),
    });
  }
  _map.draw(_data.entries);
  _map.choose(_line ? [..._line].sort().join(' ') : _open);
}

function _drawUnder() {
  const box = $('infra-under');
  const e = _open && _entry(_open);
  const part = _line ? _lineDetails(_line) : e ? _details(e) : null;
  box.replaceChildren(...(part ? [part] : [_el('div', 'infra-hint', 'Drag a thing to move it, or onto another to put it inside. Drag the dot on its edge to something it is connected to. Double-click an empty spot to add something there.')]));
}

function _wide() {
  const card = $('infra-card');
  if (_unwide) { _unwide(); return; }
  // Moved to the page itself: inside Settings a fixed box is held to the
  // window it is in.
  const mark = document.createComment('infra');
  card.replaceWith(mark);
  document.body.appendChild(card);
  card.classList.add('infra-wide');
  card.style.zIndex = topPortalZ();
  const unregister = registerMenuDismiss(() => _unwide && _unwide());
  $('infra-wide').textContent = 'Close';
  _unwide = () => {
    unregister();
    _unwide = null;
    mark.replaceWith(card);
    card.classList.remove('infra-wide');
    card.style.zIndex = '';
    $('infra-wide').textContent = 'Full window';
    _map.fit();
    $('infra-wide').focus();
  };
  _map.fit();
}

async function _savePicture() {
  try {
    const blob = await _map.picture();
    const a = _el('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'infrastructure.png';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  } catch (_) {
    _say('This browser could not make the picture.', true);
  }
}

async function _arrange() {
  const before = Object.fromEntries(_data.entries.filter((e) => Number.isFinite(e.x)).map((e) => [e.id, [e.x, e.y]]));
  const none = Object.fromEntries(_data.entries.map((e) => [e.id, null]));
  const put = async (places) => {
    const r = await _ask('PUT', '/api/infrastructure/positions', { positions: places });
    if (!r.ok) { _say(r.sentence, true); return; }
    for (const [id, p] of Object.entries(places)) Object.assign(_entry(id) || {}, { x: p && p[0], y: p && p[1] });
    _map.draw(_data.entries, { refit: true });
  };
  await put(none);
  if (Object.keys(before).length) uiModule.showToast('Arranged.', { duration: 7000, action: 'Undo', onAction: () => put(before) });
}

// ── the whole panel ─────────────────────────────────────────────────────────

function _render() {
  const any = _data.entries.length > 0;
  if (_open && !_entry(_open)) _open = null;
  if (_form && _form.id && !_entry(_form.id)) _form = null;
  const none = $('infra-empty');
  none.hidden = any || !!_form;
  if (!none.hidden && !none.firstChild) {
    uiModule.renderEmptyState(none, {
      kind: 'empty',
      title: 'Nothing on your map yet',
      message: 'Name your machines, clouds, network gear and services, what runs inside what, and the port each answers on. '
        + 'Then ask Apollo about them by name, such as “is the media server up?”. You can also tell Apollo about them in a chat, and it adds what you said.',
      action: { label: 'Add the first one', onClick: () => _add() },
    });
  }
  $('infra-tools').hidden = !any;
  const map = _view === 'map' && any;
  $('infra-list').hidden = map;
  $('infra-map-box').hidden = !map;
  for (const v of ['list', 'map']) {
    const b = $(`infra-view-${v}`);
    b.classList.toggle('active', _view === v);
    b.setAttribute('aria-pressed', String(_view === v));
  }
  const slot = $('infra-add-form');
  slot.replaceChildren(...(_form && !_form.id ? [_editor(null, _form.preset || {})] : []));
  slot.hidden = !slot.childNodes.length;
  if (map) { _drawMap(); _drawUnder(); } else _drawList();
  _drawSuggestions();
  _drawChanges();
  $('infra-learn').checked = _data.learn !== false;
}

function _setView(v) {
  _view = v;
  try { localStorage.setItem(VIEW_KEY, v); } catch (_) { /* a private window keeps the default */ }
  _render();
}

function _wire() {
  _wired = true;
  try { _view = localStorage.getItem(VIEW_KEY) === 'map' ? 'map' : 'list'; } catch (_) { /* the list */ }
  const kinds = $('infra-kinds');
  KIND_WORDS.forEach((k) => kinds.appendChild(new Option(k, k)));
  $('infra-view-list').addEventListener('click', () => _setView('list'));
  $('infra-view-map').addEventListener('click', () => _setView('map'));
  $('infra-add').addEventListener('click', () => {
    const p = _view === 'map' && _map && _data.entries.length ? _map.middle() : null;
    _add(p ? { at: [Math.round(p.x), Math.round(p.y)] } : {});
  });
  $('infra-check-all').addEventListener('click', () => _check(null));
  $('infra-zoom-in').addEventListener('click', () => _map.zoomBy(1.25));
  $('infra-zoom-out').addEventListener('click', () => _map.zoomBy(0.8));
  $('infra-fit').addEventListener('click', () => _map.fit());
  $('infra-arrange').addEventListener('click', _arrange);
  $('infra-picture').addEventListener('click', _savePicture);
  $('infra-wide').addEventListener('click', _wide);
  $('infra-learn').addEventListener('change', async (ev) => {
    const r = await _ask('PUT', '/api/prefs/infra_learn', { value: ev.target.checked });
    if (!r.ok) { ev.target.checked = !ev.target.checked; _say(r.sentence, true); }
  });
}

export async function open() {
  if (!_wired) _wire();
  const r = await _ask('GET', '/api/infrastructure');
  if (!r.ok) { _say(r.sentence, true); return; }
  _say('');
  _data = r.data;
  _render();
}

export const _test = { state: () => ({ _data, _open, _view, _form }) };
