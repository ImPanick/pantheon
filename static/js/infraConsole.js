// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2794`, `B2795`. A thing's console on the Network page: how it is reached,
// *Try it*, and a person at it. The way back in when everything else is down, so
// it is an admin's, and off until Settings → Networks turns it on.
//
// Nothing here says what may be typed: every line goes to the server, which
// answers with the screen, or with what to know before a line that is no look is
// entered (`src/consoles.py`). What a device shows is drawn as text and is never
// anything else.

import * as Store from './infraStore.js';

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _btn(label, fn, cls = '') {
  const b = _el('button', `memory-toolbar-btn${cls ? ` ${cls}` : ''}`, label);
  b.type = 'button';
  b.addEventListener('click', fn);
  return b;
}

function _field(label, input) {
  const cell = _el('label', 'networks-cell');
  cell.append(_el('span', 'networks-cell-label', label), input);
  return cell;
}

function _input(type, value = '', extra = {}) {
  const i = _el('input', 'settings-select');
  Object.assign(i, { type, value, spellcheck: false, autocomplete: 'off', ...extra });
  return i;
}

function _select(options, value) {
  const s = _el('select', 'settings-select');
  options.forEach(([k, words]) => s.appendChild(new Option(words, k)));
  s.value = options.some(([k]) => String(k) === String(value)) ? value : options[0][0];
  return s;
}

function _tick(words, checked) {
  const label = _el('label', 'hosts-check');
  const box = _el('input');
  Object.assign(box, { type: 'checkbox', checked: !!checked });
  label.append(box, _el('span', '', words));
  return { label, box };
}

const FAMILY = [['show', 'show … (most switches, routers and firewalls)'], ['display', 'display …'], ['get', 'get …'],
  ['print', '/… print'], ['unix', 'A Linux or Unix shell'], ['bmc', 'A server’s management controller'],
  ['other', 'Something else, or a menu']];
const APOLLO = [['look', 'Look, when I ask'], ['change', 'Look, and make changes rehearsed on a spare'], ['nothing', 'Nothing']];
const MAY = { look: 'Apollo may look there.', change: 'Apollo may look, and change it once rehearsed on a spare.', nothing: 'Apollo stays off it.' };


