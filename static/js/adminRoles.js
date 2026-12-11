// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/adminRoles.js — `P11-11`. Settings → Users → Roles.
//
// The screen `P11-02`'s role layer was built for and never had: an admin
// makes a role (a named set of switches and limits), gives it to people, edits
// it, and deletes it, without hand-editing `auth.json`. Every rule is the
// server's (`src/roles.py`): the keys a role may carry come from
// `GET /api/auth/roles` (`privilege_keys`, `privilege_defaults`, `limit_keys`,
// `limit_ranges`), so a privilege or limit added later appears here with no
// change to this file, and a refusal comes back as the server's sentence.
//
// Three values for a privilege in a role: not set (the person's own setting,
// then the default, decides), on, or off. A limit left blank is not set.
// A list privilege (allowed models) is never edited here; a role that
// carries one keeps it on save.
//
// Text only: role names and usernames are typed by people.

import uiModule from './ui.js';
import { readRefusal } from './workbench/refusal.js';

const $ = (id) => document.getElementById(id);
const MB = 1048576;

let _labels = {};
let _takes = {};
let _retired = {};
let _onChange = () => {};
let _catalogue = null;
let _asking = null;
let _users = [];

/** What `admin.js` knows and this module should not restate: the labels and
 *  the lines under each switch, and what to redraw after a change. */
export function configureRoles({ labels, takes, retired, onChange } = {}) {
  _labels = labels || {};
  _takes = takes || {};
  _retired = retired || {};
  _onChange = typeof onChange === 'function' ? onChange : () => {};
}

/** The users list, as `loadUsers` last read it, for the holder counts. */
export function noteUsers(users) {
  _users = Array.isArray(users) ? users : [];
  _drawList();
}

export function roleCatalogue() { return _catalogue; }

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = String(text);
  return n;
}

/** Each child in turn, as `append(...)` would, through `appendChild` alone. */
function _add(parent, ...kids) {
  for (const k of kids) parent.appendChild(k);
  return parent;
}

