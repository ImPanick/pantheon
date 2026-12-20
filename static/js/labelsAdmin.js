// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/labelsAdmin.js — `B2415`. Settings → Sensitivity labels.
//
// The admin's half of the labels: the catalog with the same controls on every
// label (Health and Financial as much as an added one), what any set of
// labels allows together, where each label's key lives and whether it is
// there, rotation of the simple key, retention conflicts, and the label audit
// with its chain check and a CSV download. `B2423`–`B2425` add a strict key's
// recovery copy and its confirmation, the key check and the retention dry run
// with a purge button; `B2427` adds each compartment's health, backup and
// restore check. Every rule is the server's
// (`src/label_policy.py`); a control the server refuses comes back with its
// sentence, shown beside the label.
//
// Text only: label names and audit fields are typed by people.

import uiModule from './ui.js';

const $ = (id) => document.getElementById(id);

const COLORS = ['--label-health', '--label-legal', '--label-financial', '--label-confidential',
  '--label-trade-secret', '--label-custom'];
const CHOICES = {
  cloud_policy: [['allow', 'Cloud allowed, with notice'], ['baa_only', 'Cloud only where a BAA is on file'], ['local_only', 'Local models only']],
  key_mode: [['simple', 'Simple (derived from the app key)'], ['strict', 'Strict (an external key)']],
  isolation: [['standard', 'Standard'], ['airgap', 'Air-gapped (separate storage)']],
};
const FIELDS = [
  ['name', 'Name', 'text'],
  ['level', 'Level', 'number'],
  ['color_token', 'Colour', 'color'],
  ['cloud_policy', 'Cloud models', 'select'],
  ['isolation', 'Storage', 'select'],
  ['store_ref', 'Where separate storage lives', 'text'],
  ['key_mode', 'Key', 'select'],
  ['kek_ref', 'External key (env:NAME or a file outside the data folder)', 'text'],
  ['label_memory', 'Label-private memory', 'check'],
  ['export_allowed', 'Export allowed', 'check'],
  ['retention_days', 'Purge after (days, blank for never)', 'number'],
  ['hold_min_days', 'Minimum hold (days)', 'number'],
  ['audit_retention_days', 'Keep its audit (days)', 'number'],
  ['enabled', 'On', 'check'],
];

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = String(text);
  return n;
}

async function _json(url, opts = {}) {
  const res = await fetch(url, { credentials: 'same-origin', ...opts });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const why = (data && (data.detail || data.error)) || `${res.status}`;
    throw new Error(typeof why === 'string' ? why : JSON.stringify(why));
  }
  return data;
}

/** One control for a label field. */
function _control(field, kind, value) {
  let input;
  if (kind === 'select') {
    input = document.createElement('select');
    for (const [v, text] of CHOICES[field] || []) {
      const o = document.createElement('option');
      o.value = v; o.textContent = text;
      if (v === value) o.selected = true;
      input.appendChild(o);
    }
  } else if (kind === 'color') {
    input = document.createElement('select');
    for (const t of COLORS) {
      const o = document.createElement('option');
      o.value = t; o.textContent = t.replace('--label-', '').replace(/-/g, ' ');
      if (t === value) o.selected = true;
      input.appendChild(o);
    }
  } else if (kind === 'check') {
    input = document.createElement('input');
    input.type = 'checkbox';
    input.checked = !!value;
  } else {
    input = document.createElement('input');
    input.type = kind === 'number' ? 'number' : 'text';
    if (kind === 'number') { input.min = '0'; input.step = '1'; }
    input.value = value == null ? '' : String(value);
    input.autocomplete = 'off';
    input.spellcheck = false;
  }
  input.dataset.field = field;
  return input;
}

function _read(input) {
  const f = input.dataset.field;
  if (input.type === 'checkbox') return [f, input.checked];
  if (input.type === 'number') return [f, input.value === '' ? null : Number(input.value)];
  return [f, input.value];
}