/** The line in a thing's details. `api`: `took(answer)`, `cancel()`, `when(iso)`. */
export function consoleFact(e, data, api) {
  const box = _el('div', 'infra-console');
  const c = e.console;
  const why = data.consoles ? data.consoles.why : '';
  const say = _el('p', 'infra-hint');
  say.setAttribute('role', 'status');
  const form = () => box.replaceChildren(_form(e, data, api));
  if (!c) {
    box.append(_el('span', '', why || 'Not set up'));
    if (!why) box.append(_btn('Set it up', form));
    return box;
  }
  const known = ['model', 'version', 'serial'].filter((k) => c.facts[k]).map((k) => c.facts[k]).join(', ');
  box.append(_el('span', 'infra-grow', `${c.says[0].toUpperCase()}${c.says.slice(1)}. ${c.tested_at ? `Answered ${api.when(c.tested_at)}${known ? `: ${known}` : ''}. ${MAY[c.apollo]}` : 'Not tried yet.'}${c.twin ? ' It is a spare to rehearse on.' : ''}`));
  if (!data.consoles) return box;
  if (why) box.append(_el('span', 'infra-hint', why));
  const acts = _el('div', 'infra-acts');
  const attempt = _btn('Try it', async () => {
    attempt.disabled = true;
    say.textContent = 'Signing in, asking what it is, and signing out…';
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/console/try`);
    attempt.disabled = false;
    if (r.ok) api.took(r);
    else say.textContent = r.sentence;
  }, c.tested_at ? '' : 'active');
  if (!why) acts.append(_btn('Open', () => _open(e, api)), attempt);
  acts.append(_btn('Settings', form));
  box.append(acts, say);
  return box;
}

// ── the command line of a switch, router or firewall, on an ordinary network (`B2912`)

const GEAR = ['switch', 'router', 'firewall', 'wifi'];
const LINE_APOLLO = [['change', 'Look, and change it when you press Go'], ['look', 'Look, when I ask'], ['nothing', 'Nothing']];
const LINE_MAY = { look: 'Apollo may look there.', change: 'Apollo may look, and change it once you press Go.', nothing: 'Apollo stays off it.' };

/** Whether a thing is one that may be spoken to by a command line alone. */
export const hasLine = (e, data) => !!e.cli || !!(data.consoles && e.at && GEAR.includes(e.shown_kind) && !(e.network && ['out-of-band', 'untrusted'].includes(e.network.trust)));

export function lineFact(e, data, api) {
  const box = _el('div', 'infra-console');
  const c = e.cli;
  const url = `/api/infrastructure/${encodeURIComponent(e.id)}/line`;
  const say = _el('p', 'infra-hint');
  say.setAttribute('role', 'status');
  const form = () => box.replaceChildren(_lineForm(e, data, api, url));
  if (!c) {
    box.append(_el('span', '', 'For one with no web API: Apollo signs in over SSH.'), _btn('Set it up', form));
    return box;
  }
  const known = [c.maker, c.facts.model, c.facts.version].filter(Boolean).join(', ');
  const back = c.apollo !== 'change' || !c.tested_at ? '' : !c.changes ? ' Pantheon does not know how to change it safely, so it only looks.'
    : c.timer ? ` A change puts itself back after ${c.timer} minutes if Pantheon can’t get in again.` : ` ${c.no_timer || 'It has no timer that puts a change back, so one that cuts Pantheon off stays until it restarts.'}`;
  box.append(_el('span', 'infra-grow', c.tested_at ? `Answered ${api.when(c.tested_at)}${known ? `: ${known}` : ''}. ${LINE_MAY[c.apollo]}${back}` : 'Not tried yet.'));
  if (!data.consoles) return box;
  const acts = _el('div', 'infra-acts');
  const attempt = _btn('Try it', async () => {
    attempt.disabled = true;
    say.textContent = 'Signing in, asking what it is, and signing out…';
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/line/try`);
    attempt.disabled = false;
    if (r.ok) api.took(r);
    else say.textContent = r.sentence;
  }, c.tested_at ? '' : 'active');
  const copies = _el('ul', 'infra-copies');
  const shown = async (body) => {
    say.textContent = body.now ? 'Signing in and reading its configuration…' : '';
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/line/copies`, body);
    say.textContent = r.ok ? '' : r.sentence;
    if (!r.ok) return;
    copies.replaceChildren(...r.data.copies.slice(0, COPIES_SHOWN).map((k) => {
      const row = _el('li', '');
      row.append(_el('span', 'infra-grow', `${api.when(k.at)}, ${k.why}`), _btn('Save as a file', async () => {
        const got = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/line/copies`, { id: k.id });
        if (got.ok) _download(got.data);
        else say.textContent = got.sentence;
      }));
      return row;
    }), _btn('Take one now', () => shown({ now: true })));
  };
  acts.append(attempt, _btn('Settings', form));
  if (c.tested_at) acts.append(_btn('Copies of its configuration', () => (copies.firstChild ? copies.replaceChildren() : shown({}))));
  box.append(acts, say, copies);
  return box;
}

const COPIES_SHOWN = 12;