function _human(key) {
  const words = String(key).replace(/_/g, ' ').replace(/\bmb\b/g, 'MB').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function _label(key) { return _labels[key] || _human(key); }

function _isBytes(key) { return /_bytes$/.test(key); }

function _limitLabel(key) {
  return _human(_isBytes(key) ? key.replace(/_bytes$/, '') : key) + (_isBytes(key) ? ' (MB)' : '');
}

function _fmtLimit(key, value) {
  if (_isBytes(key)) {
    const mb = value / MB;
    return `${Number.isInteger(mb) ? mb : mb.toFixed(1)} MB`;
  }
  return Number(value).toLocaleString();
}

function _kind(key) {
  const d = (_catalogue && _catalogue.privilege_defaults || {})[key];
  if (typeof d === 'boolean') return 'bool';
  if (typeof d === 'number') return 'number';
  return 'list';
}

function _holders(name) {
  return _users.filter((u) => u.role === name).map((u) => u.username);
}

/** The catalogue, asked once at a time. `null` when the server refused. */
export async function fetchRoles({ fresh = false } = {}) {
  if (_catalogue && !fresh) return _catalogue;
  if (_asking) return _asking;
  _asking = (async () => {
    try {
      const res = await fetch('/api/auth/roles', { credentials: 'same-origin' });
      if (!res.ok) {
        _catalogue = null;
        _drawRefusal(res.status, res.status === 401 || res.status === 403
          ? '' : (await readRefusal(res, `The server answered ${res.status}.`)).sentence);
        return null;
      }
      _catalogue = await res.json();
      return _catalogue;
    } catch (e) {
      _catalogue = null;
      _drawRefusal(0, 'Pantheon did not answer.');
      return null;
    } finally {
      _asking = null;
    }
  })();
  return _asking;
}

function _drawRefusal(status, reason) {
  const list = $('adm-roleList');
  if (!list) return;
  uiModule.renderEmptyState(list, {
    kind: 'error', className: 'admin-empty',
    title: status === 401 ? 'You are signed out' : status === 403
      ? 'You are not signed in as an administrator' : 'Roles did not load',
    reason: reason || '', onRetry: () => loadRoles(),
  });
}

export async function loadRoles() {
  const got = await fetchRoles({ fresh: true });
  if (got) _drawList();
  return got;
}

function _summary(role) {
  const on = [];
  const off = [];
  const other = [];
  for (const [k, v] of Object.entries(role.privileges || {})) {
    if (v === true) on.push(_label(k));
    else if (v === false) off.push(_label(k));
    else other.push(_label(k));
  }
  const limits = Object.entries(role.limits || {}).map(([k, v]) => `${_limitLabel(k).replace(/ \(MB\)$/, '')} ${_fmtLimit(k, v)}`);
  const parts = [];
  if (on.length) parts.push(`Turns on ${on.join(', ')}.`);
  if (off.length) parts.push(`Turns off ${off.join(', ')}.`);
  if (other.length) parts.push(`Sets ${other.join(', ')}.`);
  if (limits.length) parts.push(`Limits: ${limits.join(', ')}.`);
  return parts.length ? parts.join(' ') : 'Sets nothing yet, so it changes nothing for the people who hold it.';
}

function _drawList() {
  const list = $('adm-roleList');
  if (!list || !_catalogue) return;
  const roles = _catalogue.roles || [];
  list.innerHTML = '';
  if (!roles.length) {
    const empty = _el('div', 'adm-role-empty');
    empty.appendChild(_el('div', 'admin-toggle-label', 'No roles yet'));
    empty.appendChild(_el('div', 'admin-toggle-sub',
      'A role is a set of switches and limits you give to several people at once. '
      + 'Change the role and everyone holding it changes with it. What you set on one person still wins over their role.'));
    const starts = _el('div', 'adm-role-starts');
    const op = _el('button', 'admin-btn-sm', 'Start an operator role');
    op.type = 'button';
    op.dataset.admRoleStart = 'operator';
    op.title = 'Runs the instance: models, endpoints, diagnostics and logs. Never accounts, credentials or the shell.';
    op.addEventListener('click', () => openEditor(null, { name: 'operator', overrides: { can_run_instance: true } }));
    const pu = _el('button', 'admin-btn-sm', 'Start a power-user role');
    pu.type = 'button';
    pu.dataset.admRoleStart = 'power-user';
    pu.addEventListener('click', () => openEditor(null, { name: 'power-user', overrides: {} }));
    _add(starts, op, pu);
    empty.appendChild(starts);
    list.appendChild(empty);
    return;
  }
  for (const role of roles) {
    const row = _el('div', 'admin-user-row adm-role-row');
    row.dataset.role = role.name;
    const head = _el('div', 'adm-role-head');
    const left = _el('div');
    left.appendChild(_el('span', 'admin-user-name', role.name));
    const n = _holders(role.name).length;
    left.appendChild(_el('span', 'adm-role-count', n === 1 ? '1 person' : `${n} people`));
    const actions = _el('div', 'adm-role-actions');
    const edit = _el('button', 'admin-btn-sm', 'Edit');
    edit.type = 'button';
    edit.dataset.admRoleEdit = role.name;
    edit.addEventListener('click', () => openEditor(role));
    const del = _el('button', 'admin-btn-delete', 'Delete');
    del.type = 'button';
    del.dataset.admRoleDelete = role.name;
    del.addEventListener('click', () => deleteRole(role.name));
    _add(actions, edit, del);
    _add(head, left, actions);
    row.appendChild(head);
    row.appendChild(_el('div', 'admin-toggle-sub adm-role-summary', _summary(role)));
    list.appendChild(row);
  }
}

/** The role's three-way control for one switch: not set, on, off. */
function _tri(key, value) {
  const wrap = _el('div', 'adm-tri');
  wrap.setAttribute('role', 'radiogroup');
  wrap.setAttribute('aria-label', _label(key));
  wrap.dataset.roleKey = key;
  const opts = [['', 'Not set'], ['on', 'On'], ['off', 'Off']];
  const current = value === true ? 'on' : value === false ? 'off' : '';
  for (const [v, text] of opts) {
    const b = _el('button', 'adm-tri-opt', text);
    b.type = 'button';
    b.dataset.value = v;
    b.setAttribute('role', 'radio');
    const on = v === current;
    b.setAttribute('aria-checked', String(on));
    if (on) b.classList.add('active');
    b.addEventListener('click', () => {
      wrap.querySelectorAll('.adm-tri-opt').forEach((o) => {
        const sel = o === b;
        o.classList.toggle('active', sel);
        o.setAttribute('aria-checked', String(sel));
      });
    });
    wrap.appendChild(b);
  }
  return wrap;
}

function _section(title) {
  return _el('div', 'adm-role-section', title);
}

/** Opens the editor in the card. `role` is an existing one (its name fixed),
 *  or `null` with `start` for a new one. */
export function openEditor(role, start = null) {
  const host = $('adm-roleEditor');
  if (!host || !_catalogue) return;
  const editing = !!role;
  const body = editing
    ? { ...(role.privileges || {}), ...(role.limits || {}) }
    : { ...((start && start.overrides) || {}) };
  host.innerHTML = '';
  host.hidden = false;
  host.dataset.editing = editing ? role.name : '';

  const title = _el('div', 'admin-toggle-label', editing ? `Edit ${role.name}` : 'New role');
  host.appendChild(title);

  const nameRow = _el('div', 'admin-add-form');
  const name = _el('input');
  name.id = 'adm-roleName';
  name.type = 'text';
  name.placeholder = 'Role name, e.g. operator';
  name.setAttribute('aria-label', 'Role name');
  name.autocomplete = 'off';
  name.maxLength = 40;
  name.value = editing ? role.name : ((start && start.name) || '');
  name.disabled = editing;
  nameRow.appendChild(name);
  host.appendChild(nameRow);
  host.appendChild(_el('div', 'admin-toggle-sub',
    editing ? 'Changes reach everyone holding this role at their next reload.'
      : 'Lower-case letters, digits, - and _. Up to 40 characters.'));

  const keys = _catalogue.privilege_keys || [];
  host.appendChild(_section('Can use'));
  for (const key of keys) {
    if (_kind(key) !== 'bool') continue;
    const row = _el('div', 'adm-role-field');
    const text = _el('span', 'adm-role-field-label', _label(key));
    if (_retired[key]) {
      text.appendChild(_el('span', 'admin-toggle-sub', _retired[key]));
    } else if (_takes[key]) {
      text.appendChild(_el('span', 'admin-toggle-sub', _takes[key]));
    }
    _add(row, text, _tri(key, body[key]));
    host.appendChild(row);
  }

  const counts = keys.filter((k) => _kind(k) === 'number');
  const ranges = _catalogue.limit_ranges || {};
  const limitKeys = _catalogue.limit_keys || [];
  if (counts.length || limitKeys.length) {
    host.appendChild(_section('Limits'));
    host.appendChild(_el('div', 'admin-toggle-sub', 'Leave a box empty and the role sets nothing for it.'));
  }
  for (const key of counts) {
    host.appendChild(_numberRow(key, body[key], 0, null, key === 'max_messages_per_day' ? 'Daily message limit (0 = no limit)' : _label(key), 'priv'));
  }
  for (const key of limitKeys) {
    const [lo, hi] = ranges[key] || [1, null];
    host.appendChild(_numberRow(key, body[key], lo, hi, _limitLabel(key), 'limit'));
  }

  const kept = keys.filter((k) => _kind(k) === 'list' && body[k] !== undefined);
  if (kept.length) {
    host.appendChild(_el('div', 'admin-toggle-sub',
      `This role also sets ${kept.map(_label).join(', ')}, which stays as it is.`));
  }

  const bar = _el('div', 'settings-row adm-role-bar');
  const save = _el('button', 'admin-btn-add', editing ? 'Save role' : 'Create role');
  save.type = 'button';
  save.id = 'adm-roleSave';
  const cancel = _el('button', 'admin-btn-sm', 'Cancel');
  cancel.type = 'button';
  cancel.addEventListener('click', closeEditor);
  const msg = _el('span', 'admin-toggle-sub');
  msg.id = 'adm-roleMsg';
  msg.setAttribute('role', 'status');
  _add(bar, save, cancel, msg);
  host.appendChild(bar);
  save.addEventListener('click', () => saveRole(role, body));
  (editing ? host.querySelector('.adm-tri-opt') : name).focus();
}

function _numberRow(key, value, lo, hi, label, kind) {
  const row = _el('div', 'adm-role-field');
  const text = _el('label', 'adm-role-field-label', label);
  const bounds = hi == null ? '' : `${_isBytes(key) ? _fmtLimit(key, lo) : Number(lo).toLocaleString()} to ${_isBytes(key) ? _fmtLimit(key, hi) : Number(hi).toLocaleString()}`;
  if (bounds) text.appendChild(_el('span', 'admin-toggle-sub', `Allowed ${bounds}.`));
  const input = _el('input', 'settings-input adm-role-number');
  input.type = 'number';
  input.min = String(_isBytes(key) ? Math.max(lo / MB, 0) : lo);
  if (hi != null) input.max = String(_isBytes(key) ? hi / MB : hi);
  input.step = _isBytes(key) ? 'any' : '1';
  input.dataset.roleKey = key;
  input.dataset.roleKind = kind;
  input.dataset.roleLo = String(lo);
  input.setAttribute('aria-label', label);
  if (value != null) input.value = String(_isBytes(key) ? value / MB : value);
  text.htmlFor = input.id = `adm-role-${key}`;
  _add(row, text, input);
  return row;
}

export function closeEditor() {
  const host = $('adm-roleEditor');
  if (!host) return;
  host.hidden = true;
  host.innerHTML = '';
  host.dataset.editing = '';
}

/** The overrides the editor shows, plus what it does not show and the role
 *  already carried. A sentence when a box can't be read. */
function _readEditor(previous) {
  const host = $('adm-roleEditor');
  const out = {};
  for (const [k, v] of Object.entries(previous || {})) {
    if (_kind(k) === 'list' && (_catalogue.privilege_keys || []).includes(k)) out[k] = v;
  }
  host.querySelectorAll('.adm-tri').forEach((wrap) => {
    const picked = wrap.querySelector('.adm-tri-opt.active');
    const v = picked ? picked.dataset.value : '';
    if (v === 'on') out[wrap.dataset.roleKey] = true;
    else if (v === 'off') out[wrap.dataset.roleKey] = false;
  });
  for (const input of host.querySelectorAll('input[data-role-key]')) {
    const raw = input.value.trim();
    if (raw === '') continue;
    const key = input.dataset.roleKey;
    const n = Number(raw);
    if (!Number.isFinite(n)) return { error: `${input.getAttribute('aria-label')} is not a number.` };
    const value = _isBytes(key) ? Math.round(n * MB) : n;
    if (!Number.isInteger(value)) return { error: `${input.getAttribute('aria-label')} is a whole number.` };
    // The server's floor for this limit (`limit_ranges`), so a refusal is
    // said here rather than after the round trip.
    const lo = Number(input.dataset.roleLo || 0);
    if (input.dataset.roleKind === 'limit' && value < lo) {
      return { error: `${input.getAttribute('aria-label')} can't be below ${_isBytes(key) ? _fmtLimit(key, lo) : lo}. Leave it empty to set nothing.` };
    }
    if (value < 0) return { error: `${input.getAttribute('aria-label')} can't be negative.` };
    out[key] = value;
  }
  return { overrides: out };
}

export async function saveRole(role, previous) {
  const msg = $('adm-roleMsg');
  const name = (role ? role.name : ($('adm-roleName').value || '')).trim().toLowerCase();
  const say = (text, ok) => {
    if (!msg) return;
    msg.textContent = text;
    msg.className = ok ? 'admin-success' : 'admin-toggle-sub admin-error';
  };
  if (!name) { say('Give the role a name.', false); return false; }
  if (!role && (_catalogue.roles || []).some((r) => r.name === name)) {
    say(`There is already a role called ${name}. Edit it instead.`, false);
    return false;
  }
  const read = _readEditor(previous);
  if (read.error) { say(read.error, false); return false; }
  const save = $('adm-roleSave');
  if (save) save.disabled = true;
  try {
    const res = await fetch(`/api/auth/roles/${encodeURIComponent(name)}`, {
      method: 'PUT', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ overrides: read.overrides }),
    });
    if (!res.ok) {
      say((await readRefusal(res, 'Not saved.')).sentence, false);
      return false;
    }
    const n = _holders(name).length;
    closeEditor();
    uiModule.showToast(role
      ? `Saved ${name}.${n ? ` ${n === 1 ? 'The person' : `The ${n} people`} holding it see the change after their next reload.` : ''}`
      : `Created ${name}. Give it to people under Users, in each person's privileges.`);
    await loadRoles();
    _onChange();
    return true;
  } catch (e) {
    say('Not saved: Pantheon did not answer.', false);
    return false;
  } finally {
    if (save) save.disabled = false;
  }
}

