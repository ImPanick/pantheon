// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2721`, `B2723`, `B2724`. A person's infrastructure to look at and change: the
// machines, clouds, network gear and services they have, what runs inside what,
// and the way to each, as a list or as a drawn map.
//
// The owner, 2026-12-24: "I want users to be able to define their entire
// infrastructure inside of the settings.. annotating endpoints, services within
// it by Port etc.."
//
// One surface in two seats: Settings → My infrastructure (`infrastructure.js`)
// and the Network page (`networkRoom.js`). Each gives it its own elements by
// name (`part`) and, with `hooks`, what it does itself; the map they show is one
// (`infraStore.js`).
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
import { certificate, isMachine, wayInForm } from './infraWayIn.js';
import { changeZone, drawZone, keptOf, mayKeep, putInZone, sure, zoneDetails, zoneForm, zoneLine } from './infraZones.js';
import { consoleFact, hasLine, lineFact } from './infraConsole.js';
import * as Store from './infraStore.js';

const KIND_WORDS = ['internet', 'cloud', 'site', 'firewall', 'router', 'switch', 'wifi', 'server', 'hypervisor',
  'storage', 'vm', 'container', 'database', 'service', 'computer', 'phone', 'camera', 'printer', 'power'];
const VIEW_KEY = 'pantheon-infra-view';

// ── small parts ─────────────────────────────────────────────────────────────

export function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}