/** Straight to a file: it holds password hashes, so it is not put on the page. */
function _download({ name, text }) {
  const a = _el('a', '');
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain' }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/** Its port and what Apollo may do. What kind it is, its own prompt says. */
function _lineForm(e, data, { took, cancel }, url) {
  const box = _el('form', 'infra-way-in');
  box.autocomplete = 'off';
  const c = e.cli || {};
  const old = data.consoles.old_gear;
  const port = _input('number', c.port || '', { min: 1, max: 65535, placeholder: '22' });
  port.classList.add('infra-port');
  const apollo = _select(LINE_APOLLO, c.apollo || 'change');
  const classical = _tick('It has no post-quantum SSH. Use an older key exchange for this one', c.classical);
  classical.label.hidden = !old;
  const copies = _tick('Keep a copy of its configuration each night, sealed here', !e.cli || c.copies);
  const line = _el('div', 'infra-form-line');
  line.append(_field('SSH port', port), _field('Apollo may', apollo));
  const next = _el('div', 'infra-way-in-next');
  const say = _el('p', 'infra-hint');
  say.setAttribute('role', 'status');
  const go = _btn('', () => {}, 'active');
  go.type = 'submit';
  let key = '';
  const kept = () => c.host_key && (c.port || 22) === (Number(port.value) || 22);
  const shape = () => { go.textContent = key || kept() ? 'Save and try it' : 'Next'; };
  port.addEventListener('input', () => { key = ''; next.replaceChildren(); shape(); });
  box.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    go.disabled = true;
    if (!key && !kept()) {
      say.textContent = 'Asking it for its SSH key…';
      const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/line/keys`, { port: Number(port.value) || 22 });
      go.disabled = false;
      if (!r.ok) { say.textContent = r.sentence; return; }
      say.textContent = '';
      const got = r.data.keys.find((k) => k.key.startsWith('ssh-ed25519')) || r.data.keys[0];
      key = got.key;
      const shown = _el('p', 'infra-way-in-key', 'It showed this key: ');
      shown.append(_el('code', '', got.fingerprint), '. Its own command line shows the same, if this is yours. Saving trusts it.');
      next.replaceChildren(shown);
      shape();
      return;
    }
    const saved = await Store.ask('PUT', url, { port: Number(port.value) || 22, apollo: apollo.value, host_key: key, classical: classical.box.checked && !!old, copies: copies.box.checked });
    if (!saved.ok) { go.disabled = false; say.textContent = saved.sentence; return; }
    say.textContent = 'Kept. Signing in, asking what it is, and signing out…';
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/line/try`);
    took(r.ok ? r : saved);
    if (!r.ok) took(r);
  });
  const acts = _el('div', 'infra-acts');
  acts.append(go, _btn('Cancel', cancel));
  if (e.cli) acts.append(_btn('Forget it', async () => { took(await Store.ask('DELETE', url)); }, 'infra-remove'));
  box.append(line, copies.label, classical.label, ...(e.login ? [] : [_el('p', 'infra-hint', 'Link its login first, a line above: Pantheon signs in with it, and Apollo never sees it.')]), next, say, acts);
  shape();
  return box;
}

