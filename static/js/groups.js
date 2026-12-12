// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/groups.js — `B2553`. Groups of people.
//
// Settings > Groups: the groups this person is in (every group for an admin,
// with "Show every group"), a box to make one where they may, and a group's
// page: who is in it and their role, who was, and the controls their own role
// in it gives them. `/api/groups` (`routes/group_routes.py`); the rules are in
// `src/groups.py` and the server applies them, so the buttons shown here only
// spare a person a refusal. Built with DOM calls: names come from people.

import { offerPeople } from './peoplePicker.js';
import { drawGroupKit, drawEveryoneKit } from './brandKit.js';   // `B2559`
import { drawGroupLibrary } from './groupLibrary.js';             // `B2568`

const $ = (id) => document.getElementById(id);
const ROLE_WORDS = { owner: 'Owner', manager: 'Manager', member: 'Member' };
let _open = null;   // the group page shown, as the server last sent it

function _say(text, bad = false) {
  const el = $('groups-result');
  if (!el) return;
  el.hidden = !text;
  el.textContent = text || '';
  el.classList.toggle('error', !!bad);
}

async function _ask(method, url, body) {
  let res, data;
  try {
    res = await fetch(url, {
      method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    data = await res.json().catch(() => ({}));
  } catch (_) {
    return { ok: false, error: 'Could not reach this Pantheon.' };
  }
  if (!res.ok) return { ok: false, error: data.detail || `It did not work (${res.status}).` };
  return { ok: true, data };
}

function _button(label, onClick) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'memory-toolbar-btn';
  b.textContent = label;
  b.addEventListener('click', onClick);
  return b;
}

/** Draw the list of groups. */
export function drawList(data) {
  const list = $('groups-list');
  if (!list) return;
  list.replaceChildren();
  const groups = Array.isArray(data.groups) ? data.groups : [];
  if (!groups.length) {
    const empty = document.createElement('div');
    empty.className = 'admin-toggle-sub';
    empty.textContent = data.can_create
      ? 'You are not in a group yet. Make one below, or ask a group\'s owner to add you.'
      : 'You are not in a group yet. A group\'s owner or manager can add you.';
    list.appendChild(empty);
  }
  for (const g of groups) {
    const row = document.createElement('div');
    row.className = 'settings-row';
    row.dataset.group = g.id;
    const name = document.createElement('span');
    name.style.flex = '1 1 auto';
    name.textContent = g.name;
    const meta = document.createElement('span');
    meta.className = 'admin-toggle-sub';
    meta.textContent = [g.members === 1 ? '1 person' : `${g.members} people`,
      g.my_role ? ROLE_WORDS[g.my_role] : '', g.archived ? 'Archived' : ''].filter(Boolean).join(' · ');
    row.appendChild(name);
    row.appendChild(meta);
    row.appendChild(_button('Open', () => openGroup(g.id)));
    list.appendChild(row);
  }
  const allRow = $('groups-all-row');
  if (allRow) allRow.hidden = !data.is_admin;
  const make = $('groups-new');
  if (make) make.hidden = !data.can_create;
}

/** Draw a group's page. */
export function drawGroup(g) {
  _open = g;
  const page = $('groups-page');
  if (!page) return;
  page.hidden = false;
  $('groups-page-name').textContent = g.archived ? `${g.name} (archived)` : g.name;
  $('groups-page-description').textContent = g.description || '';
  const edit = $('groups-page-edit');
  edit.hidden = !g.may_edit;
  $('groups-page-rename').value = g.name;
  $('groups-page-archive').textContent = g.archived ? 'Restore' : 'Archive';
  $('groups-page-add').hidden = !g.may_manage || g.archived;
  const ownerRole = $('groups-page-add-role');
  for (const opt of ownerRole.options) opt.disabled = opt.value !== 'member' && !g.may_edit;
  const people = $('groups-page-people');
  people.replaceChildren();
  for (const p of g.people || []) {
    const row = document.createElement('div');
    row.className = 'settings-row';
    row.dataset.person = p.username || '';
    const name = document.createElement('span');
    name.style.flex = '1 1 auto';
    name.textContent = p.display_name || p.username || '';
    row.appendChild(name);
    if (p.username && p.display_name && p.display_name !== p.username) {
      const handle = document.createElement('span');
      handle.className = 'admin-toggle-sub';
      handle.textContent = p.username;
      row.appendChild(handle);
    }
    if (g.may_edit && p.username) {
      const role = document.createElement('select');
      role.className = 'settings-select';
      role.setAttribute('aria-label', `Role of ${p.display_name || p.username}`);
      for (const [value, label] of Object.entries(ROLE_WORDS)) {
        const opt = document.createElement('option');
        opt.value = value;
        opt.textContent = label;
        role.appendChild(opt);
      }
      role.value = p.role;
      role.addEventListener('change', () => setRole(p.username, role.value));
      row.appendChild(role);
    } else {
      const role = document.createElement('span');
      role.className = 'admin-toggle-sub';
      role.textContent = ROLE_WORDS[p.role] || p.role;
      row.appendChild(role);
    }
    const mayRemove = p.username && (g.may_edit || (g.may_manage && p.role === 'member'));
    if (mayRemove && p.username !== g.me) row.appendChild(_button('Remove', () => removePerson(p.username)));
    people.appendChild(row);
  }
  const past = $('groups-page-past');
  const was = g.past || [];
  past.hidden = !was.length;
  past.textContent = was.length
    ? `Was in this group: ${was.map((p) => p.display_name || p.username).join(', ')}`
    : '';
  $('groups-page-leave').hidden = !g.my_role;
  _drawBudget(g);
  drawGroupKit($('groups-page-brand'), $('groups-page-brand-kit'), g);   // `B2559`: the group's letterhead
  drawGroupLibrary($('groups-page-library'), $('groups-page-library-items'), g, _say);   // `B2568`
}

/** `B2556`: what the group's boards spent on paid models this month, by person. */
function _drawBudget(g) {
  const box = $('groups-page-budget');
  if (!box) return;
  const b = g.budget;
  box.hidden = !b;
  if (!b) return;
  const spent = Number(b.spent_tokens || 0).toLocaleString();
  $('groups-page-budget-line').textContent = b.budget_tokens
    ? `This month: ${spent} of ${Number(b.budget_tokens).toLocaleString()} tokens on paid models. Local models are not counted.`
    : `This month: ${spent} tokens on paid models, with no group cap. Local models are not counted.`;
  $('groups-page-budget-edit').hidden = !g.is_admin;
  const input = $('groups-page-budget-tokens');
  if (input) input.value = b.budget_tokens ?? '';
  const list = $('groups-page-spend');
  list.replaceChildren();
  for (const p of b.by_person || []) {
    const li = document.createElement('li');
    li.className = 'admin-toggle-sub';
    li.textContent = `${p.display_name || p.username}: ${Number(p.tokens || 0).toLocaleString()} tokens`;
    list.appendChild(li);
  }
}

async function _setBudget() {
  if (!_open) return;
  const raw = String($('groups-page-budget-tokens')?.value || '').trim();
  const budget_tokens = raw === '' ? null : Number(raw);
  const r = await _ask('PATCH', `/api/groups/${encodeURIComponent(_open.id)}`, { budget_tokens });
  _afterChange(r, budget_tokens === null ? 'The group has no cap now; each goal\'s own cap still holds.' : 'Budget set.');
}

async function _refreshList() {
  const all = $('groups-all')?.checked ? '?all=1' : '';
  const r = await _ask('GET', `/api/groups${all}`);
  if (!r.ok) { _say(r.error, true); return null; }
  drawList(r.data);
  return r.data;
}

function _afterChange(r, said) {
  if (!r.ok) { _say(r.error, true); return false; }
  if (r.data && r.data.id && r.data.people) drawGroup(r.data);
  _say(said);
  _refreshList();
  return true;
}

export async function openGroup(id) {
  const r = await _ask('GET', `/api/groups/${encodeURIComponent(id)}`);
  if (!r.ok) { _say(r.error, true); return; }
  drawGroup(r.data);
}

export async function makeGroup() {
  const input = $('groups-new-name');
  const name = String(input?.value || '').trim();
  if (!name) { _say('Give the group a name first.', true); return; }
  const r = await _ask('POST', '/api/groups', { name });
  if (_afterChange(r, `Made ${name}. You are its owner.`) && input) input.value = '';
}

export async function addPerson() {
  if (!_open) return;
  const input = $('groups-page-add-name');
  const username = String(input?.value || '').trim();
  if (!username) { _say('Name the person to add first.', true); return; }
  const role = $('groups-page-add-role')?.value || 'member';
  const r = await _ask('POST', `/api/groups/${encodeURIComponent(_open.id)}/members`, { username, role });
  if (_afterChange(r, `Added ${username}.`) && input) input.value = '';
}

export async function setRole(username, role) {
  if (!_open) return;
  const r = await _ask('PATCH', `/api/groups/${encodeURIComponent(_open.id)}/members/${encodeURIComponent(username)}`, { role });
  if (!_afterChange(r, `${username} is now ${ROLE_WORDS[role] || role}.`)) drawGroup(_open);
}

export async function removePerson(username) {
  if (!_open) return;
  const r = await _ask('DELETE', `/api/groups/${encodeURIComponent(_open.id)}/members/${encodeURIComponent(username)}`);
  _afterChange(r, `${username} is out of the group. What they wrote stays.`);
}

export async function leaveGroup() {
  if (!_open || !_open.me) return;
  const r = await _ask('DELETE', `/api/groups/${encodeURIComponent(_open.id)}/members/${encodeURIComponent(_open.me)}`);
  if (!r.ok) { _say(r.error, true); return; }
  if (r.data && r.data.left) {
    $('groups-page').hidden = true;
    _open = null;
  } else if (r.data && r.data.people) {
    drawGroup(r.data);
  }
  _say('You left the group. What you wrote there stays.');
  _refreshList();
}

async function _rename() {
  if (!_open) return;
  const name = String($('groups-page-rename')?.value || '').trim();
  const r = await _ask('PATCH', `/api/groups/${encodeURIComponent(_open.id)}`, { name });
  _afterChange(r, `Renamed to ${name}.`);
}

async function _archive() {
  if (!_open) return;
  const archived = !_open.archived;
  const r = await _ask('PATCH', `/api/groups/${encodeURIComponent(_open.id)}`, { archived });
  _afterChange(r, archived ? 'Archived. Nobody can be added until it is restored.' : 'Restored.');
}

function _bind(id, type, fn) {
  const el = $(id);
  if (!el || el.dataset.groupsBound) return;
  el.dataset.groupsBound = '1';
  el.addEventListener(type, fn);
}

/** Settings > Groups was opened. */
export async function open() {
  _bind('groups-new-go', 'click', () => { makeGroup(); });
  _bind('groups-all', 'change', () => { _refreshList(); });
  _bind('groups-page-add-go', 'click', () => { addPerson(); });
  _bind('groups-page-rename-go', 'click', () => { _rename(); });
  _bind('groups-page-archive', 'click', () => { _archive(); });
  _bind('groups-page-leave', 'click', () => { leaveGroup(); });
  _bind('groups-page-budget-go', 'click', () => { _setBudget(); });
  offerPeople($('groups-page-add-name'));
  drawEveryoneKit($('brand-kit-everyone'), $('brand-kit-everyone-form'));   // `B2559`
  await _refreshList();
}