export async function deleteRole(name) {
  const holders = _holders(name);
  const who = holders.length
    ? ` ${holders.length === 1 ? `${holders[0]} holds it and loses` : `${holders.length} people hold it and lose`} what it grants now; their own settings and the defaults decide instead.`
    : ' Nobody holds it.';
  if (!await uiModule.styledConfirm(`Delete the role ${name}?${who}`,
    { confirmText: 'Delete role', danger: true })) return false;
  try {
    const res = await fetch(`/api/auth/roles/${encodeURIComponent(name)}`, {
      method: 'DELETE', credentials: 'same-origin',
    });
    if (!res.ok) {
      uiModule.showError((await readRefusal(res, 'Not deleted.')).sentence);
      return false;
    }
    if ($('adm-roleEditor') && $('adm-roleEditor').dataset.editing === name) closeEditor();
    uiModule.showToast(`Deleted ${name}.`);
    await loadRoles();
    _onChange();
    return true;
  } catch (e) {
    uiModule.showError('Not deleted: Pantheon did not answer.');
    return false;
  }
}

/** The Role picker for one person's privileges panel, as markup: the panel
 *  is drawn as one template string, and `bindRolePanel` gives it its
 *  behaviour by delegation, so the picker needs no node of its own. */
export function rolePickerHtml(user) {
  const esc = uiModule.esc;
  const roles = (_catalogue && _catalogue.roles) || [];
  const id = `adm-userRole-${user.username}`;
  const opts = ['<option value="">No role</option>']
    .concat(roles.map((r) => `<option value="${esc(r.name)}"${r.name === user.role ? ' selected' : ''}>${esc(r.name)}</option>`));
  if (user.role && !roles.some((r) => r.name === user.role)) {
    opts.push(`<option value="${esc(user.role)}" selected>${esc(user.role)}</option>`);
  }
  const sub = roles.length
    ? 'What the role sets applies unless a switch below is set on this person.'
    : 'No roles yet. Make one under Roles.';
  return `<div class="adm-role-pick">
    <label class="adm-role-field-label" for="${esc(id)}">Role<span class="admin-toggle-sub adm-role-pick-sub">${esc(sub)}</span></label>
    <select class="settings-input" id="${esc(id)}" data-adm-user-role="${esc(user.username)}" data-was="${esc(user.role || '')}"${!roles.length && !user.role ? ' disabled' : ''}>${opts.join('')}</select>
  </div>`;
}