export function btn(label, onClick, cls = '') {
  const b = el('button', `memory-toolbar-btn${cls ? ` ${cls}` : ''}`, label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

export function icon(kind) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', 'infra-kind-icon');
  svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', iconPath(kind));
  svg.appendChild(p);
  return svg;
}

export function when(iso) {
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (!Number.isFinite(s)) return '';
  if (s < 90) return 'just now';
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

export function status(e) {
  const st = e.seen && STATES[e.seen.state];
  const n = el('span', `infra-state infra-state-${st ? e.seen.state : 'none'}`, st ? { up: 'Up', error: 'Not right', down: 'Down', blocked: 'Not checked' }[e.seen.state] : 'Not checked');
  if (st) n.title = `${e.seen.said} (${when(e.seen.at)})`;
  return n;
}

export function fact(box, label, value) {
  if (!value) return;
  const line = el('div', 'infra-fact');
  line.append(el('span', 'infra-fact-label', label), typeof value === 'string' ? el('span', '', value) : value);
  box.appendChild(line);
}

export function changeWords(c) {
  const v = c.after || {};
  const bits = [v.address && `at ${v.address}${v.port ? `:${v.port}` : ''}`, !v.address && v.port && `on port ${v.port}`,
    v.inside && `inside ${v.inside}`, v.notes && `note “${v.notes}”`].filter(Boolean).join(', ');
  return bits;
}

/**
 * The surface over `part(name)`, the seat's own elements. `hooks`, all optional:
 *   selected(id | null) · drawn(map) · over(entries) → what is drawn ·
 *   nothing() → nodes shown with nothing chosen · addAt(point, prefix) ·
 *   connectedNowhere(id, point, client)
 */
export function createSurface({ part: $, seat = 'settings', hooks = {} }) {
  const me = {};             // who took a change, for the store
  let _data = Store.current();
  let _wired = false;
  let _map = null;
  let _view = seat === 'page' ? 'map' : 'list';
  let _open = null;          // the entry whose details are open
  let _line = null;          // or the line, `[a, b]`
  let _zone = null;          // or the zone, as the drawing has it (`B2787`)
  let _across = null;        // or the line between two zones, `{a, b, both}` (`B3001`)
  const _backs = [];         // what Undo does for the changes the server keeps no undo of
  let _form = null;          // `{id | null, preset}` while one is being added or edited
  let _unwide = null;
  let _deaf = null;          // stops hearing the store

  /** Take an answer: the new map, or the sentence saying why not. */
  function _took(r, { undo = '' } = {}) {
    if (!r.ok) { _say(r.sentence, true); return false; }
    _say('');
    _have(r.data);
    const words = undo || r.data.done;
    if (words) {
      const change = r.data.change;
      uiModule.showToast(words, change ? { duration: 7000, action: 'Undo', onAction: () => _answer(change, 'undo') } : 3500);
    }
    return true;
  }

  function _say(text, bad = false) {
    const out = $('result');
    out.textContent = text || '';
    out.hidden = !text;
    out.classList.toggle('infra-bad', bad);
  }

  async function _answer(id, verb) {
    _took(await Store.ask('POST', `/api/infrastructure/changes/${encodeURIComponent(id)}/${verb}`));
  }

  async function _check(id) {
    const label = id ? (_entry(id) || {}).name : 'everything';
    _say(`Checking ${label}…`);
    const buttons = document.querySelectorAll('[data-infra-check]');
    buttons.forEach((b) => { b.disabled = true; });
    const r = await Store.ask('POST', '/api/infrastructure/check', id ? { id } : {});
    buttons.forEach((b) => { b.disabled = false; });
    if (!r.ok) { _say(r.sentence, true); return; }
    _have(r.data);
    const n = (s) => r.data.found.filter((f) => f.state === s).length;
    const words = [[n('up'), 'up'], [n('error'), 'not right'], [n('down'), 'down'], [n('blocked'), 'not checked']]
      .filter(([k]) => k).map(([k, w]) => `${k} ${w}`).join(', ');
    _say(id ? '' : `Checked from ${r.data.from}: ${words}.${r.data.left ? ` ${r.data.left} more were left for another check.` : ''}`);
  }

  const _entry = (id) => _data.entries.find((e) => e.id === id);

  // ── undo (`B3001`) ──────────────────────────────────────────────────────────
  //
  // The server keeps a way back from every change to a thing and its lines. A
  // zone, a line between two and where something stands have none there, so this
  // page keeps theirs, each beside the change it came after. Undo takes the
  // newest of the two, so it is always the last thing done.

  const _lastChange = () => _data.changes.find((c) => c.state === 'applied');

  /** Something was done that `back()` undoes; it answers false when it could not. */
  function _keepBack(back) {
    const one = { after: _lastChange()?.id || '', back };
    _backs.push(one);
    if (_backs.length > 100) _backs.shift();
    hooks.drawn?.(_data);
    return async () => {
      const at = _backs.indexOf(one);
      if (at < 0) return;
      _backs.splice(at, 1);
      if (await back() === false) _backs.splice(at, 0, one);
      hooks.drawn?.(_data);
    };
  }

  const _newest = () => { const b = _backs.at(-1); return b && b.after === (_lastChange()?.id || '') ? b : null; };
  const canUndo = () => !!(_newest() || _lastChange());

  let _undoing = false;
  async function undoLast() {
    if (_undoing) return;
    _undoing = true;
    try {
      const b = _newest();
      if (!b) { const c = _lastChange(); if (c) await _answer(c.id, 'undo'); return; }
      _backs.pop();
      if (await b.back() === false) _backs.push(b);
      hooks.drawn?.(_data);
    } finally { _undoing = false; }
  }

  /** Put things where they were, or where they went. False when it was refused. */
  async function _putAt(places) {
    const r = await Store.ask('PUT', '/api/infrastructure/positions', { positions: places });
    if (!r.ok) { _say(r.sentence, true); return false; }
    for (const [id, p] of Object.entries(places)) Object.assign(_entry(id) || {}, { x: p && p[0], y: p && p[1] });
    if (_map) _map.draw(_drawn());
    return true;
  }
  const _where = (ids) => Object.fromEntries(ids.map(_entry).filter(Boolean).map((e) => [e.id, Number.isFinite(e.x) ? [e.x, e.y] : null]));

  // ── the list ────────────────────────────────────────────────────────────────

  function _drawList() {
    const host = $('list');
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
    const row = el('button', `infra-row${_open === e.id ? ' infra-row-open' : ''}`);
    row.type = 'button';
    row.style.setProperty('--infra-depth', Math.min(depth, 8));
    row.setAttribute('aria-expanded', String(_open === e.id));
    row.setAttribute('aria-label', spoken(e));
    row.dataset.infraRow = e.id;
    row.append(icon(e.shown_kind), el('span', 'infra-row-name', e.name), el('span', 'infra-row-where', where(e)));
    if (e.network && !depth) row.appendChild(el('span', 'infra-chip', e.network.name));
    if (e.login) row.appendChild(el('span', 'infra-chip', 'login'));
    row.appendChild(status(e));
    row.addEventListener('click', () => { _open = _open === e.id ? null : e.id; _form = null; _render(); _focusRow(e.id); });
    return row;
  }

  function _focusRow(id) {
    $('list').querySelector(`[data-infra-row="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
  }

  // ── one thing's details, under its row or under the drawing ─────────────────

  function _details(e) {
    const box = el('div', 'infra-details');
    box.setAttribute('role', 'region');
    box.setAttribute('aria-label', e.name);
    if (_form && _form.id === e.id) { box.appendChild(_editor(e)); return box; }
    if (_view === 'map') {
      const head = el('div', 'infra-details-head');
      head.append(icon(e.shown_kind), el('strong', '', e.name), el('span', 'infra-row-where', where(e)), status(e));
      box.appendChild(head);
    }
    if (e.seen) fact(box, 'Last check', `${e.seen.said} Checked ${when(e.seen.at)} from ${e.seen.from || 'your workstation'}.`);
    if (e.inside_names.length) fact(box, 'Runs inside', e.inside_names.join(', in '));
    if (e.drawn || e.network || _myZones().length) fact(box, 'Network', _networkFact(e));
    fact(box, 'Note', e.notes);
    fact(box, 'Login', _loginFact(e));
    if (e.login && e.login.here && e.url.startsWith('https:')) fact(box, 'Certificate', _certFact(e));
    if (e.host || isMachine(e)) fact(box, 'Apollo', _apolloFact(e));
    if (hasLine(e, _data)) fact(box, 'Command line', lineFact(e, _data, { took: _took, cancel: () => _render(), when }));
    if (e.console || (_data.consoles && _data.consoles.marked)) fact(box, 'Console', consoleFact(e, _data, { took: _took, cancel: () => _render(), when }));
    fact(box, 'Connected to', _linksFact(e));
    const acts = el('div', 'infra-acts');
    if (e.at) {
      const b = btn('Check', () => _check(e.id));
      b.dataset.infraCheck = '';
      acts.appendChild(b);
    }
    if (e.url) {
      const a = el('a', 'memory-toolbar-btn infra-open', 'Open');
      a.href = e.url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      acts.appendChild(a);
    }
    acts.append(btn('Edit', () => { _form = { id: e.id }; _render(); }),
      btn('Add inside', () => _add({ inside: e.id })),
      btn('Remove', () => _remove(e), 'infra-remove'));
    box.appendChild(acts);
    return box;
  }

  const _myZones = () => (_data.networks || []).filter((n) => n.yours && n.trust !== 'untrusted');

  /** The network or zone it is in, and a way to put it in another. */
  function _networkFact(e) {
    const words = e.drawn ? `Drawn in ${e.drawn}, ${e.network ? `still in ${e.network.name}` : 'not there yet'}` : e.network ? `${e.network.name}${e.network.trust === 'untrusted' ? ' (untrusted, so nothing here is ever connected to)' : ''}` : 'None';
    const now = e.drawn || (e.network || {}).name;
    const free = _myZones().filter((n) => n.name !== now);
    if (!free.length) return words;
    const wrap = el('span', 'infra-links');
    const pick = el('select', 'settings-select infra-link-pick');
    pick.setAttribute('aria-label', `Put ${e.name} in a zone`);
    pick.append(new Option('Put it in…', ''), ...free.map((n) => new Option(n.name, n.name)));
    if (e.network) pick.appendChild(new Option('None', ':none'));
    pick.addEventListener('change', () => { if (pick.value) _putInZone(e.id, pick.value === ':none' ? '' : pick.value); });
    wrap.append(el('span', '', words), pick);
    return wrap;
  }

  async function _putInZone(id, name, spot) {
    const e = _entry(id);
    const at = spot || (name && _map ? _map.inZone(name) : null);
    const net = e && e.network && _data.networks.find((n) => n.name === e.network.name);
    const was = { zone: (e && e.drawn) || (net && (net.hosts || []).includes(e.at) ? net.name : ''), at: _where([id]) };
    const r = await putInZone(id, name);
    if (!r.ok) { if (_map) _map.draw(_drawn(), { zones: _data.networks }); _say(r.sentence, true); return false; }
    if (at && !e.inside) await Store.ask('PUT', '/api/infrastructure/positions', { positions: { [id]: at } });
    if (at && !e.inside) Object.assign(r.data.entries.find((o) => o.id === id) || {}, { x: at[0], y: at[1] });
    const ok = _took(r);
    if (ok) _keepBack(async () => _took(await putInZone(id, was.zone)) && (!at || e.inside ? true : _putAt(was.at)));
    return ok;
  }

  /** A line between zones, drawn or taken off, and the way back. */
  async function _zoneLine(a, b, on = true) {
    return _tookBack(await zoneLine(a, b, on), () => zoneLine(a, b, !on));
  }

  /** Take an answer whose change is undone by another request, `back`. */
  function _tookBack(r, back) {
    if (!r.ok) { _say(r.sentence, true); return false; }
    _say('');
    _have(r.data);
    const undo = _keepBack(async () => _took(await back()));
    if (r.data.done) uiModule.showToast(r.data.done, { duration: 7000, action: 'Undo', onAction: undo });
    return true;
  }

  function _zonePart() {
    const net = _zone.declared && (_data.networks || []).find((n) => n.name === _zone.name);
    if (net && !(_form && _form.zone)) {
      return zoneDetails(net, _data, {
        took: (r, { back } = {}) => (back ? _tookBack(r, back) : _took(r)),
        edit: () => { _form = { zone: net.name }; _drawUnder(); },
        pick: (id) => { _zone = null; _open = id; _render(); _map?.reveal(id); hooks.selected?.(id); },
        remove: () => _removeZone(net.name),
      });
    }
    if (net) {
      const kept = keptOf(net);
      return zoneForm({ name: net.name, range: net.cidrs.join(' '), kept, choices: mayKeep(net), label: 'Save', page: seat === 'page' }, async (body) => {
        const r = await changeZone(net.name, body);
        if (r.ok) { _zone = { declared: true, name: r.data.zone, key: `n:${r.data.zone}` }; _form = null; _took(r); }
        return r;
      }, () => { _form = null; _drawUnder(); });
    }
    if (_zone.declared || !_data.zones) return _zone.declared ? null : el('div', 'infra-hint', `Things whose addresses start with ${_zone.name.replace(/x$/, '')} Nobody has named this network yet.`);
    // A part of the drawing nobody has named: naming it is all it takes.
    const box = el('div', 'infra-details');
    box.append(el('strong', '', `Name this network`), el('p', 'infra-hint', `These share ${_zone.name}. Named, it is a zone: you say what may talk to it.`),
      zoneForm({ range: _zone.name, kept: 'open', choices: mayKeep({ mine: _data.zones === 'mine' }), label: 'Name it', page: seat === 'page' }, async (body) => {
        const r = await drawZone(body);
        if (r.ok) { _zone = { declared: true, name: r.data.zone, key: `n:${r.data.zone}` }; _took(r); }
        return r;
      }, () => { _zone = null; _render(); }));
    return box;
  }

  /** What Apollo can do on a machine, and the press that lets it in. */
  function _apolloFact(e) {
    const wrap = el('span', 'infra-login');
    const form = () => wrap.replaceChildren(wayInForm(e, _data.logins, { took: _took, cancel: () => _render() }));
    wrap.append(el('span', '', !e.host ? 'Not let in to this machine yet'
      : e.host_changes ? `Can look at this machine, and run ${e.host_root ? 'any command, as root too, in a plan you approve' : 'a command on it when you say yes'}` : 'Can look at this machine and change nothing'),
    btn(e.host ? 'Set up again' : 'Let Apollo in', form));
    return wrap;
  }

  function _certFact(e) {
    const wrap = el('span', 'infra-login');
    wrap.append(btn('Look at it', () => certificate(e, wrap)));
    return wrap;
  }

  function _linksFact(e) {
    const wrap = el('span', 'infra-links');
    for (const l of e.links) {
      const chip = el('span', 'infra-chip infra-link', l.label ? `${l.name} · ${l.label}` : l.name);
      const x = el('button', 'infra-link-x', '×');
      x.type = 'button';
      x.setAttribute('aria-label', `Take off the line to ${l.name}`);
      x.addEventListener('click', () => _disconnect(e.id, l.to));
      chip.appendChild(x);
      wrap.appendChild(chip);
    }
    const free = _data.entries.filter((o) => o.id !== e.id && !e.links.some((l) => l.to === o.id));
    if (free.length) {
      const pick = el('select', 'settings-select infra-link-pick');
      pick.setAttribute('aria-label', `Connect ${e.name} to`);
      pick.appendChild(new Option('Connect to…', ''));
      free.forEach((o) => pick.appendChild(new Option(o.name, o.id)));
      pick.addEventListener('change', () => { if (pick.value) _connect(e.id, pick.value); });
      wrap.appendChild(pick);
    }
    return wrap.childNodes.length ? wrap : null;
  }

  function _loginFact(e) {
    const wrap = el('span', 'infra-login');
    const words = { linked: '', address: ', found by this address', network: ', from its network' };
    if (e.login) {
      wrap.appendChild(el('span', '', `“${e.login.label}” in your vault${words[e.login.how]}`
        + (e.login.here || !e.url ? '' : '. It does not name this address yet')));
    } else {
      wrap.appendChild(el('span', '', e.login_missing ? 'The linked login is no longer in your vault' : 'None'));
    }
    const pick = el('select', 'settings-select infra-login-pick');
    pick.setAttribute('aria-label', `Login for ${e.name}`);
    pick.appendChild(new Option(e.login ? 'Change…' : 'Link one…', ''));
    if (e.url || e.at) pick.appendChild(new Option('New login…', ':new'));
    _data.logins.forEach((l) => pick.appendChild(new Option(l.label, l.id)));
    if ((e.login && e.login.how === 'linked') || e.login_missing) pick.appendChild(new Option('No login', ':none'));
    pick.addEventListener('change', async () => {
      if (pick.value === ':new') { wrap.replaceChildren(_newLogin(e)); wrap.querySelector('input').focus(); return; }
      if (pick.value) _took(await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}/login`, { item: pick.value === ':none' ? '' : pick.value }));
    });
    wrap.appendChild(pick);
    return wrap;
  }

  function _newLogin(e) {
    const form = el('form', 'infra-new-login');
    form.autocomplete = 'off';
    const field = (label, type, name) => {
      const cell = el('label', 'networks-cell');
      const input = el('input', 'settings-select');
      input.type = type;
      input.name = name;
      input.autocomplete = type === 'password' ? 'new-password' : 'off';
      input.spellcheck = false;
      cell.append(el('span', 'networks-cell-label', label), input);
      form.appendChild(cell);
      return input;
    };
    const user = field('User name', 'text', 'infra-user');
    const secret = field('Password', 'password', 'infra-secret');
    const totp = field('One-time code key (optional)', 'password', 'infra-totp');
    const save = btn('Save to vault', () => {});
    save.type = 'submit';
    form.append(save, btn('Cancel', () => _render()));
    form.append(el('span', 'infra-hint', 'Kept in your vault, sealed. Apollo uses it by name and never sees it.'));
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const body = { username: user.value.trim(), secret: secret.value };
      if (totp.value.trim()) body.totp = totp.value.trim();
      secret.value = '';
      totp.value = '';
      _took(await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}/login`, body));
    });
    return form;
  }

  async function _connect(a, b) {
    const r = await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}`, {});
    _took(r, { undo: `Connected ${(_entry(a) || {}).name} and ${(_entry(b) || {}).name}.` });
  }

  /** Take a zone off. Undo draws it again as it was: its range, how it is kept,
   *  what was in it and its lines. */
  async function _removeZone(name) {
    const net = (_data.networks || []).find((n) => n.name === name);
    if (!net || (net.trust === 'out-of-band' && !await sure('out-of-band', 'open', name))) return;
    // Drawn again it would be a trusted one, so this is asked and not undone.
    const once = net.trust === 'untrusted';
    if (once && !await uiModule.styledConfirm(`Nothing is ever connected to on “${name}” because it is untrusted. Taken off, that ends, and it can't be undone here.`,
      { title: `Remove “${name}”`, confirmText: 'Remove', danger: true })) return;
    const from = [...new Set([...(net.from || []), ..._data.networks.filter((n) => (n.to || []).includes(name)).map((n) => n.name)])];
    const was = { name, range: net.cidrs.join(' '), kept: keptOf(net), at: net.at, to: net.to || [], from, things: net.things || [], hosts: net.hosts || [], apollo: !!(net.apart && net.apollo) };
    const r = await Store.ask('POST', '/api/infrastructure/zones/remove', { zone: name });
    if (r.ok) _zone = null;
    if (once ? _took(r) : _tookBack(r, () => drawZone(was))) hooks.selected?.(null);
  }

  /** Take the line between two zones off, both ways when it went both ways. */
  async function _removeAcross({ a, b, both }) {
    const set = async (on) => { const r = await zoneLine(a, b, on); return r.ok && both ? zoneLine(b, a, on) : r; };
    _across = null;
    _tookBack(await set(false), () => set(true));
  }

  function _acrossDetails({ a, b, both }) {
    const box = el('div', 'infra-details');
    box.append(el('strong', '', `${a} – ${b}`),
      el('p', 'infra-hint', both ? `Each may start connections to the other.` : `${a} may start connections to ${b}. Not the other way round.`));
    const acts = el('div', 'infra-acts');
    acts.append(btn('Remove line', () => _removeAcross({ a, b, both }), 'infra-remove'));
    box.appendChild(acts);
    return box;
  }

  async function _disconnect(a, b) {
    if (_line) _line = null;
    _took(await Store.ask('DELETE', `/api/infrastructure/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}`));
  }

  async function _remove(e) {
    const n = inside(_data.entries.map((x) => ({ id: x.id, e: x })), e.id).length - 1;
    if (n && !await uiModule.styledConfirm(`Remove “${e.name}” and the ${n} inside it?`, { title: 'Remove', confirmText: 'Remove', danger: true })) return;
    if (_open === e.id) _open = null;
    _took(await Store.ask('DELETE', `/api/infrastructure/${encodeURIComponent(e.id)}`));
  }

  function _lineDetails([a, b]) {
    const [ea, eb] = [_entry(a), _entry(b)];
    const l = ea && ea.links.find((k) => k.to === b);
    if (!l || !eb) return null;
    const box = el('div', 'infra-details');
    box.appendChild(el('strong', '', `${ea.name} – ${eb.name}`));
    const form = el('form', 'infra-acts');
    const input = el('input', 'settings-select');
    input.value = l.label;
    input.maxLength = 40;
    input.placeholder = 'What joins them, such as 10G fiber or VPN';
    input.setAttribute('aria-label', 'What joins them');
    const save = btn('Save', () => {});
    save.type = 'submit';
    form.append(input, save, btn('Remove line', () => _disconnect(a, b), 'infra-remove'));
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      _took(await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(a)}/links/${encodeURIComponent(b)}`, { label: input.value.trim() }));
    });
    box.appendChild(form);
    return box;
  }

  // ── adding and editing ──────────────────────────────────────────────────────

  function _add(preset = {}) {
    _form = { id: null, preset };
    _line = null;
    _zone = null;
    _render();
    $('add-form').querySelector('input')?.focus();
    $('add-form').scrollIntoView?.({ block: 'nearest' });
  }

  /** The form for one thing. Name and address do; the rest is folded away. */
  function _editor(e, preset = {}) {
    const v = e || preset;
    const form = el('form', 'infra-form');
    form.autocomplete = 'off';
    const cell = (label, input, grow) => {
      const c = el('label', `networks-cell${grow ? ' infra-grow' : ''}`);
      c.append(el('span', 'networks-cell-label', label), input);
      return c;
    };
    const input = (value, placeholder = '', max = 200) => {
      const i = el('input', 'settings-select');
      Object.assign(i, { type: 'text', value: value ?? '', placeholder, maxLength: max, autocomplete: 'off', spellcheck: false });
      return i;
    };
    const name = input(v.name, 'What you call it', 60);
    name.required = true;
    const address = input(v.address, 'IP, host name or a pasted link');
    const port = input(v.port, 'Port', 5);
    port.inputMode = 'numeric';
    port.classList.add('infra-port');
    const parent = el('select', 'settings-select');
    parent.appendChild(new Option('Nothing, it stands on its own', ''));
    const without = e ? new Set(inside(_data.entries.map((x) => ({ id: x.id, e: x })), e.id)) : new Set();
    for (const o of _data.entries) {
      if (!without.has(o.id)) parent.appendChild(new Option([...o.inside_names].reverse().concat(o.name).join(' › '), o.id));
    }
    parent.value = v.inside || '';
    const kind = input(v.kind, e ? e.shown_kind : 'server, router, cloud… or your own word', 30);
    kind.setAttribute('list', 'infra-kinds');
    const scheme = el('select', 'settings-select');
    [['', 'Find out when checked'], ['https', 'A web page, https'], ['http', 'A web page, http'],
      ['tcp', 'Not a web page (TCP)'], ['udp', 'Not a web page (UDP)']].forEach(([k, w]) => scheme.appendChild(new Option(w, k)));
    scheme.value = v.scheme || '';
    const path = input(v.path, '/health');
    const notes = input(v.notes, 'Anything Apollo should know about it', 500);
    const line = el('div', 'infra-form-line');
    line.append(cell('Name', name, true), cell('Address', address, true), cell('Port', port), cell('Runs inside', parent, true));
    const more = el('details', 'infra-more');
    const moreLine = el('div', 'infra-form-line');
    moreLine.append(cell('What it is', kind, true), cell('It answers as', scheme, true), cell('Page that says it is well', path, true), cell('Note', notes, true));
    more.append(el('summary', '', 'More'), moreLine);
    more.open = !!(e && (e.kind || e.scheme || e.path || e.notes));
    const acts = el('div', 'infra-acts');
    const save = btn(e ? 'Save' : 'Add it', () => {}, 'active');
    save.type = 'submit';
    acts.append(save, btn('Cancel', () => { _form = null; _render(); }));
    form.append(line, more, acts);
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const typed = address.value.trim();
      // A pasted link carries its own port, page and way of answering; a field
      // the person also filled wins (`infra.clean`).
      const body = { name: name.value.trim(), address: typed, port: port.value.trim(), inside: parent.value,
        kind: kind.value.trim(), scheme: scheme.value, path: path.value.trim(), notes: notes.value.trim() };
      if (e) {
        if (_took(await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}`, body))) { _form = null; _render(); }
        return;
      }
      if (preset.at) body.at = preset.at;
      const r = await Store.ask('POST', '/api/infrastructure', body);
      if (r.ok) { _form = null; _open = r.data.entry; }
      _took(r, { undo: r.ok ? `Added “${body.name}”.` : '' });
    });
    return form;
  }

  // ── what waits, and what changed ────────────────────────────────────────────

  function _drawSuggestions() {
    const box = $('suggestions');
    box.replaceChildren();
    box.hidden = !_data.suggestions.length;
    if (box.hidden) return;
    box.appendChild(el('div', 'infra-fact-label', 'Apollo suggests these. It did not hear them from you, so they wait here.'));
    for (const c of _data.suggestions) {
      const row = el('div', 'infra-suggestion');
      row.append(el('span', 'infra-grow', `${c.action === 'add' ? 'Add' : 'Change'} “${c.name}” ${changeWords(c)}`),
        btn(c.action === 'add' ? 'Add it' : 'Change it', () => _answer(c.id, 'accept'), 'active'),
        btn('Dismiss', () => _answer(c.id, 'dismiss')));
      box.appendChild(row);
    }
  }

  function _drawChanges() {
    const box = $('changes');
    const list = $('changes-list');
    box.hidden = !_data.changes.length;
    list.replaceChildren();
    const verb = { add: 'added', update: 'changed', remove: 'removed' };
    for (const c of _data.changes) {
      const row = el('div', 'infra-suggestion');
      const who = c.by === 'apollo' ? 'Apollo' : 'You';
      const what = c.login_changed ? `${c.login_linked ? 'linked a login to' : 'took the login off'}` : c.links_changed ? 'changed what is connected to' : verb[c.action];
      row.appendChild(el('span', 'infra-grow', `${who} ${what} “${c.name}”${c.more ? ` and ${c.more} inside it` : ''}${c.by === 'apollo' && c.session_id ? ', from a chat' : ''}, ${when(c.at)}`));
      row.appendChild(c.state === 'undone' ? el('span', 'infra-hint', 'undone') : btn('Undo', () => _answer(c.id, 'undo')));
      list.appendChild(row);
    }
  }

  // ── the drawing ─────────────────────────────────────────────────────────────

  function _drawMap() {
    if (!_map) {
      _map = mountMap($('map'), {
        select: (id) => { _open = id; _line = null; _zone = null; _across = null; _form = null; _drawUnder(); hooks.selected?.(id); },
        selectZone: (z) => { _zone = z; _open = null; _line = null; _across = null; _form = null; _drawUnder(); hooks.selected?.(null, z.name); },
        selectZoneLine: (l) => { _across = l; _open = null; _line = null; _zone = null; _form = null; _drawUnder(); hooks.selected?.(null, '', true); },
        removeLine: (a, b) => _disconnect(a, b),
        removeZone: (z) => _removeZone(z.name),
        removeZoneLine: (l) => _removeAcross(l),
        zoneLine: (a, b) => _zoneLine(a, b),
        zoneMoved: async (name, at) => {
          const was = (_data.networks.find((n) => n.name === name) || {}).at;
          const r = await changeZone(name, { at });
          if (!_took(r)) { _map.draw(_drawn(), { zones: _data.networks }); return; }
          if (was) _keepBack(async () => _took(await changeZone(name, { at: was })));
        },
        putInZone: _putInZone,
        selectLine: (a, b) => { _line = [a, b]; _open = null; _zone = null; _across = null; _form = null; _drawUnder(); hooks.selected?.(null, '', true); },
        moved: async (places) => {
          const was = _where(Object.keys(places));
          for (const [id, [x, y]] of Object.entries(places)) Object.assign(_entry(id) || {}, { x, y });
          _map.draw(_drawn());
          if (await _putAt(places)) _keepBack(() => _putAt(was));
        },
        putInside: async (id, parent, spot) => {
          const e = _entry(id);
          if (!parent) await Store.ask('PUT', '/api/infrastructure/positions', { positions: { [id]: spot } });
          const r = await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(id)}`, { inside: parent });
          if (!r.ok) _map.draw(_drawn());
          _took(r, { undo: parent ? `Put “${e.name}” inside “${(_entry(parent) || {}).name}”.` : `“${e.name}” stands on its own now.` });
        },
        connected: _connect,
        connectedNowhere: hooks.connectedNowhere,
        edit: (id) => { _open = id; _line = null; _zone = null; _form = { id }; _render(); hooks.selected?.(id); $('under').querySelector('input')?.focus(); },
        remove: (id) => { const e = _entry(id); if (e) _remove(e); },
        addAt: hooks.addAt || ((p, prefix) => _add({ at: [p.x, p.y], address: prefix })),
      }, { wheel: seat === 'page' });
    }
    _map.draw(_drawn(), { zones: _data.networks });
    _map.choose(_line ? [..._line].sort().join(' ') : _across ? _map.zoneLineKey(_across) : _zone ? _zone.key : _open);
  }

  /** What is drawn: the map, and what the page puts over it (a plan's own
   *  boxes and marks, `infraPlan.js`). */
  const _drawn = () => (hooks.over ? hooks.over(_data.entries) : _data.entries);

  function _drawUnder() {
    const box = $('under');
    const e = _open && _entry(_open);
    const part = _zone ? _zonePart() : _across ? _acrossDetails(_across) : _line ? _lineDetails(_line) : e ? _details(e) : null;
    box.replaceChildren(...(part ? [part] : hooks.nothing ? hooks.nothing() : [el('div', 'infra-hint', 'Drag a thing to move it, or onto another to put it inside. Drag the dot on its edge to something it is connected to. Double-click an empty spot to add something there.')]));
  }

  function _wide() {
    const card = $('card');
    if (_unwide) { _unwide(); return; }
    // Moved to the page itself: inside Settings a fixed box is held to the
    // window it is in.
    const mark = document.createComment('infra');
    card.replaceWith(mark);
    document.body.appendChild(card);
    card.classList.add('infra-wide');
    card.style.zIndex = topPortalZ();
    const unregister = registerMenuDismiss(() => _unwide && _unwide());
    $('wide').textContent = 'Close';
    _unwide = () => {
      unregister();
      _unwide = null;
      mark.replaceWith(card);
      card.classList.remove('infra-wide');
      card.style.zIndex = '';
      $('wide').textContent = 'Full window';
      _map.fit();
      $('wide').focus();
    };
    _map.fit();
  }

  async function _savePicture() {
    try {
      const blob = await _map.picture();
      const a = el('a');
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
      const r = await Store.ask('PUT', '/api/infrastructure/positions', { positions: places });
      if (!r.ok) { _say(r.sentence, true); return false; }
      for (const [id, p] of Object.entries(places)) Object.assign(_entry(id) || {}, { x: p && p[0], y: p && p[1] });
      _map.draw(_drawn(), { refit: true });
      return true;
    };
    await put(none);
    if (Object.keys(before).length) uiModule.showToast('Arranged.', { duration: 7000, action: 'Undo', onAction: _keepBack(() => put(before)) });
  }

  /** Draw again what is over the map, without asking for the map again. */
  const redraw = () => { if (_map && _view === 'map') _map.draw(_drawn()); };

  // ── the whole surface ───────────────────────────────────────────────────────

  function _drawEmpty(any) {
    const none = $('empty');
    none.hidden = any || !!_form;
    if (none.hidden || none.firstChild) return;
    uiModule.renderEmptyState(none, {
      kind: 'empty',
      title: 'Nothing on your map yet',
      message: 'Name your machines, clouds, network gear and services, what runs inside what, and the port each answers on. '
        + 'Then ask Apollo about them by name, such as “is the media server up?”. You can also tell Apollo about them in a chat, and it adds what you said.',
      action: { label: 'Add the first one', onClick: () => _add() },
    });
  }

  function _drawPanel(any) {
    _drawEmpty(any);
    $('tools').hidden = !any;
    const map = _view === 'map' && any;
    $('list').hidden = map;
    $('map-box').hidden = !map;
    for (const v of ['list', 'map']) {
      const b = $(`view-${v}`);
      b.classList.toggle('active', _view === v);
      b.setAttribute('aria-pressed', String(_view === v));
    }
    const slot = $('add-form');
    slot.replaceChildren(...(_form && !_form.id ? [_editor(null, _form.preset || {})] : []));
    slot.hidden = !slot.childNodes.length;
    $('learn').checked = _data.learn !== false;
    if (!map) _drawList();
    return map;
  }

  function _render() {
    if (_open && !_entry(_open)) _open = null;
    if (_form && _form.id && !_entry(_form.id)) _form = null;
    if (_across) {
      const goes = (x, y) => (_data.networks || []).some((n) => n.name === x && (n.to || []).includes(y));
      _across = goes(_across.a, _across.b) ? { ..._across, both: goes(_across.b, _across.a) } : null;
    }
    if (_zone && _zone.declared && !(_data.networks || []).some((n) => n.name === _zone.name)) _zone = null;
    const map = seat === 'page' || _drawPanel(_data.entries.length > 0);
    if (map) { _drawMap(); _drawUnder(); }
    _drawSuggestions();
    _drawChanges();
    hooks.drawn?.(_data);
  }

  /** The answer to a change of this seat's: the whole map again. */
  function _have(map) {
    if (!Array.isArray(map.entries)) { _render(); return; }
    _stand(map);
    _data = map;
    Store.take(map, me);
    _render();
  }

  /** A change from somewhere else (the other seat, a chat, Apollo at work). What
   *  the person is typing here is never drawn over: it shows with the next one. */
  /** Each network with how it stands (`B2788`), for the drawing to say. */
  function _stand(map) {
    for (const n of map.networks || []) n.stand = (((map.drawing || {}).stands || {})[n.name] || {}).state || '';
  }

  function _hear(map) {
    _stand(map);
    _data = map;
    const typing = _form || $('under').contains(document.activeElement) && /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName);
    if (!typing) _render();
    else if (seat === 'page') { _drawMap(); hooks.drawn?.(_data); }
  }

  function _setView(v) {
    _view = v;
    try { localStorage.setItem(VIEW_KEY, v); } catch (_) { /* a private window keeps the default */ }
    _render();
  }

  function _wire() {
    _wired = true;
    _deaf = Store.listen(me, _hear);
    const kinds = $('kinds');
    if (!kinds.firstChild) KIND_WORDS.forEach((k) => kinds.appendChild(new Option(k, k)));
    $('check-all').addEventListener('click', () => _check(null));
    $('zoom-in').addEventListener('click', () => _map.zoomBy(1.25));
    $('zoom-out').addEventListener('click', () => _map.zoomBy(0.8));
    $('fit').addEventListener('click', () => _map.fit());
    $('arrange').addEventListener('click', _arrange);
    $('picture').addEventListener('click', _savePicture);
    if (seat === 'page') return;
    try { _view = localStorage.getItem(VIEW_KEY) === 'map' ? 'map' : 'list'; } catch (_) { /* the list */ }
    $('view-list').addEventListener('click', () => _setView('list'));
    $('view-map').addEventListener('click', () => _setView('map'));
    $('add').addEventListener('click', () => {
      const p = _view === 'map' && _map && _data.entries.length ? _map.middle() : null;
      _add(p ? { at: [Math.round(p.x), Math.round(p.y)] } : {});
    });
    $('wide').addEventListener('click', _wide);
    // `B2724`. The same map on a page of its own.
    $('page').addEventListener('click', () => {
      import('./networkPage.js').then((m) => m.networkPage().go()).catch(() => { window.location.hash = '#/network'; });
      import('./settings.js?v=20261009census').then((m) => m.close()).catch(() => { /* the page is under it */ });
    });
    $('learn').addEventListener('change', async (ev) => {
      const r = await Store.ask('PUT', '/api/prefs/infra_learn', { value: ev.target.checked });
      if (!r.ok) { ev.target.checked = !ev.target.checked; _say(r.sentence, true); }
    });
  }

  async function open() {
    if (!_wired) _wire();
    const r = await Store.ask('GET', '/api/infrastructure');
    if (!r.ok) { _say(r.sentence, true); return; }
    _say('');
    _have(r.data);
  }

  /** The map as it is now, without drawing over what the person is typing. */
  async function refresh() {
    const r = await Store.ask('GET', '/api/infrastructure');
    if (!r.ok || JSON.stringify(r.data) === JSON.stringify(_data)) return;
    Store.take(r.data, me);
    _hear(r.data);
  }

  return {
    open, refresh, redraw, close: () => _deaf?.(), took: _took, say: _say, answer: _answer, connect: _connect,
    entry: _entry, map: () => _map, chosen: () => _open,
    select: (id) => { _open = id; _line = null; _zone = null; _across = null; _form = null; _render(); hooks.selected?.(id); },
    selectZone: (name) => { _zone = { declared: true, name, key: `n:${name}` }; _open = null; _line = null; _across = null; _form = null; _render(); hooks.selected?.(null, name); },
    /** Is a part chosen, or a form open for one? */
    picked: () => !!(_open || _line || _zone || _across || _form),
    keepBack: _keepBack, canUndo, undoLast,
  };
}

export default { createSurface };
