// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2801`. A zone of the person's network, in words and controls: how it is
// kept, what it may start connections to, what may start one to it, and whether
// the real network agrees. The drawing (`infraMap.js`) shows the same and takes
// the same changes by hand; everything a drag does is here without one.
//
// The owner, 2026-12-25: "need to be able to build the network stuff around
// adding additional labeled networks... so we have isolated zones like DMZ".
//
// Every rule is the server's (`src/zones.py`), and so is every sentence that
// says no.

import uiModule from './ui.js';
import { STANDS, keptWords } from './infraLayout.js';
import * as Store from './infraStore.js';

const INTERNET = 'internet';
/** How a zone may be kept, and what each means to the person choosing. */
export const KEPT = [
  ['open', 'Like any other network', 'It can reach your other networks, and they can reach it.'],
  ['apart', 'Kept apart', 'Nothing goes in or out of it but where you draw a line.'],
  ['out-of-band', 'Out-of-band (highest privilege)', 'For consoles and management controllers. Nothing of Apollo’s goes there but a console you set up.'],
];

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _btn(label, fn, cls = '') {
  const b = _el('button', `memory-toolbar-btn${cls ? ` ${cls}` : ''}`, label);
  b.type = 'button';
  if (fn) b.addEventListener('click', fn);
  return b;
}

/** What a zone called this usually asks for, ticked in the form for the person to
 *  see and change before it is drawn (`B2802`). Any other name starts closed.
 *  `from` and `to` hold *internet*, or *trusted* for the networks nothing keeps
 *  apart. */
const STARTS = [
  [/\b(dmz|perimeter|public|edge|front ?end)\b/i, { from: ['internet', 'trusted'], to: ['internet'] }],
  [/\b(guests?|visitors?)\b/i, { from: [], to: ['internet'] }],
  [/\b(iot|cameras?|cctv|printers?|smart ?home|things)\b/i, { from: ['trusted'], to: [] }],
  [/\b(lab|test|staging|dev|sandbox)\b/i, { from: ['trusted'], to: ['internet'] }],
];
export function startsWith(name) {
  return (STARTS.find(([words]) => words.test(name || '')) || [null, { from: [], to: [] }])[1];
}

const _say = (name) => (name === INTERNET ? 'The internet' : name);
export const keptOf = (n) => (n.trust === 'out-of-band' ? 'out-of-band' : n.apart ? 'apart' : 'open');
/** Out-of-band closes every shell on the install, so only an admin's list has it. */
export const mayKeep = (n) => KEPT.filter(([k]) => k !== 'out-of-band' || !(n && n.mine));

export const drawZone = (body) => Store.ask('POST', '/api/infrastructure/zones', body);
export const changeZone = (zone, body) => Store.ask('PUT', '/api/infrastructure/zones', { zone, ...body });
export const zoneLine = (from, to, on) => Store.ask('PUT', '/api/infrastructure/zones/line', { from, to, on });
/** The person's word that the network is as drawn: nothing to do for it. */
export const itIsSo = (zone) => Store.ask('POST', '/api/infrastructure/zones/so', { zone });
export const putInZone = (id, zone) => Store.ask('PUT', '/api/infrastructure/zones/thing', { id, zone });

/** What asks before a network becomes the out-of-band one, or stops being it. */
export function sure(was, kept, name) {
  if (kept === 'out-of-band' && was !== kept) {
    return uiModule.styledConfirm(`Commands then run only in a workstation, which can't reach “${name}”, and nothing of Apollo's connects there but a console you set up.`,
      { title: `Make “${name}” out-of-band`, confirmText: 'Make it out-of-band' });
  }
  if (was === 'out-of-band' && kept !== was) {
    return uiModule.styledConfirm(`Apollo's commands and tools are no longer kept out of “${name}” the way they are now.`,
      { title: `“${name}” stops being out-of-band`, confirmText: 'Change it', danger: true });
  }
  return Promise.resolve(true);
}

/** Name, range and how it is kept, for a new zone, a changed one, or a part of
 *  the drawing nobody had named. `save(body)` answers the server's answer.
 *  `others`: the networks a new one may be joined to, which its first lines are
 *  picked from; `holds`: the names of what the box was drawn round. */