/** A label's card: every control, its key's state, Save. */
function _labelCard(label, keyInfo, onSaved) {
  const card = _el('div', 'labels-admin-card');
  card.style.setProperty('--chat-label-color', `var(${label.color_token || '--label-custom'}, var(--accent))`);
  const head = _el('div', 'labels-admin-card-head');
  head.appendChild(_el('span', 'chat-label-name', label.name));
  head.appendChild(_el('span', 'labels-admin-state', label.enabled ? 'On' : 'Off'));
  card.appendChild(head);
  card.appendChild(_el('p', 'labels-admin-summary', label.summary || ''));
  if (label.blocker) card.appendChild(_el('p', 'labels-admin-blocker', label.blocker));
  if (keyInfo) {
    const k = keyInfo.mode === 'strict'
      ? (keyInfo.present
        ? `Strict key present${keyInfo.fingerprint_matches === false ? ', but its fingerprint changed' : ''}.`
        : `Strict key missing: ${keyInfo.detail || 'not found'}.`)
      : 'Simple key: derived from the app key.';
    card.appendChild(_el('p', 'labels-admin-key', k));
    if (keyInfo.mode === 'strict' && keyInfo.present && keyInfo.short) {
      card.appendChild(_el('p', 'labels-admin-blocker',
        'This key is shorter than 32 bytes, so a quantum computer would need less work to find it. Give new strict labels at least 32 random bytes; moving this label to a longer key is not possible yet.'));
    }
    if (keyInfo.locked) {
      card.appendChild(_el('p', 'labels-admin-blocker',
        'Its chats are locked until the key is back. Nothing in them is lost, and purges wait.'));
    }
    if (keyInfo.mode === 'strict' && keyInfo.present) card.appendChild(_recoveryRow(label, keyInfo, onSaved));
  }
  const grid = _el('div', 'labels-admin-grid');
  const inputs = [];
  for (const [field, text, kind] of FIELDS) {
    const lab = _el('label', 'labels-admin-field');
    lab.appendChild(_el('span', 'labels-admin-field-name', text));
    const input = _control(field, kind, label[field]);
    inputs.push(input);
    lab.appendChild(input);
    grid.appendChild(lab);
  }
  card.appendChild(grid);
  const row = _el('div', 'chat-label-actions');
  const msg = _el('span', 'labels-admin-msg');
  msg.setAttribute('role', 'status');
  const save = _el('button', 'chat-label-action is-primary', 'Save');
  save.type = 'button';
  save.addEventListener('click', async () => {
    const changes = {};
    for (const input of inputs) {
      const [f, v] = _read(input);
      if (JSON.stringify(v) !== JSON.stringify(label[f] ?? (input.type === 'checkbox' ? false : null))) changes[f] = v;
    }
    if (!Object.keys(changes).length) { msg.textContent = 'Nothing changed.'; return; }
    save.disabled = true;
    msg.textContent = 'Saving…';
    try {
      await _json(`/api/admin/labels/${encodeURIComponent(label.key)}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ changes }),
      });
      msg.textContent = 'Saved.';
      onSaved();
    } catch (e) {
      msg.textContent = e.message;
    } finally {
      save.disabled = false;
    }
  });
  row.append(save, msg);
  card.appendChild(row);
  return card;
}

/** `B2424`: a strict key's recovery copy, downloaded and then confirmed by
 *  typing back its fingerprint, before the label can be switched on. */
function _recoveryRow(label, keyInfo, onSaved) {
  const box = _el('div', 'labels-admin-recovery');
  box.appendChild(_el('p', keyInfo.recovery_confirmed ? 'labels-admin-ok' : 'labels-admin-warning',
    keyInfo.recovery_confirmed
      ? 'Recovery copy confirmed.'
      : 'Save the recovery copy somewhere off this server, then type its fingerprint to confirm. The label stays off until you do.'));
  const row = _el('div', 'chat-label-actions');
  const msg = _el('span', 'labels-admin-msg');
  msg.setAttribute('role', 'status');
  const dl = _el('button', 'chat-label-action', 'Download recovery copy');
  dl.type = 'button';
  dl.addEventListener('click', async () => {
    dl.disabled = true;
    try {
      const res = await fetch(`/api/admin/labels/${encodeURIComponent(label.key)}/recovery-copy`,
        { credentials: 'same-origin' });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error((data && data.detail) || `${res.status}`);
      }
      const blob = await res.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `pantheon-${label.key}-key-recovery.txt`;
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
      msg.textContent = 'Downloaded. Keep it off this server.';
    } catch (e) {
      msg.textContent = e.message;
    } finally {
      dl.disabled = false;
    }
  });
  row.appendChild(dl);
  if (!keyInfo.recovery_confirmed) {
    const fp = document.createElement('input');
    fp.type = 'text'; fp.placeholder = 'Fingerprint from the copy'; fp.maxLength = 80;
    fp.autocomplete = 'off'; fp.spellcheck = false;
    fp.setAttribute('aria-label', `Fingerprint for ${label.name}`);
    const ok = _el('button', 'chat-label-action is-primary', 'Confirm');
    ok.type = 'button';
    ok.addEventListener('click', async () => {
      const typed = fp.value.trim();
      if (!typed) return;
      ok.disabled = true;
      try {
        await _json(`/api/admin/labels/${encodeURIComponent(label.key)}/recovery-confirm`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ fingerprint: typed }),
        });
        uiModule.showToast(`Recovery copy confirmed for ${label.name}.`);
        onSaved();
      } catch (e) {
        msg.textContent = e.message;
      } finally {
        ok.disabled = false;
      }
    });
    row.append(fp, ok);
  }
  row.appendChild(msg);
  box.appendChild(row);
  return box;
}

/** `B2425` / `B2423`: check the keys now, and the retention dry run with a
 *  purge button. The nightly run does the same purge on its own. */
function _health(onChanged) {
  const box = _el('div', 'labels-admin-health');
  box.appendChild(_el('h4', 'usage-subhead', 'Keys and retention'));
  const keyRow = _el('div', 'chat-label-actions');
  const keyMsg = _el('span', 'labels-admin-msg');
  keyMsg.setAttribute('role', 'status');
  const check = _el('button', 'chat-label-action', 'Check keys now');
  check.type = 'button';
  check.addEventListener('click', async () => {
    check.disabled = true;
    try {
      const r = await _json('/api/admin/labels/key-health', { method: 'POST' });
      const locked = [...(r.locked || []), ...(r.still_locked || [])];
      keyMsg.textContent = locked.length
        ? `Locked: ${locked.join(', ')}.${(r.restored || []).length ? ` Back: ${r.restored.join(', ')}.` : ''}`
        : ((r.restored || []).length ? `Back: ${r.restored.join(', ')}. Every key is present.` : 'Every key is present.');
      if ((r.locked || []).length || (r.restored || []).length) onChanged();
    } catch (e) {
      keyMsg.textContent = e.message;
    } finally {
      check.disabled = false;
    }
  });
  keyRow.append(keyMsg, check);
  box.appendChild(keyRow);

  const out = _el('div', 'labels-admin-retention');
  const runRow = _el('div', 'chat-label-actions');
  const runMsg = _el('span', 'labels-admin-msg');
  runMsg.setAttribute('role', 'status');
  const run = _el('button', 'chat-label-action', 'Purge due chats now');
  run.type = 'button';
  const draw = (plan) => {
    out.textContent = '';
    const sets = (plan && plan.sets) || [];
    const withRule = sets.filter((e) => e.retention_days || e.paused || e.conflict);
    if (!withRule.length) {
      out.appendChild(_el('p', 'labels-admin-summary', 'No labeled chat has a purge rule.'));
    }
    for (const e of withRule) {
      const names = (e.names || []).join(' · ') || e.label_set;
      let line = `${names}: `;
      if (e.paused) line += e.paused;
      else if (!e.retention_days) line += 'kept until deleted.';
      else line += `${e.due_count} chat${e.due_count === 1 ? '' : 's'} due (idle ${e.retention_days} days`
        + `${e.hold_min_days ? `, held ${e.hold_min_days}` : ''}).`;
      if (e.conflict) line += ' The purge comes before the hold, so the hold wins.';
      out.appendChild(_el('p', e.paused ? 'labels-admin-blocker' : 'labels-admin-summary', line));
    }
    run.disabled = !(plan && plan.due_total);
    runMsg.textContent = plan && plan.due_total
      ? `${plan.due_total} chat${plan.due_total === 1 ? '' : 's'} due. The nightly run purges them anyway.`
      : 'Nothing due.';
  };
  const refresh = async () => {
    try { draw(await _json('/api/admin/labels/retention')); } catch (e) { runMsg.textContent = e.message; }
  };
  run.addEventListener('click', async () => {
    const ok = await uiModule.styledConfirm(
      'Purge the chats now due? They are deleted with their keys and cannot be brought back.',
      { confirmText: 'Purge', danger: true });
    if (!ok) return;
    run.disabled = true;
    try {
      const done = await _json('/api/admin/labels/retention/run', { method: 'POST' });
      uiModule.showToast(`Purged ${done.purged_total} chat${done.purged_total === 1 ? '' : 's'}.`);
      refresh();
    } catch (e) {
      uiModule.showError(`Could not purge: ${e.message}`);
      run.disabled = false;
    }
  });
  runRow.append(runMsg, run);
  box.append(out, runRow);
  refresh();
  return box;
}

/** `B2427`: each air-gapped compartment, whether it opens, its chats, its
 *  last backup and restore check, with Back up now and Restore check. The
 *  nightly run backs every one up on its own. */
function _when(iso) {
  return iso ? new Date(iso).toLocaleString() : 'never';
}

function _compartments(list, onChanged) {
  const box = _el('div', 'labels-admin-compartments');
  box.appendChild(_el('h4', 'usage-subhead', 'Separate storage'));
  if (!list.length) {
    box.appendChild(_el('p', 'labels-admin-summary',
      'No compartment yet. One is made the first time a chat takes an air-gapped label.'));
    return box;
  }
  for (const c of list) {
    const card = _el('div', 'labels-admin-card labels-admin-compartment');
    const names = (c.id || '').split('+').join(' · ');
    card.appendChild(_el('p', 'chat-label-name', names));
    card.appendChild(_el('p', c.opens ? 'labels-admin-summary' : 'labels-admin-blocker',
      c.opens ? `${c.chats} chat${c.chats === 1 ? '' : 's'}, ${c.messages} message${c.messages === 1 ? '' : 's'}, at ${c.location}.`
        : `Does not open: ${c.problem || 'unknown'}. Its chats are listed, never deleted.`));
    const restore = c.last_restore_check_at
      ? `${c.last_restore_ok ? 'passed' : 'failed'} ${_when(c.last_restore_check_at)}${c.last_restore_detail ? ` (${c.last_restore_detail})` : ''}`
      : 'never run';
    card.appendChild(_el('p', c.last_restore_check_at && !c.last_restore_ok ? 'labels-admin-blocker' : 'labels-admin-summary',
      `Last backup ${_when(c.last_backup_at)}. Restore check ${restore}.`));
    const row = _el('div', 'chat-label-actions');
    const msg = _el('span', 'labels-admin-msg');
    msg.setAttribute('role', 'status');
    const backup = _el('button', 'chat-label-action', 'Back up now');
    backup.type = 'button';
    const check = _el('button', 'chat-label-action', 'Restore check');
    check.type = 'button';
    const path = encodeURIComponent(c.id);
    backup.addEventListener('click', async () => {
      backup.disabled = true;
      try {
        const r = await _json(`/api/admin/labels/compartments/${path}/backup`, { method: 'POST' });
        uiModule.showToast(`Backed up ${r.chats} chat${r.chats === 1 ? '' : 's'} with their keys.`);
        onChanged();
      } catch (e) {
        msg.textContent = e.message;
        backup.disabled = false;
      }
    });
    check.addEventListener('click', async () => {
      check.disabled = true;
      msg.textContent = 'Restoring the newest backup into a scratch folder…';
      try {
        const r = await _json(`/api/admin/labels/compartments/${path}/restore-check`, { method: 'POST' });
        msg.textContent = r.ok
          ? `Passed: ${r.opened} of ${r.sampled} messages opened, audit chain intact.`
          : `Failed: ${r.why || 'see the audit'}.`;
        onChanged();
      } catch (e) {
        msg.textContent = e.message;
      } finally {
        check.disabled = false;
      }
    });
    row.append(msg, backup, check);
    card.appendChild(row);
    box.appendChild(card);
  }
  return box;
}

/** What any set of labels allows together. */
function _preview(labels) {
  const box = _el('div', 'labels-admin-preview');
  box.appendChild(_el('h4', 'usage-subhead', 'What labels allow together'));
  const picks = _el('div', 'chat-label-picks');
  const out = _el('p', 'chat-label-summary');
  out.setAttribute('role', 'status');
  const picked = new Set();
  const refresh = async () => {
    if (!picked.size) { out.textContent = 'Pick labels to see their combined policy.'; return; }
    try {
      const qs = new URLSearchParams({ labels: [...picked].join(',') });
      const pol = await _json(`/api/labels/policy?${qs}`);
      const extra = pol.retention_conflict ? ' Their purge comes before their hold; the hold wins.' : '';
      out.textContent = `${(pol.names || []).join(' · ')}: ${pol.summary || ''}.${extra}`;
    } catch (e) { out.textContent = e.message; }
  };
  for (const l of labels) {
    const lab = _el('label', 'chat-label-pick');
    const box2 = document.createElement('input');
    box2.type = 'checkbox';
    box2.addEventListener('change', () => { if (box2.checked) picked.add(l.key); else picked.delete(l.key); refresh(); });
    lab.append(box2, _el('span', 'chat-label-name', l.name));
    picks.appendChild(lab);
  }
  box.append(picks, out);
  refresh();
  return box;
}

/** Draw the catalog, keys, conflicts and chain. */
export async function load() {
  const body = $('labels-admin-body');
  if (!body) return null;
  body.textContent = 'Loading…';
  let data;
  try {
    data = await _json('/api/admin/labels');
  } catch (e) {
    uiModule.renderEmptyState(body, {
      kind: 'error', className: 'usage-empty', title: 'Could not load the labels',
      reason: e.message, onRetry: () => load(),
    });
    return null;
  }
  body.textContent = '';
  const keys = data.keys || {};
  const warn = _el('p', 'labels-admin-warning', keys.simple_warning || '');
  body.appendChild(warn);
  const keyRow = _el('div', 'chat-label-actions');
  keyRow.appendChild(_el('span', 'labels-admin-msg', `Simple key generation ${keys.simple_generation ?? 1}.`));
  const rotate = _el('button', 'chat-label-action', 'Rotate the simple key');
  rotate.type = 'button';
  rotate.addEventListener('click', async () => {
    const ok = await uiModule.styledConfirm(
      'Rotate the simple key? Every simple-mode label key is re-wrapped under a new one; no message is re-encrypted.',
      { confirmText: 'Rotate' });
    if (!ok) return;
    rotate.disabled = true;
    try {
      const done = await _json('/api/admin/labels/rotate-key', { method: 'POST' });
      uiModule.showToast(`Re-wrapped ${done.rewrapped} key${done.rewrapped === 1 ? '' : 's'}.`);
      load();
    } catch (e) {
      uiModule.showError(`Could not rotate the key: ${e.message}`);
    } finally {
      rotate.disabled = false;
    }
  });
  keyRow.appendChild(rotate);
  body.appendChild(keyRow);

  const chain = data.chain || {};
  body.appendChild(_el('p', chain.ok ? 'labels-admin-ok' : 'labels-admin-blocker',
    chain.ok ? `Audit chain intact (${chain.checked ?? 0} rows).`
      : `Audit chain broken at row ${chain.broken_at ?? '?'}: ${chain.why || 'a row was changed or removed'}.`));
  for (const c of data.conflicts || []) body.appendChild(_el('p', 'labels-admin-blocker', c.sentence));

  const byKey = new Map(((keys.labels) || []).map((k) => [k.key, k]));
  const list = _el('div', 'labels-admin-list');
  for (const label of data.labels || []) list.appendChild(_labelCard(label, byKey.get(label.key), () => load()));
  body.appendChild(list);

  const add = _el('div', 'chat-label-actions');
  const name = document.createElement('input');
  name.type = 'text'; name.placeholder = 'New label name'; name.maxLength = 40;
  name.autocomplete = 'off';
  const addBtn = _el('button', 'chat-label-action', 'Add label');
  addBtn.type = 'button';
  addBtn.addEventListener('click', async () => {
    const n = name.value.trim();
    if (!n) return;
    addBtn.disabled = true;
    try {
      await _json('/api/admin/labels', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: n, changes: {} }),
      });
      uiModule.showToast(`Added ${n}. It stays off until you switch it on.`);
      load();
    } catch (e) {
      uiModule.showError(e.message);
    } finally {
      addBtn.disabled = false;
    }
  });
  add.append(name, addBtn);
  body.appendChild(add);
  body.appendChild(_preview(data.labels || []));
  body.appendChild(_health(() => load()));
  body.appendChild(_compartments(data.compartments || [], () => load()));
  return data;
}

function _auditQuery() {
  const qs = new URLSearchParams({ limit: '200' });
  const action = $('labels-audit-action')?.value || '';
  const label = ($('labels-audit-label')?.value || '').trim();
  const owner = ($('labels-audit-owner')?.value || '').trim();
  if (action) qs.set('action', action);
  if (label) qs.set('label', label);
  if (owner) qs.set('owner', owner);
  return qs;
}

/** Draw the label audit, newest first, with the chain's verdict. */
export async function loadAudit() {
  const body = $('labels-audit-body');
  if (!body) return null;
  body.textContent = 'Loading…';
  let data;
  try {
    data = await _json(`/api/admin/labels/audit?${_auditQuery()}`);
  } catch (e) {
    uiModule.renderEmptyState(body, {
      kind: 'error', className: 'usage-empty', title: 'Could not load the label audit',
      reason: e.message, onRetry: () => loadAudit(),
    });
    return null;
  }
  body.textContent = '';
  const rows = data.rows || [];
  if (!rows.length) { body.appendChild(_el('p', 'usage-empty', 'Nothing recorded yet.')); return data; }
  const table = _el('table', 'usage-table');
  const head = _el('tr');
  for (const h of ['When', 'Action', 'Labels', 'Account', 'By', 'Chat', 'Detail']) head.appendChild(_el('th', null, h));
  const thead = _el('thead'); thead.appendChild(head); table.appendChild(thead);
  const tbody = _el('tbody');
  for (const r of rows) {
    const tr = _el('tr');
    tr.appendChild(_el('td', null, String(r.ts || '').replace('T', ' ').replace(/\.\d+Z?$|Z$/, '')));
    tr.appendChild(_el('td', null, r.action));
    tr.appendChild(_el('td', null, (r.labels || []).join(' · ')));
    tr.appendChild(_el('td', null, r.owner || ''));
    tr.appendChild(_el('td', null, r.actor || ''));
    tr.appendChild(_el('td', null, r.session_id ? String(r.session_id).slice(0, 8) : ''));
    tr.appendChild(_el('td', null, r.detail && Object.keys(r.detail).length ? JSON.stringify(r.detail) : ''));
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  body.appendChild(table);
  return data;
}

/** The audit as a CSV download (itself audited by the server). */
export async function downloadAuditCsv() {
  const qs = _auditQuery();
  qs.set('format', 'csv');
  try {
    const res = await fetch(`/api/admin/labels/audit?${qs}`, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`${res.status}`);
    const blob = await res.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'label-audit.csv';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
  } catch (e) {
    uiModule.showError(`Could not download the audit: ${e.message}`);
  }
}

let _wired = false;

/** Called by `admin.js` the first time the panel opens, and on every open. */
export function open() {
  if (!_wired) {
    _wired = true;
    $('labels-audit-refresh')?.addEventListener('click', () => loadAudit());
    $('labels-audit-csv')?.addEventListener('click', () => downloadAuditCsv());
  }
  load();
  loadAudit();
}

export default { open, load, loadAudit, downloadAuditCsv };
