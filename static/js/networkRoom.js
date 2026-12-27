// SPDX-License-Identifier: AGPL-3.0-or-later
//
// networkRoom.js — what the Network page holds (`B2724`, `B2726`): what can be
// dragged on at the left, the drawing in the middle, and the chosen thing's
// details with Apollo under them at the right.
//
// Drop, then label: letting a thing go opens its name where it landed, and
// Enter (or a press anywhere else) keeps it. A name left empty becomes the kind
// with a number, so a drop is never lost. A saved login is dragged onto a box
// the same way, and only its name is ever here: the server links the vault's
// item, and nothing sealed reaches the page.
//
// The drawing, the details and every request are the map's own
// (`infraSurface.js`), the seat Settings → My infrastructure has too. All a
// pointer does has a way without one: every row of the palette is a button that
// adds in the middle, and the details hold Runs inside, Connected to and Login.

import { createSideChat } from './apolloTaskChat.js';
import { KEY, ZONE } from './infraMap.js';
import { MOVE_THRESHOLD } from './windowDrag.js';
import { STATE_WORDS, isPlan, overlay, planCard } from './infraPlan.js';
import { refreshUnder } from './hostJob.js';   // `B3063`
import { btn, createSurface, el, icon, when } from './infraSurface.js';
import { drawZone, itIsSo, mayKeep, putInZone, zoneForm } from './infraZones.js';
import * as Store from './infraStore.js';
import { closeButton, unsaved } from './pages.js';
import uiModule from './ui.js';
import { accessAsk, givenFirst } from './accessAsk.js';

/** What the palette offers, by what a person looks for. The words are what a
 *  new thing is called until it has a name. */
export const PALETTE = [
  ['Outside', [['internet', 'Internet'], ['cloud', 'Cloud'], ['site', 'Site']]],
  ['Network gear', [['router', 'Router'], ['firewall', 'Firewall'], ['switch', 'Switch'], ['wifi', 'Wi-Fi']]],
  ['Machines', [['server', 'Server'], ['hypervisor', 'VM host'], ['vm', 'Virtual machine'], ['container', 'Container'],
    ['storage', 'Storage'], ['computer', 'Computer']]],
  ['What runs', [['service', 'Service'], ['database', 'Database']]],
  ['Devices', [['phone', 'Phone'], ['camera', 'Camera'], ['printer', 'Printer'], ['power', 'Power'], ['device', 'Something else']]],
];
/** How long the drawing rests before Apollo starts on what changed in it. */
const REST_S = 20;
/** How often a running plan is asked how it stands. */
const PLAN_MS = 1200;
/** What was typed to Apollo and not sent when the page was left. */
let _halfSaid = '';
const RUNS_ON = new Set(['vm', 'container', 'service', 'database']);
const WORDS = Object.fromEntries(PALETTE.flatMap(([, rows]) => rows));

/** The name a thing gets when the person gives none: its kind, numbered past
 *  the ones already there. */
export function spareName(kind, entries) {
  const word = kind === 'device' ? 'Device' : WORDS[kind] || 'Thing';
  const taken = new Set(entries.map((e) => e.name.toLowerCase()));
  for (let n = 1; ; n += 1) {
    const name = n === 1 ? word : `${word} ${n}`;
    if (!taken.has(name.toLowerCase())) return name;
  }
}

function _picture(d) {
  const svg = icon('device');
  svg.firstChild.setAttribute('d', d);
  return svg;
}