export function zoneForm({ name = '', range = '', kept = 'apart', choices = KEPT, label = 'Add', page = false, others = null, holds = [] }, save, cancel) {
  const form = _el('form', 'infra-form infra-zone-form');
  form.autocomplete = 'off';
  if (holds.length) form.appendChild(_el('p', 'infra-hint', `Round ${holds.slice(0, 8).join(', ')}${holds.length > 8 ? ` and ${holds.length - 8} more` : ''}`));
  const cls = page ? 'bd-input' : 'settings-select';
  const field = (words, value, hint, max) => {
    const i = _el('input', cls);
    Object.assign(i, { type: 'text', value, placeholder: hint, maxLength: max, autocomplete: 'off', spellcheck: false });
    const cell = _el('label', 'networks-cell');
    cell.append(_el('span', 'networks-cell-label', words), i);
    form.appendChild(cell);
    return i;
  };
  const called = field('Name', name, 'What you call it, such as DMZ', 40);
  called.required = true;
  const at = field('Addresses in it', range, '192.168.50.0/24, or leave it for later', 200);
  const pick = _el('select', cls);
  choices.forEach(([k, w]) => pick.appendChild(new Option(w, k, false, k === kept)));
  const cell = _el('label', 'networks-cell');
  cell.append(_el('span', 'networks-cell-label', 'How it is kept'), pick);
  const means = _el('p', 'infra-hint');
  // What may cross its edge to begin with, as its name suggests until the person
  // ticks one themselves.
  const ticks = { from: new Map(), to: new Map() };
  const starts = [];
  let theirs = false;
  if (others) {
    for (const [key, words] of [['from', 'May be reached from'], ['to', 'May start connections to']]) {
      const set = _el('fieldset', 'infra-zone-starts');
      set.appendChild(_el('legend', 'networks-cell-label', words));
      for (const n of [...others, { name: INTERNET }]) {
        const row = _el('label');
        const tick = _el('input');
        tick.type = 'checkbox';
        tick.addEventListener('change', () => { theirs = true; });
        row.append(tick, _el('span', '', _say(n.name)));
        ticks[key].set(n, tick);
        set.appendChild(row);
      }
      starts.push(set);
    }
  }
  const suggest = () => {
    if (theirs || !others) return;
    const s = startsWith(called.value);
    for (const key of ['from', 'to']) for (const [n, tick] of ticks[key]) tick.checked = s[key].includes(n.name === INTERNET ? INTERNET : n.apart ? '' : 'trusted');
  };
  const tell = () => {
    means.textContent = (KEPT.find(([k]) => k === pick.value) || [])[2] || '';
    starts.forEach((s) => { s.hidden = pick.value !== 'apart'; });
  };
  called.addEventListener('input', suggest);
  pick.addEventListener('change', tell);
  tell();
  const why = _el('p', 'infra-zone-why');
  why.setAttribute('role', 'alert');
  why.hidden = true;
  const go = _btn(label, null, 'active');
  go.type = 'submit';
  const acts = _el('div', 'infra-acts');
  acts.append(go, _btn('Cancel', cancel));
  form.append(cell, means, ...starts, why, acts);
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const body = { name: called.value.trim(), range: at.value.trim(), kept: pick.value };
    if (others && body.kept === 'apart') for (const key of ['from', 'to']) body[key] = [...ticks[key]].filter(([, t]) => t.checked).map(([n]) => n.name);
    if (!await sure(kept, body.kept, body.name)) return;
    go.disabled = true;
    const r = await save(body);
    go.disabled = false;
    if (r.ok) return;
    why.textContent = r.sentence;
    why.hidden = false;
  });
  form.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') { ev.stopPropagation(); cancel(); } });
  setTimeout(() => called.isConnected && called.focus(), 0);
  return form;
}