/** How it is reached: one question at a time that has an answer already. */
function _form(e, data, { took, cancel }) {
  const box = _el('form', 'infra-way-in');
  box.autocomplete = 'off';
  const c = e.console || {};
  const { ports, bauds, old_gear: old } = data.consoles;
  const oob = new Set(data.networks.filter((n) => n.trust === 'out-of-band').map((n) => n.name));
  const servers = data.entries.filter((o) => o.at && o.network && oob.has(o.network.name));
  const mine = servers.some((s) => s.id === e.id);
  const ways = [...(servers.length ? [['ssh', 'SSH, on the out-of-band network']] : []), ...(ports.length ? [['serial', 'A serial cable on this machine']] : []),
    ...(servers.length && old === 'clear' ? [['clear', 'Telnet, readable on that network']] : [])];
  if (!ways.length) {
    box.append(_el('p', '', 'There is no way to it yet. Add its console server, or the management controller of a server, to the map with an address in your out-of-band network, or plug a serial cable into the machine Pantheon runs on.'),
      _btn('Close', cancel));
    return box;
  }
  const way = _select(ways, c.way);
  const via = _select(servers.map((s) => [s.id, s.id === e.id ? `${s.name} itself` : s.name]), c.via || (mine ? e.id : ''));
  const port = _input('number', c.port || '', { min: 1, max: 65535 });
  port.classList.add('infra-port');
  const device = _select(ports.length ? ports.map((p) => [p, p.split('/').pop()]) : [['', '']], c.device);
  const baud = _select(bauds.map((b) => [b, `${b} baud`]), c.baud || 9600);
  const family = _select(FAMILY, c.family);
  const apollo = _select(APOLLO, c.apollo);
  const here = _select([['', 'Pick it…'], ...data.entries.filter((o) => o.id !== e.id).map((o) => [o.id, o.name])], c.from || (data.entries.find((o) => (o.console || {}).from) || { console: {} }).console.from);
  const twin = _tick('This one is a spare. Changes to others like it may be rehearsed on it', c.twin);
  const suffix = _input('text', c.suffix || '', { placeholder: ':port03', maxLength: 64 });
  const first = _input('text', c.first || '', { placeholder: 'connect port 3', maxLength: 200 });
  const open = _tick('It never asks for a login', c.open_prompt);
  const classical = _tick('It has no post-quantum SSH. Use an older key exchange for this one', c.classical);
  const line = _el('div', 'infra-form-line');
  const [viaF, portF, devF, baudF] = [_field('Through', via), _field('Port', port), _field('Cable', device), _field('Speed', baud)];
  line.append(_field('Reached by', way), viaF, portF, devF, baudF);
  const hereF = _field('Pantheon runs on', here);
  const line2 = _el('div', 'infra-form-line');
  line2.append(_field('It looks with', family), _field('Apollo may', apollo), hereF);
  const more = _el('details', 'infra-more');
  const moreLine = _el('div', 'infra-form-line');
  const sufF = _field('After the user name', suffix);
  moreLine.append(sufF, _field('Typed first', first));
  more.open = !!(c.suffix || c.first || c.open_prompt || c.classical);
  more.append(_el('summary', '', 'More'), moreLine, open.label, classical.label);
  const say = _el('p', 'infra-hint');
  say.setAttribute('role', 'status');
  const next = _el('div', 'infra-way-in-next');
  const go = _btn('', () => {}, 'active');
  go.type = 'submit';

  let key = '';
  const shape = () => {
    const w = way.value;
    [viaF, portF].forEach((f) => { f.hidden = w === 'serial'; });
    [devF, baudF].forEach((f) => { f.hidden = w !== 'serial'; });
    port.placeholder = w === 'clear' ? '23' : '22';
    sufF.hidden = classical.label.hidden = w !== 'ssh';
    classical.label.hidden = w !== 'ssh' || !old;
    hereF.hidden = apollo.value !== 'change';
    [...apollo.options].forEach((o) => { if (o.value === 'change') o.disabled = family.value !== 'show' || w === 'clear' || (w === 'ssh' && via.value === e.id && !first.value.trim()); });
    if (apollo.selectedOptions[0].disabled) { apollo.value = 'look'; hereF.hidden = true; }
    twin.label.hidden = family.value !== 'show';
    // The key kept is that of one server and port; another is looked at again.
    const kept = c.way === 'ssh' && c.host_key && c.via === via.value && (c.port || 22) === (Number(port.value) || 22);
    go.textContent = w === 'ssh' && !kept && !key ? 'Next' : 'Save and try it';
    go.dataset.look = String(w === 'ssh' && !kept && !key);
  };
  [way, via, port, family, apollo, first].forEach((i) => i.addEventListener('input', () => {
    if ([way, via, port].includes(i)) { key = ''; next.replaceChildren(); }
    shape();
  }));

  box.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    go.disabled = true;
    if (go.dataset.look === 'true') {
      say.textContent = 'Asking it for its SSH key…';
      const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/console/keys`, { via: via.value, port: Number(port.value) || 22 });
      go.disabled = false;
      if (!r.ok) { say.textContent = r.sentence; return; }
      say.textContent = '';
      const got = r.data.keys.find((k) => k.key.startsWith('ssh-ed25519')) || r.data.keys[0];
      key = got.key;
      const shown = _el('p', 'infra-way-in-key', 'It showed this key: ');
      shown.append(_el('code', '', got.fingerprint), '. Its own page or menu shows the same, if this is yours. Saving trusts it.');
      next.replaceChildren(shown);
      shape();
      return;
    }
    const body = { way: way.value, family: family.value, apollo: apollo.value, open_prompt: open.box.checked, first: first.value,
      twin: twin.box.checked && !twin.label.hidden, from: here.value };
    if (way.value === 'serial') Object.assign(body, { device: device.value, baud: Number(baud.value) });
    else Object.assign(body, { via: via.value, port: Number(port.value) || null });
    if (way.value === 'ssh') Object.assign(body, { suffix: suffix.value, classical: classical.box.checked && !!old, host_key: key });
    const kept = await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(e.id)}/console`, body);
    if (!kept.ok) { go.disabled = false; say.textContent = kept.sentence; return; }
    say.textContent = 'Kept. Signing in, asking what it is, and signing out…';
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/console/try`);
    took(r.ok ? r : kept);
    if (!r.ok) took(r);
  });

  const acts = _el('div', 'infra-acts');
  acts.append(go, _btn('Cancel', cancel));
  if (e.console) acts.append(_btn('Forget console', async () => { took(await Store.ask('DELETE', `/api/infrastructure/${encodeURIComponent(e.id)}/console`)); }, 'infra-remove'));
  const login = e.login ? null : _el('p', 'infra-hint', 'Link its login first, a line above: Pantheon signs in with it, and Apollo never sees it.');
  box.append(line, line2, twin.label, more, ...(login ? [login] : []), next, say, acts);
  shape();
  return box;
}

/** A person at the console: the screen, one line at a time, and out again. */
async function _open(e, api) {
  const box = _el('dialog', 'infra-console-open');
  box.setAttribute('aria-label', `The console of ${e.name}`);
  const screen = _el('pre', 'infra-console-screen');
  Object.assign(screen, { tabIndex: 0 });
  screen.setAttribute('role', 'log');
  screen.setAttribute('aria-label', 'What it shows');
  const say = _el('div', 'infra-console-say');
  say.setAttribute('role', 'status');
  const form = _el('form', 'infra-console-line');
  const input = _input('text', '', { maxLength: 1000, placeholder: 'Type a line' });
  input.setAttribute('aria-label', 'A line to type');
  const enter = _btn('Enter', () => {}, 'active');
  enter.type = 'submit';
  form.append(input, enter);
  const signIn = _btn('Sign in for me', () => send('sign-in'));
  signIn.hidden = true;
  const close = _btn('Close', () => box.close());
  const acts = _el('div', 'infra-acts');
  acts.append(signIn, ...[['Ctrl+C', 'ctrl-c'], ['Ctrl+Z', 'ctrl-z'], ['Space', 'space'], ['q', 'q']].map(([words, key]) => _btn(words, () => send('type', { key }))), close);
  const head = _el('div', 'infra-details-head');
  head.append(_el('strong', '', e.name), _el('span', 'infra-hint', e.console.says));
  box.append(head, screen, say, form, acts);
  document.body.appendChild(box);
  try { box.showModal(); } catch (_) { box.setAttribute('open', ''); }
  say.textContent = 'Opening…';

  let timer = 0;
  let over = false;
  let busy = false;
  const stop = () => { over = true; clearTimeout(timer); };
  // However it is closed, it is signed out of.
  box.addEventListener('close', async () => { stop(); box.remove(); await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/console/close`); api.cancel(); });
  const draw = (r) => {
    if (!r.ok) { stop(); say.textContent = r.sentence; [...form.elements, ...acts.children].forEach((b) => { b.disabled = b !== close; }); return; }
    const low = screen.scrollHeight - screen.scrollTop - screen.clientHeight < 40;
    if (screen.textContent !== r.data.screen) {
      screen.textContent = r.data.screen;
      if (low) screen.scrollTop = screen.scrollHeight;
    }
    const secret = r.data.at === 'password';
    input.type = secret ? 'password' : 'text';
    signIn.hidden = !['login', 'password'].includes(r.data.at) || !e.login;
  };
  const again = () => {
    clearTimeout(timer);
    // Once nobody reads it, the server signs out and closes it (`consoles.LEFT_SECONDS`).
    if (!over && box.isConnected) timer = setTimeout(async () => { if (!busy) draw(await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/console/read`)); again(); }, 700);
  };
  async function send(act, body = {}) {
    if (busy) return;
    busy = true;
    say.replaceChildren();
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/console/${act}`, body);
    busy = false;
    if (act === 'open' || r.ok) draw(r);
    else say.textContent = r.sentence;
    if (r.ok && r.data.asks) {
      say.append(_el('span', 'infra-grow', `“${r.data.line}”. ${r.data.asks}`),
        _btn('Type it', () => { input.value = ''; send('type', { ...body, sure: true }); }, 'infra-remove'), _btn('Don’t', () => { say.replaceChildren(); input.focus(); }));
    } else if (r.ok && act === 'type' && !body.key) input.value = '';
  }
  form.addEventListener('submit', (ev) => {
    ev.preventDefault();
    send('type', { line: input.value, hidden: input.type === 'password' });
  });
  await send('open');
  if (!over) { input.focus(); again(); }
}

export default { consoleFact, hasLine, lineFact };