function _press(label, onClick, cls = '') {
  const b = el('button', `bd-btn is-small ${cls}`.trim(), label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

function _tool(label, title, name) {
  const b = el('button', 'bd-btn is-small', label);
  b.type = 'button';
  if (title) { b.title = title; b.setAttribute('aria-label', title); }
  b.dataset.part = name;
  return b;
}

/** The page's elements, by the names the surface asks for. */
function _build(host) {
  const parts = {};
  const keep = (name, n) => { n.dataset.net = name; parts[name] = n; return n; };
  const room = el('div', 'net-room');

  const bar = el('header', 'net-bar');
  bar.append(el('h1', 'bd-name net-title', 'Network'), keep('count', el('span', 'net-count')));
  const tools = el('div', 'net-tools');
  for (const [name, label, title] of [['undo', 'Undo', 'Undo the last change (Ctrl+Z)'], ['check-all', 'Check everything', 'See what is up'],
    ['zoom-out', '−', 'Zoom out'], ['zoom-in', '+', 'Zoom in'], ['fit', 'Fit', 'Show all of it'], ['arrange', 'Arrange', 'Put everything in order'],
    ['picture', 'Save picture', 'Save the drawing as a picture']]) {
    tools.appendChild(keep(name, _tool(label, title, name)));
  }
  parts['check-all'].dataset.infraCheck = '';
  tools.appendChild(keep('talk', _tool('Apollo', 'Tell Apollo what to do', 'talk')));
  bar.append(tools, closeButton('Network'));

  const shelf = keep('shelf', el('aside', 'net-shelf'));
  shelf.setAttribute('aria-label', 'Things to add');
  const canvas = keep('canvas', el('div', 'net-canvas'));
  const map = keep('map', el('div', 'infra-map net-map'));
  const hello = keep('hello', el('div', 'net-hello'));
  hello.append(el('strong', '', 'Drag your first thing here'),
    el('span', '', 'Then name it. Drag one thing onto another to put it inside, and drag the dot on its edge to connect them.'));
  const result = keep('result', el('div', 'infra-result net-result'));
  result.setAttribute('role', 'status');
  result.hidden = true;
  const drift = keep('drift', el('div', 'net-drift'));
  drift.setAttribute('role', 'status');
  drift.hidden = true;
  canvas.append(map, hello, result, drift);

  const side = keep('side', el('aside', 'net-side'));
  side.setAttribute('aria-label', 'Details and Apollo');
  const plan = keep('plan', el('section', 'net-plan'));
  plan.setAttribute('aria-label', "Apollo's plan");
  plan.hidden = true;
  const suggestions = keep('suggestions', el('div', 'infra-suggestions'));
  const under = keep('under', el('div', 'net-under'));
  const changes = keep('changes', el('details', 'infra-changes net-changes'));
  changes.append(el('summary', '', 'What changed'), keep('changes-list', el('div')));
  const plans = keep('plans', el('details', 'infra-changes net-changes'));
  plans.append(el('summary', '', "Apollo's plans"), keep('plans-list', el('div')));
  const top = el('div', 'net-side-top');
  // A phone's sheet covers the drawing: its own way back to it.
  const back = keep('sheet-back', _tool('Back to the drawing', '', 'sheet-back'));
  side.append(back);
  top.append(plan, suggestions, under, plans, changes);
  side.append(top);
  room.append(bar, shelf, canvas, side);
  host.replaceChildren(room);
  return parts;
}

export function createNetworkRoom(host) {
  const parts = _build(host);
  let _chat = null;
  let _box = null;          // the name being given to something just dropped
  let _shelfSig = '';
  let _about = null;        // the thing chosen, which Apollo is told of
  let _aboutZone = '';      // or the zone (`B2787`)
  let _plan = null;         // the plan shown: one that waits or runs, or one picked to read
  let _planSig = '';
  let _shut = '';           // the plan the person closed
  let _watching = 0;        // asks how a running plan stands
  const _off = [];

  const surface = createSurface({
    seat: 'page',
    part: (name) => (name === 'kinds' ? document.getElementById('infra-kinds') : parts[name]),
    hooks: {
      selected: (id, zone = '', other = false) => { _about = id; _aboutZone = zone; _sheet(id || zone || other ? 'details' : ''); _drawAbout(); },
      drawn: _drawn,
      nothing: () => [],
      over: (entries) => overlay(entries, _plan),
      addAt: (p, prefix) => _name({ kind: 'server', spot: p, prefix, pick: true }),
      connectedNowhere: (id, p) => _name({ kind: 'server', spot: p, to: id, pick: true }),
    },
  });

  // ── the palette and the vault shelf ───────────────────────────────────────

  function _row(what, label, pic) {
    const b = el('button', `net-item net-item-${what.login ? 'login' : 'kind'}`);
    b.type = 'button';
    b.append(pic, el('span', 'net-item-t', label));
    b.title = what.login ? `Drag “${label}” onto what it signs in to` : `Drag onto the map, or press to add ${label}`;
    if (what.zone) b.title = 'Press, then draw a box round what belongs together. Or drag an empty one onto the map';
    if (what.login) b.dataset.login = what.login; else b.dataset.kind = what.zone ? 'zone' : what.kind;
    _carry(b, what, label);
    b.addEventListener('click', () => {
      if (b._carried) { b._carried = false; return; }
      if (what.zone) _boxing(!_drawing);
      else if (what.login) _linkTo(surface.chosen(), what, label);
      else {
        const p = surface.map().middle();
        // What runs on something goes into the thing chosen; a drop says where itself.
        const inside = RUNS_ON.has(what.kind) ? surface.chosen() : null;
        _name({ kind: what.kind, spot: p, inside });
      }
    });
    return b;
  }

  function _drawShelf(data) {
    const sig = JSON.stringify([data.logins, data.vault_locked, data.zones]);
    if (sig === _shelfSig) return;
    _shelfSig = sig;
    const kinds = PALETTE.map(([title, rows]) => {
      const group = el('div', 'net-group');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', title);
      group.append(el('div', 'net-group-t', title), ...rows.map(([kind, label]) => _row({ kind }, label, icon(kind))));
      return group;
    });
    const vault = el('div', 'net-group net-vault');
    vault.setAttribute('role', 'group');
    vault.setAttribute('aria-label', 'Your vault');
    vault.append(el('div', 'net-group-t', 'Your vault'),
      ...data.logins.map((l) => _row({ login: l.id }, l.label, _picture(KEY))),
      el('p', 'infra-hint', data.logins.length
        ? 'Drag one onto what it signs in to. Only its name is here; the login stays sealed in your vault.'
        : 'No logins saved yet. Choose a thing on the map and make one under Login.'));
    const all = el('div', 'net-kinds');
    if (data.zones) {
      const zones = el('div', 'net-group');
      zones.setAttribute('role', 'group');
      zones.setAttribute('aria-label', 'Zones');
      zones.append(el('div', 'net-group-t', 'Zones'), _row({ zone: true }, 'Zone', _picture(ZONE)));
      all.append(zones);
    }
    all.append(...kinds);
    parts.shelf.replaceChildren(all, vault);
  }

  /** Drag a row: a small copy follows the pointer, and what it is over is marked. */
  function _carry(row, what, label) {
    row.addEventListener('pointerdown', (down) => {
      if (down.button) return;
      row._carried = false;
      // From the press on, not the first move: a quick hand is off the row by then.
      row.setPointerCapture(down.pointerId);
      let copy = null;
      let last = null;
      let frame = 0;
      const draw = () => {
        frame = 0;
        if (!last) return;
        copy.style.transform = `translate(${last.clientX}px, ${last.clientY}px)`;
        surface.map().hover(last);
      };
      const move = (ev) => {
        if (!copy) {
          if (Math.hypot(ev.clientX - down.clientX, ev.clientY - down.clientY) < MOVE_THRESHOLD) return;
          copy = el('div', 'net-carry', label);
          document.body.appendChild(copy);
        }
        last = ev;
        if (!frame) frame = requestAnimationFrame(draw);
      };
      const end = (ev) => {
        row.removeEventListener('pointermove', move);
        row.removeEventListener('pointerup', end);
        row.removeEventListener('pointercancel', end);
        if (!copy) return;
        cancelAnimationFrame(frame);
        copy.remove();
        row._carried = true;                       // the click that follows a drag is not a press
        setTimeout(() => { row._carried = false; }, 0);
        const spot = ev.type === 'pointerup' ? surface.map().hover(ev) : null;
        surface.map().hover(null);
        if (!spot) return;
        if (what.zone) _nameZone(spot);
        else if (what.login) _linkTo(spot.over, what, label);
        else _name({ kind: what.kind, spot, inside: spot.over, prefix: spot.over ? '' : spot.prefix });
      };
      row.addEventListener('pointermove', move);
      row.addEventListener('pointerup', end);
      row.addEventListener('pointercancel', end);
    });
  }

  async function _linkTo(id, what, label) {
    const e = id && surface.entry(id);
    if (!e) { surface.say(`Drop “${label}” on the thing it signs in to, or choose that thing first.`, true); return; }
    if (surface.took(await Store.ask('PUT', `/api/infrastructure/${encodeURIComponent(id)}/login`, { item: what.login }))) surface.select(id);
  }

  // ── drop, then label ──────────────────────────────────────────────────────

  /** Ask for a name where something landed. `inside` and `to` are what it is
   *  put in and joined to; `pick` also asks what it is. */
  function _name({ kind, spot, inside = null, to = null, prefix = '', pick = false }) {
    _box?.close();
    const form = el('form', 'net-name');
    form.autocomplete = 'off';
    form.setAttribute('aria-label', 'Name it');
    const field = (label, value, max) => {
      const i = el('input', 'bd-input');
      Object.assign(i, { type: 'text', value, maxLength: max, autocomplete: 'off', spellcheck: false });
      i.setAttribute('aria-label', label);
      return i;
    };
    let what = kind;
    const pic = el('span', 'net-name-pic');
    const name = field('Name', '', 60);
    const paint = () => { pic.replaceChildren(icon(what)); name.placeholder = spareName(what, Store.current().entries); };
    paint();
    const address = field('Address, if it has one', prefix, 200);
    address.placeholder = 'Address, like 192.168.1.20:8080';
    const why = el('p', 'net-name-why');
    why.setAttribute('role', 'alert');
    why.hidden = true;
    const keep = el('button', 'bd-btn is-small is-primary', 'Add');
    keep.type = 'submit';
    if (pick) {
      const choose = el('select', 'bd-input');
      choose.setAttribute('aria-label', 'What it is');
      for (const [title, rows] of PALETTE) {
        const g = document.createElement('optgroup');
        g.label = title;
        rows.forEach(([k, w]) => g.appendChild(new Option(w, k, false, k === kind)));
        choose.appendChild(g);
      }
      choose.addEventListener('change', () => { what = choose.value; paint(); name.focus(); });
      form.append(pic, choose, name, address, keep);
    } else form.append(pic, name, address, keep);
    const zone = !inside && spot.zone;
    if (zone) form.append(el('p', 'infra-hint', `In “${zone}”`));
    const near = inside || to;
    if (near) form.append(el('p', 'infra-hint', `${inside ? 'Inside' : 'Connected to'} “${surface.entry(near).name}”`));
    form.append(why);

    let ending = false;
    let saving = null;
    const close = () => { ending = true; form.remove(); if (_box === mine) _box = null; };
    // Leaving the page keeps it, as a press anywhere else does.
    const mine = { close, settle: async () => { await (saving || save()); return why.hidden; } };
    const save = () => { saving = _save().finally(() => { saving = null; }); return saving; };
    const _save = async () => {
      if (ending) return;
      ending = true;
      const typed = address.value.trim();
      const body = { name: name.value.trim() || name.placeholder, kind: what,
        // The start of an address that was filled in for them is not one yet.
        address: typed === prefix && /[.:]$/.test(typed) ? '' : typed };
      if (inside) body.inside = inside; else body.at = [Math.round(spot.x), Math.round(spot.y)];
      const r = await Store.ask('POST', '/api/infrastructure', body);
      if (!r.ok) { ending = false; why.textContent = r.sentence; why.hidden = false; return; }
      close();
      surface.took(r, { undo: `Added “${body.name}”.` });
      // Dropped in a zone its address does not already say (`B2787`).
      const landed = r.data.entries.find((e) => e.id === r.data.entry);
      if (zone && !(landed.network && landed.network.name === zone)) surface.took(await putInZone(r.data.entry, zone));
      surface.select(r.data.entry);
      if (to) await surface.connect(to, r.data.entry);
    };
    form.addEventListener('submit', (ev) => { ev.preventDefault(); save(); });
    form.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') { ev.stopPropagation(); close(); } });
    form.addEventListener('focusout', (ev) => { if (!form.contains(ev.relatedTarget) && why.hidden) setTimeout(() => { if (!form.contains(document.activeElement)) save(); }, 0); });
    _stand(form, spot);
    _box = mine;
    name.focus();
  }

  /** Put a small form on the drawing where something landed. */
  function _stand(form, spot) {
    parts.canvas.appendChild(form);
    const room = parts.canvas.getBoundingClientRect();
    const at = surface.map().screen(spot);
    form.style.left = `${Math.max(8, Math.min(at.x - room.left, room.width - form.offsetWidth - 8))}px`;
    form.style.top = `${Math.max(8, Math.min(at.y - room.top, room.height - form.offsetHeight - 8))}px`;
  }

  let _drawing = false;     // the next drag draws a box (`B2788`)

  function _boxing(on) {
    _box?.close();
    _drawing = on;
    parts.shelf.querySelector('[data-kind=zone]')?.setAttribute('aria-pressed', String(on));
    surface.say(on ? 'Draw a box round what belongs together, then name it. Esc stops.' : '');
    surface.map().drawBox(on ? (box) => { _boxing(false); _nameZone(box); } : null);
  }

  /** A zone, dropped or drawn round things: its name, its range if they know it,
   *  how it is kept and what may cross its edge to begin with. */
  function _nameZone(spot) {
    _box?.close();
    const things = spot.things || [];
    const { networks, zones } = Store.current();
    const holder = el('div', 'net-name net-name-zone');
    const mine = { close: () => { holder.remove(); if (_box === mine) _box = null; } };
    holder.append(zoneForm({ choices: mayKeep({ mine: zones === 'mine' }), page: true, others: networks.filter((n) => n.trust === 'trusted'),
      holds: things.map((id) => surface.entry(id).name) }, async (body) => {
      const r = await drawZone({ ...body, things, at: [Math.round(spot.x), Math.round(spot.y)] });
      if (r.ok) { mine.close(); surface.took(r); surface.selectZone(r.data.zone); }
      return r;
    }, mine.close));
    _stand(holder, spot);
    _box = mine;
  }

  // ── what is drawn round the map ───────────────────────────────────────────

  function _drawn(data) {
    const n = data.entries.length;
    const down = data.entries.filter((e) => e.seen && (e.seen.state === 'down' || e.seen.state === 'error')).length;
    parts.count.textContent = n ? `${n} thing${n === 1 ? '' : 's'}${down ? `, ${down} not right` : ''}` : '';
    parts.hello.hidden = n > 0 || data.networks.some((z) => z.at && z.yours);
    parts.undo.disabled = !surface.canUndo();
    _drawShelf(data);
    _takePlans(data.plans || []);
    _drift(data.drawing);
  }

  // ── what is drawn and not so (`B2788`) ────────────────────────────────────
  //
  // A drawing is finished when it rests: every change starts the wait again, one
  // that is undone leaves nothing to do, and Wait stops it. Then Apollo is asked,
  // in the chat, where the person sees it. It makes a plan; only their Go runs it.

  let _known = null;        // the drawing as this page last had it
  let _left = 0;            // seconds until Apollo starts, 0 for not
  let _tick = 0;

  const _stopRest = () => { clearInterval(_tick); _tick = 0; _left = 0; };

  function _drift(drawing) {
    const { differs, digest } = drawing || { differs: [], digest: '' };
    const asks = differs.filter((d) => d.kind !== 'through').map((d) => d.text);
    if (_known && _known.digest !== digest) {
      _stopRest();
      // Something new to do, rather than something that is done now.
      if (asks.some((t) => !_known.asks.includes(t)) && !_going && !(_plan && _plan.state === 'running')) {
        _left = REST_S;
        _tick = setInterval(_rest, 1000);
      }
    }
    _known = { digest, asks, differs };
    _drawDrift();
  }

  function _rest() {
    // Not while a hand is on the drawing or a name is being typed.
    if (_box || _drawing || surface.map()?.busy()) { _left = REST_S; _drawDrift(); return; }
    _left -= 1;
    if (_left > 0) { _drawDrift(); return; }
    if (_chat && _chat.idle()) _workItOut(); else { _stopRest(); _drawDrift(); }
  }

  function _workItOut() {
    _stopRest();
    _drawDrift();
    _sheet('apollo');
    _chat.say(`I finished drawing on the Network page. ${_known.differs.map((d) => d.text).join(' ')} Check what is there now, then make one plan that brings the network to the drawing.`);
  }

  function _drawDrift() {
    const n = _known.differs.length;
    parts.drift.hidden = !n;
    if (!n) { parts.drift.replaceChildren(); return; }
    const leaks = _known.differs.every((d) => d.kind === 'through');
    const old = _plan && _plan.state === 'waiting' && _plan.card.drawing && _plan.card.drawing.digest !== _known.digest;
    const waits = _plan && _plan.card.drawing && !old && ['waiting', 'running'].includes(_plan.state);
    const more = el('details', 'net-drift-all');
    more.open = parts.drift.querySelector('details')?.open || false;
    const all = el('ul', 'infra-zone-differs');
    _known.differs.forEach((d) => all.appendChild(el('li', '', d.text)));
    more.append(el('summary', '', leaks ? `Your network lets through ${n} thing${n === 1 ? '' : 's'} the drawing does not` : `Drawn, and not in place yet: ${n}`), all);
    const acts = el('div', 'infra-acts');
    if (waits) acts.append(el('span', 'infra-hint', _plan.state === 'running' ? 'Apollo is on it.' : 'The plan waits for your Go.'));
    else {
      acts.append(_press(_left ? `Start now (${_left})` : old ? 'Plan it again' : 'Let Apollo plan it', () => { if (_chat?.idle()) _workItOut(); else _chat?.focus(); }, 'is-primary'));
      if (_left) acts.append(_press('Wait', () => { _stopRest(); _drawDrift(); }));
      else if (!leaks) {
        acts.append(_press('It is like this already', async () => {
          for (const zone of [...new Set(_known.differs.map((d) => d.zone))]) if (!surface.took(await itIsSo(zone))) return;
        }));
      }
    }
    parts.drift.replaceChildren(more, acts);
  }

  // ── Apollo's plan, over the drawing before it runs and while it does ──────

  /** Which plan is shown: the one that waits, the one that runs, then whichever
   *  was being looked at. */
  function _takePlans(plans) {
    const live = plans.find((p) => p.state === 'running') || plans.find((p) => p.state === 'waiting');
    const kept = _plan && plans.find((p) => p.id === _plan.id);
    // An approved card becomes a plan of its own as it starts.
    const next = live && live.id !== _shut ? live
      : kept || (_plan && _plan.state === 'waiting' && plans[0]?.title === _plan.title ? plans[0] : _going ? _plan : null);
    // What a job says as it runs is refreshed in its box; the plan is drawn again only when it is another.
    const jobs = ((next && next.results) || []).map((r) => r.live).filter(Boolean);
    const sig = JSON.stringify([next, plans.map((p) => [p.id, p.state])], (k, v) => (k === 'live' && v ? [v.id, v.stopping, !!v.asks] : v));
    if (sig === _planSig) { refreshUnder(parts.plan, jobs); return; }
    _planSig = sig;
    _plan = next && next.id !== _shut ? next : null;
    if (_known) _drawDrift();
    _drawPlan();
    _drawPlans(plans);
    surface.redraw();
    if (_goes()) _watch();
  }

  /** Whether it runs, or a job of it still does on its machine after it was stopped. */
  const _goes = () => !!_plan && (_plan.state === 'running' || (_plan.results || []).some((r) => r.live));

  const _tellPlan = async (r) => {
    if (r.ok) _takePlans(r.data.plans);
    return r.ok;
  };

  /** While one runs, how it stands, about once a second; then the map, which
   *  has what it made. */
  function _watch() {
    if (_watching) return;
    _watching = setTimeout(async () => {
      await _tellPlan(await Store.ask('GET', '/api/infrastructure/plans'));
      _watching = 0;
      if (!parts.plan.isConnected) return;
      if (_going || _goes()) _watch();
      else surface.refresh();
    }, PLAN_MS);
  }

  let _going = false;       // a yes is on its way, or its plan is

  async function _answerPlan(plan, yes) {
    _going = yes;
    if (yes) _watch(); else { _shut = plan.id; _takePlans([]); }
    parts.plan.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    await _chat.answer(plan.id, yes ? 'approve_task' : 'deny');
    _going = false;
    await surface.refresh();
  }

  const _backs = new Map();       // plan -> the access that putting it back asks for

  /** Goes on once what is asked for is given; until then the button waits. */
  async function _given(ev, more, go) {
    if (!more) return go();
    const b = ev.currentTarget;
    b.disabled = true;
    const ok = await givenFirst(more, 'yes');
    b.disabled = false;
    return ok ? go() : null;
  }

  function _drawPlan() {
    const p = _plan;
    parts.plan.hidden = !p;
    if (!p) { parts.plan.replaceChildren(); return; }
    const head = el('div', 'net-plan-h');
    const state = el('span', `infra-chip net-plan-state net-plan-${p.state}`, STATE_WORDS[p.state] || p.state);
    state.setAttribute('role', 'status');
    head.append(el('h2', 'net-plan-t', p.title), state);
    const acts = el('div', 'infra-acts');
    let more = null;        // what it needs that it lacks (`B3040`)
    if (p.state === 'waiting') {
      if (_chat && p.session_id && p.session_id === _chat.session()) {
        more = accessAsk(p.id, p.card);
        acts.append(_press(p.card.approve_label || 'Go', (ev) => _given(ev, more, () => _answerPlan(p, true)), 'is-primary net-plan-go'), _press('Not now', () => _answerPlan(p, false)));
      } else acts.append(el('span', 'infra-hint', 'It waits where it was asked for: in that chat, or in Apollo under Needs you.'));
    } else if (p.state !== 'running') {
      if (p.can_put_back) {
        const wants = _backs.get(p.id);
        more = wants ? accessAsk(wants.key, wants, 'room') : null;
        acts.append(_press(wants ? 'Allow and put it back' : 'Put it back', (ev) => _given(ev, more, async () => {
          surface.say(`Putting back “${p.title}”…`);
          _backs.delete(p.id);
          const r = await Store.ask('POST', `/api/infrastructure/plans/${encodeURIComponent(p.id)}/back`);
          if (!r.ok && r.data && r.data.asks) { _backs.set(p.id, r.data); surface.say(r.sentence); _drawPlan(); } else surface.took(r);
        })));
      }
      acts.append(_press('Save the record', async () => {
        const got = await Store.ask('GET', `/api/infrastructure/plans/${encodeURIComponent(p.id)}/record`);
        if (got.ok) Store.saveText(got.data); else surface.say(got.sentence);
      }), _press('Close', () => { _shut = p.id; _plan = null; _planSig = ''; _drawPlan(); surface.redraw(); }));
    }
    parts.plan.replaceChildren(head, ...(p.said ? [el('p', 'net-plan-said', p.said)] : []),
      planCard(p, { pick: (id) => { if (surface.entry(id)) { surface.select(id); surface.map().reveal(id); } } }), ...(more ? [more.el] : []), acts);
    _sheet('details');
  }

  function _drawPlans(plans) {
    const ran = plans.filter((p) => p.state !== 'waiting');
    parts.plans.hidden = !ran.length;
    parts['plans-list'].replaceChildren(...ran.map((p) => {
      const row = el('div', 'infra-suggestion');
      row.append(el('span', 'infra-grow', `${p.title}: ${(STATE_WORDS[p.state] || p.state).toLowerCase()}, ${when(p.at)}`),
        btn('Show', () => { _shut = ''; _plan = p; _planSig = ''; _drawPlan(); surface.redraw(); }));
      return row;
    }));
  }

  const _undo = () => surface.undoLast();

  function _key(ev) {
    if (ev.defaultPrevented) return;
    if ((ev.ctrlKey || ev.metaKey) && !ev.shiftKey && ev.key.toLowerCase() === 'z' && !/^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName)) {
      ev.preventDefault();
      _undo();
    }
    // Delete is for what is chosen, wherever the focus went since; a button and
    // a field keep their keys.
    if ((ev.key === 'Delete' || ev.key === 'Backspace') && (ev.target === document.body || parts.canvas.contains(ev.target)) && !_box
        && surface.map()?.removeChosen()) ev.preventDefault();
  }

  // ── Apollo, at the side ───────────────────────────────────────────────────

  function _mountChat() {
    _chat = createSideChat({
      find: async () => {
        const res = await fetch('/api/assistant/session', { credentials: 'same-origin' });
        if (!res.ok) throw Object.assign(new Error('Apollo could not be reached just now.'), { status: res.status });
        return { ...(await res.json()), lead: 'Apollo' };
      },
      who: 'Apollo',
      heading: 'Tell Apollo what to do',
      aria: 'Tell Apollo what to do on your network',
      empty: () => 'Say what you want in your own words: check something, set something up, change a rule. Apollo works from this drawing.',
      wording: (words) => {
        const e = _about && surface.entry(_about);
        const name = e ? e.name : _aboutZone;
        return name && !words.toLowerCase().includes(name.toLowerCase()) ? `${words} (${e ? '' : 'the zone '}“${name}” is chosen on the Network page)` : words;
      },
      // Whose cards it can answer is known now: a plan that waits gets its Go.
      onTitle: () => _drawPlan(),
      // A plan is drawn on the map and beside it, not in the chat as well.
      asked: (a) => {
        if (!a || !isPlan(a.summary)) return false;
        if (!_plan || _plan.id !== a.id) surface.refresh();
        return true;
      },
      done: () => surface.refresh(),
    });
    const about = el('div', 'net-about');
    parts.about = about;
    _chat.el.querySelector('form').before(about);
    // A message half typed is there again when the page is.
    _chat.el.dataset.kept = '';
    _chat.el.querySelector('textarea').value = _halfSaid;
    parts.side.appendChild(_chat.el);
    _drawAbout();
  }

  function _drawAbout() {
    if (!parts.about) return;
    const e = _about && surface.entry(_about);
    const name = e ? e.name : _aboutZone;
    parts.about.replaceChildren(...(name ? [el('span', 'infra-chip', `About “${name}”`)] : []));
  }

  /** On a phone the side is a sheet over the drawing: which part of it shows. */
  function _sheet(which) {
    parts.side.dataset.sheet = which || '';
  }

  parts.talk.addEventListener('click', () => {
    _sheet(parts.side.dataset.sheet === 'apollo' ? '' : 'apollo');
    if (parts.side.dataset.sheet) _chat?.focus();
  });
  parts['sheet-back'].addEventListener('click', () => { if (surface.picked()) surface.select(null); _sheet(''); });
  parts.undo.addEventListener('click', _undo);
  document.addEventListener('keydown', _key);
  _off.push(() => document.removeEventListener('keydown', _key));

  let _gone = false;

  /** Escape: the innermost thing open here. False when there is none. */
  function peel() {
    if (_box) _box.close();
    else if (_drawing) _boxing(false);
    else if (surface.picked()) {
      if (!unsaved()) surface.select(null);
      else uiModule.askBeforeLeaving('This form', { canSave: false }).then((a) => { if (a === 'discard') surface.select(null); });
    } else if (parts.side.dataset.sheet) _sheet('');
    else return false;
    return true;
  }

  async function open(id = '') {
    await surface.open();
    if (_gone) return;       // left while it was being read
    if (!_chat) _mountChat();
    if (id && surface.entry(id)) { surface.select(id); surface.map().reveal(id); }
  }

  function destroy() {
    _gone = true;
    _halfSaid = _chat?.el.querySelector('textarea').value || '';
    _box?.close();
    _stopRest();
    clearTimeout(_watching);
    _off.forEach((f) => f());
    surface.close();
    _chat?.destroy();
    _chat = null;
  }

  return { open, destroy, peel, half: () => !!_box?.settle, settle: async () => (_box?.settle ? _box.settle() : true) };
}

export default { createNetworkRoom, spareName, PALETTE };