/** One zone's details. `api`: `took(answer, {undo})`, `edit()`, `pick(id)`, `gone()`. */
export function zoneDetails(net, data, api) {
  const box = _el('div', 'infra-details infra-zone-details');
  box.setAttribute('role', 'region');
  box.setAttribute('aria-label', `The zone ${net.name}`);
  const head = _el('div', 'infra-details-head');
  head.append(_el('strong', '', net.name));
  if (keptWords(net, { long: true })) head.append(_el('span', 'infra-chip', keptWords(net, { long: true })));
  if (STANDS[net.stand]) head.append(_el('span', `infra-chip infra-zone-so infra-zone-so-${net.stand}`, STANDS[net.stand]));
  box.appendChild(head);
  const fact = (label, value) => {
    const line = _el('div', 'infra-fact');
    line.append(_el('span', 'infra-fact-label', label), typeof value === 'string' ? _el('span', '', value) : value);
    box.appendChild(line);
  };
  const oob = net.trust === 'out-of-band';
  fact('Addresses', [...net.cidrs, ...net.hosts].join(', ') || 'None yet. Edit it to give it a range, or drop something with an address in it.');
  const differs = data.drawing.differs.filter((d) => d.zone === net.name);
  if (differs.length) {
    const all = _el('ul', 'infra-zone-differs');
    differs.forEach((d) => all.appendChild(_el('li', '', d.text)));
    fact('Not so yet', all);
  }
  const theirs = (data.drawing.stands[net.name] || {}).by_hand || [];
  if (theirs.length) {
    const wrap = _el('div', 'infra-zone-found');
    const all = _el('ol', 'infra-zone-differs');
    theirs.forEach((words) => all.appendChild(_el('li', '', words)));
    wrap.append(all, _btn('I did these', async () => api.took(await itIsSo(net.name))));
    fact('Yours to do', wrap);
  }
  const inIt = data.entries.filter((e) => (e.drawn || (e.network || {}).name) === net.name);
  if (inIt.length) {
    const all = _el('span', 'infra-links');
    inIt.slice(0, 30).forEach((e) => { const b = _btn(e.name, () => api.pick(e.id), 'infra-zone-thing'); all.appendChild(b); });
    if (inIt.length > 30) all.appendChild(_el('span', 'infra-hint', `and ${inIt.length - 30} more`));
    fact('In it', all);
  }
  if (oob) fact('Lines', 'None. It is the way back in when everything else is broken, so nothing is let in or out of it.');
  else if (net.apart) {
    const outs = net.to;
    const ins = [...data.networks.filter((n) => n.name !== net.name && n.to.includes(net.name)).map((n) => n.name), ...net.from];
    fact('May start connections to', _ends(net, data, outs, (o, on) => [net.name, o, on], api));
    fact('May be reached from', _ends(net, data, ins, (o, on) => [o, net.name, on], api));
  } else fact('Lines', 'It is like any other network: it reaches what is not kept apart, and is reached by it.');
  if (net.apart && !oob && net.yours) {
    const row = _el('label', 'infra-zone-switch');
    const on = _el('input');
    on.type = 'checkbox';
    on.checked = net.apollo;
    on.addEventListener('change', async () => { if (!api.took(await changeZone(net.name, { apollo: on.checked }))) on.checked = !on.checked; });
    row.append(on, _el('span', '', 'Apollo may go there'));
    fact('Apollo', row);
    box.appendChild(_el('p', 'infra-hint', net.apollo ? 'Pages, checks and commands of Apollo’s may connect to it.'
      : 'Off: no page, check or command of Apollo’s connects to it. A machine there you let Apollo in to is still changed by a plan you approve.'));
  }
  const acts = _el('div', 'infra-acts');
  const found = _el('div', 'infra-zone-found');
  found.setAttribute('role', 'status');
  if (net.apart || oob) {
    const b = _btn('Check it', async () => {
      b.disabled = true;
      found.replaceChildren(_el('p', 'infra-hint', 'Trying the lines from the machines Apollo is let into…'));
      const r = await Store.ask('POST', '/api/infrastructure/zones/check');
      b.disabled = false;
      found.replaceChildren(...(r.ok ? _found(net, r.data) : [_el('p', 'infra-zone-why', r.sentence)]));
    });
    b.title = 'See whether your real network keeps this zone the way it is drawn. One connection each, and nothing is changed.';
    acts.appendChild(b);
  }
  if (oob && data.consoles) {
    // `B2790`. The stop is where the network is, and in Settings.
    const on = data.consoles.stopped;
    acts.appendChild(_btn(on ? 'Start again' : 'Stop everything', async () => {
      const r = await Store.ask('POST', '/api/auth/settings', { consoles_stopped: !on });
      if (!r.ok) { found.replaceChildren(_el('p', 'infra-zone-why', r.sentence)); return; }
      api.took(await Store.ask('GET', '/api/infrastructure'));
    }));
  }
  if (net.yours) {
    acts.append(_btn('Edit', api.edit), _btn('Remove', async () => {
      if (oob && !await sure('out-of-band', 'open', net.name)) return;
      if (api.took(await Store.ask('POST', '/api/infrastructure/zones/remove', { zone: net.name }))) api.gone();
    }, 'infra-remove'));
  }
  box.append(acts, found);
  if (net.apart || oob) box.appendChild(_el('p', 'infra-hint', data.walls));
  return box;
}