/** The picker's change and each "Use role" press, for one drawn panel. */
export function bindRolePanel(panel) {
  if (!panel || panel.dataset.rolesBound) return;
  panel.dataset.rolesBound = '1';
  panel.addEventListener('change', (e) => {
    const select = e.target;
    if (!select || !select.dataset || select.dataset.admUserRole === undefined) return;
    setUserRole(select.dataset.admUserRole, select.value || null, select, select.dataset.was || '');
  });
  panel.addEventListener('click', (e) => {
    const b = e.target && e.target.closest ? e.target.closest('[data-adm-use-role]') : null;
    if (!b) return;
    e.stopPropagation();
    b.disabled = true;
    useRoleFor(b.dataset.user, b.dataset.admUseRole).finally(() => { b.disabled = false; });
  });
}

export async function setUserRole(username, role, select = null, was = '') {
  try {
    const res = await fetch(`/api/auth/users/${encodeURIComponent(username)}/role`, {
      method: 'PUT', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role }),
    });
    if (!res.ok) {
      if (select) select.value = was;
      uiModule.showError((await readRefusal(res, 'Not saved.')).sentence);
      return false;
    }
    uiModule.showToast(role
      ? `${username} now holds ${role}. They see it after their next reload.`
      : `${username} no longer holds a role. They see it after their next reload.`);
    _onChange();
    return true;
  } catch (e) {
    if (select) select.value = was;
    uiModule.showError('Not saved: Pantheon did not answer.');
    return false;
  }
}

/** The way back for one switch a person has set on themselves while they
 *  hold a role: `null` clears it, and the role decides again. */
export async function useRoleFor(username, key) {
  try {
    const res = await fetch(`/api/auth/users/${encodeURIComponent(username)}/privileges`, {
      method: 'PUT', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ [key]: null }),
    });
    if (!res.ok) {
      uiModule.showError((await readRefusal(res, 'Not saved.')).sentence);
      return false;
    }
    uiModule.showToast(`${_label(key)} for ${username} now follows their role.`);
    _onChange();
    return true;
  } catch (e) {
    uiModule.showError('Not saved: Pantheon did not answer.');
    return false;
  }
}

export function initRoles() {
  const add = $('adm-roleNew');
  if (add && !add.dataset.bound) {
    add.dataset.bound = '1';
    add.addEventListener('click', () => {
      if (!_catalogue) { loadRoles(); return; }
      openEditor(null, { name: '', overrides: {} });
    });
  }
}

const adminRoles = {
  configureRoles, noteUsers, roleCatalogue, fetchRoles, loadRoles, openEditor, closeEditor,
  saveRole, deleteRole, rolePickerHtml, bindRolePanel, setUserRole, useRoleFor, initRoles,
};
export default adminRoles;
