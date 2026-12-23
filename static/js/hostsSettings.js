// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2660`. Settings → Host access: the hosts Apollo may reach to diagnose
// (`src/hosts.py`, `routes/host_routes.py`).
//
// Drawn from `GET /api/hosts`, which never carries a token — only that one is
// set. A token is typed into a password field, sent once, and the field is
// emptied whatever the answer; on an edit, a blank one keeps the token already
// stored. Refusals are the server's sentences. An admin sees every host and
// may give one to a person or a group; anyone else sets up their own.

const $ = (id) => document.getElementById(id);
const BACKEND_WORDS = { netagent: 'network agent' };
let _wired = false;
let _editing = null;   // the host being edited, or null when adding one
let _admin = false;

function _say(text, { error = false } = {}) {
  const out = $('hosts-result');
  if (!out) return;
  out.textContent = text || '';
  out.hidden = !text;
  out.classList.toggle('git-settings-error', !!error);
}

// Every path is spelled whole where it is called, so `check-unreachable.py`
// sees each route's caller.
async function _call(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method,
      credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (_) {
    return { ok: false, status: 0, sentence: "Pantheon's server did not answer. Nothing was changed." };
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) return { ok: false, status: res.status, sentence: (data && data.detail) || 'That was not done.' };
  return { ok: true, status: res.status, data };
}

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

function _btn(label, onClick) {
  const b = _el('button', 'memory-toolbar-btn', label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

function _resetForm() {
  _editing = null;
  ['hosts-name', 'hosts-address', 'hosts-secret', 'hosts-instances', 'hosts-owner']
    .forEach((id) => { const n = $(id); if (n) n.value = ''; });
  const g = $('hosts-group'); if (g) g.value = '';
  const name = $('hosts-name'); if (name) name.disabled = false;
  $('hosts-form-title').textContent = 'Add a host';
  $('hosts-save').textContent = 'Add it';
  $('hosts-cancel').hidden = true;
  const secret = $('hosts-secret'); if (secret) secret.placeholder = '';
}

function _edit(host) {
  _editing = host;
  $('hosts-name').value = host.name;
  $('hosts-address').value = host.address;
  $('hosts-secret').value = '';
  $('hosts-secret').placeholder = host.has_secret ? 'Blank keeps the one stored' : '';
  $('hosts-instances').value = (host.instances || []).join(', ');
  if (_admin) {
    $('hosts-owner').value = host.owner || '';
    $('hosts-group').value = host.group_id || '';
  }
  $('hosts-form-title').textContent = `Edit “${host.name}”`;
  $('hosts-save').textContent = 'Save';
  $('hosts-cancel').hidden = false;
  _say('');
  $('hosts-address').focus();
}

function _whose(host) {
  if (host.local) return 'the machine Pantheon\u2019s network agent runs on (Settings \u2192 Networks)';
  if (host.group_id) return 'a group\u2019s';
  if (host.owner) return `${host.owner}\u2019s`;
  return 'the install\u2019s';
}

function _row(host) {
  const row = _el('div', 'git-host-row' + (host.enabled ? '' : ' hosts-host-off'));
  const text = _el('div', 'git-host-text');
  text.appendChild(_el('span', 'git-host-name', host.name));
  const also = (host.instances || []).length ? ` · telemetry calls it ${host.instances.join(', ')}` : '';
  text.appendChild(_el('span', 'git-host-sub',
    `${BACKEND_WORDS[host.backend] || host.backend} at ${host.address} · ${_whose(host)}${also}`));
  row.appendChild(text);
  const line = _el('p', 'hosts-test-line', '');
  line.hidden = true;
  row.appendChild(_btn('Test', async () => {
    line.hidden = false;
    line.textContent = 'Asking\u2026';
    const r = await _call('POST', `/api/hosts/${encodeURIComponent(host.id)}/test`);
    line.textContent = r.ok ? r.data.sentence : r.sentence;
  }));
  if (!host.local) {
    row.appendChild(_btn('Edit', () => _edit(host)));
    row.appendChild(_btn(host.enabled ? 'Turn off' : 'Turn on', async () => {
      const r = await _call('PATCH', `/api/hosts/${encodeURIComponent(host.id)}`, { enabled: !host.enabled });
      if (!r.ok) { _say(r.sentence, { error: true }); return; }
      await _load();
    }));
    row.appendChild(_btn('Remove', async () => {
      const r = await _call('DELETE', `/api/hosts/${encodeURIComponent(host.id)}`);
      if (!r.ok) { _say(r.sentence, { error: true }); return; }
      if (_editing && _editing.id === host.id) _resetForm();
      _say(`Removed “${host.name}”.`);
      await _load();
    }));
  }
  row.appendChild(line);
  return row;
}

async function _groups() {
  const sel = $('hosts-group');
  if (!sel || sel.dataset.filled) return;
  const r = await _call('GET', '/api/groups?all=true');
  if (!r.ok) return;
  (r.data.groups || []).filter((g) => !g.archived).forEach((g) => {
    const o = document.createElement('option');
    o.value = g.id;
    o.textContent = g.name;
    sel.appendChild(o);
  });
  sel.dataset.filled = '1';
}

async function _load() {
  const list = $('hosts-list');
  const off = $('hosts-off');
  const body = $('hosts-body');
  const form = $('hosts-form-card');
  const r = await _call('GET', '/api/hosts');
  if (!r.ok) {
    if (off) { off.textContent = r.sentence; off.hidden = false; }
    if (body) body.hidden = true;
    if (form) form.hidden = true;
    return;
  }
  if (off) off.hidden = true;
  if (body) body.hidden = false;
  if (form) form.hidden = false;
  _admin = !!r.data.admin;
  const ownerRow = $('hosts-owner-row');
  if (ownerRow) ownerRow.hidden = !_admin;
  if (_admin) await _groups();
  if (!list) return;
  list.textContent = '';
  const hosts = r.data.hosts || [];
  if (!hosts.length) {
    list.appendChild(_el('div', 'admin-toggle-sub', 'No host yet. Add one below.'));
    return;
  }
  hosts.forEach((h) => list.appendChild(_row(h)));
}

async function _save() {
  const body = {
    name: $('hosts-name').value.trim(),
    address: $('hosts-address').value.trim(),
    instances: $('hosts-instances').value.trim(),
    backend: 'netagent',
  };
  const secret = $('hosts-secret').value;
  if (secret) body.secret = secret;
  if (_admin) {
    body.owner = $('hosts-owner').value.trim();
    body.group_id = $('hosts-group').value;
  }
  const r = _editing
    ? await _call('PATCH', `/api/hosts/${encodeURIComponent(_editing.id)}`, body)
    : await _call('POST', '/api/hosts', body);
  $('hosts-secret').value = '';
  if (!r.ok) { _say(r.sentence, { error: true }); return; }
  _say(_editing ? `Saved “${r.data.host.name}”.` : `Added “${r.data.host.name}”. Press Test to ask it what it answers.`);
  _resetForm();
  await _load();
}

export async function open() {
  if (!_wired) {
    _wired = true;
    $('hosts-save')?.addEventListener('click', _save);
    $('hosts-cancel')?.addEventListener('click', () => { _resetForm(); _say(''); });
  }
  await _load();
}