/** The zones on one end of this one's lines, each with a way to take it off, and
 *  a way to add another without the pointer. */
function _ends(net, data, names, line, api) {
  const wrap = _el('span', 'infra-links');
  if (!names.length) wrap.appendChild(_el('span', '', 'Nothing'));
  const set = async (other, on) => {
    api.took(await zoneLine(...line(other, on)), { back: () => zoneLine(...line(other, !on)) });
  };
  for (const name of names) {
    const chip = _el('span', 'infra-chip infra-link', _say(name));
    if (net.yours) {
      const x = _el('button', 'infra-link-x', '×');
      x.type = 'button';
      x.setAttribute('aria-label', `Take off the line with ${_say(name)}`);
      x.addEventListener('click', () => set(name, false));
      chip.appendChild(x);
    }
    wrap.appendChild(chip);
  }
  const free = [...data.networks.filter((n) => n.name !== net.name && n.trust === 'trusted').map((n) => n.name), INTERNET].filter((n) => !names.includes(n));
  if (net.yours && free.length) {
    const pick = _el('select', 'settings-select infra-link-pick');
    pick.setAttribute('aria-label', 'Add a line');
    pick.append(new Option('Add…', ''), ...free.map((n) => new Option(_say(n), n)));
    pick.addEventListener('change', () => { if (pick.value) set(pick.value, true); });
    wrap.appendChild(pick);
  }
  return wrap;
}

const _WORDS = { through: ['Gets through', 'infra-state-down'], held: ['Held', 'infra-state-up'], unknown: ['Not known', 'infra-state-none'] };

/** What the check found about one zone, worst first. */
function _found(net, got) {
  const mine = got.tried.filter((r) => r.a === net.name || r.b === net.name);
  const bad = mine.filter((r) => r.state === 'through');
  const held = mine.filter((r) => r.state === 'held');
  const head = _el('p', bad.length ? 'infra-zone-why' : '', bad.length
    ? `Your network lets ${bad.length} thing${bad.length === 1 ? '' : 's'} through that the drawing does not. Your firewall or router is what closes it.`
    : held.length ? `Every try the drawing says no to was held (${held.length}).` : 'Nothing could be told from here.');
  const rows = [...bad, ...held, ...mine.filter((r) => r.state === 'unknown')].map((r) => {
    const row = _el('div', 'infra-zone-try');
    const [word, cls] = _WORDS[r.state];
    row.append(_el('span', `infra-state ${cls}`, word), _el('span', 'infra-grow', `${r.from} (${r.a}) to ${r.to} (${r.b}), port ${r.port}. ${r.says}`));
    return row;
  });
  const skipped = got.not_tried.filter((s) => s.includes(`“${net.name}”`));
  if (skipped.length) {
    const more = _el('details', 'infra-changes');
    more.append(_el('summary', '', `Not tried (${skipped.length})`), ...skipped.map((s) => _el('p', 'infra-hint', s)));
    rows.push(more);
  }
  return [head, ...rows];
}

export default { itIsSo, startsWith, zoneDetails, zoneForm, drawZone, changeZone, zoneLine, putInZone, keptOf, mayKeep, sure, KEPT };
