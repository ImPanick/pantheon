// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2595`. Settings → Telemetry: the Prometheus and Grafana sources the
// agent's `telemetry` tool reads (`src/telemetry_sources.py`).
//
// Drawn from `GET /api/telemetry/sources`, which never carries a token or a
// password — only that one is set. A secret is typed into a password field,
// sent once, and the field is emptied whatever the answer; on an edit, a blank
// one keeps the secret already stored. Refusals are the server's sentences
// (`routes/telemetry_routes.py`).

const $ = (id) => document.getElementById(id);
const KIND_WORDS = { prometheus: 'Prometheus API', grafana: 'Grafana' };
const AUTH_WORDS = { none: 'no sign-in', bearer: 'bearer token', basic: 'user name and password' };
let _wired = false;
let _editing = null;   // the source being edited, or null when linking a new one

function _say(text, { error = false } = {}) {
  const out = $('telemetry-result');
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
    return { ok: false, sentence: "Pantheon's server did not answer. Nothing was changed." };
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) return { ok: false, sentence: (data && data.detail) || 'That was not done.' };
  return { ok: true, data };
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

/** Which fields the kind and the sign-in ask for. */
function _showFields() {
  const kind = $('telemetry-kind')?.value || 'prometheus';
  const auth = $('telemetry-auth')?.value || 'none';
  const uidRow = $('telemetry-uid-row');
  if (uidRow) uidRow.hidden = kind !== 'grafana';
  const userField = $('telemetry-username-field');
  if (userField) userField.hidden = auth !== 'basic';
  const secretField = $('telemetry-secret-field');
  if (secretField) secretField.hidden = auth === 'none';
  const secret = $('telemetry-secret');
  if (secret) {
    secret.placeholder = _editing && _editing.has_secret && _editing.auth === auth
      ? 'Blank keeps the one stored' : '';
  }
}

function _resetForm() {
  _editing = null;
  ['telemetry-name', 'telemetry-url', 'telemetry-uid', 'telemetry-username', 'telemetry-secret']
    .forEach((id) => { const n = $(id); if (n) n.value = ''; });
  const kind = $('telemetry-kind'); if (kind) kind.value = 'prometheus';
  const auth = $('telemetry-auth'); if (auth) auth.value = 'none';
  const title = $('telemetry-form-title'); if (title) title.textContent = 'Link a source';
  const save = $('telemetry-save'); if (save) save.textContent = 'Link it';
  const cancel = $('telemetry-cancel'); if (cancel) cancel.hidden = true;
  _showFields();
}

function _edit(source) {
  _editing = source;
  $('telemetry-name').value = source.name;
  $('telemetry-kind').value = source.kind;
  $('telemetry-url').value = source.url;
  $('telemetry-uid').value = source.datasource_uid || '';
  $('telemetry-auth').value = source.auth;
  $('telemetry-username').value = source.username || '';
  $('telemetry-secret').value = '';
  $('telemetry-form-title').textContent = `Edit “${source.name}”`;
  $('telemetry-save').textContent = 'Save';
  $('telemetry-cancel').hidden = false;
  _showFields();
  _say('');
  $('telemetry-name').focus();
}

function _row(source) {
  const row = _el('div', `git-host-row${source.enabled ? '' : ' telemetry-source-off'}`);
  row.appendChild(_el('span', 'git-host-name', source.name));
  const where = source.url + (source.kind === 'grafana' ? ` · datasource ${source.datasource_uid}` : '');
  row.appendChild(_el('span', 'git-host-user', `${KIND_WORDS[source.kind] || source.kind} at ${where}`));
  row.appendChild(_el('span', 'git-host-since',
    AUTH_WORDS[source.auth] + (source.auth !== 'none' && !source.has_secret ? ' (none stored)' : '')
    + (source.enabled ? '' : ' · off')));
  const line = _el('p', 'telemetry-test-line');
  line.hidden = true;
  const test = _btn('Test', async () => {
    test.disabled = true;
    line.hidden = false;
    line.textContent = 'Asking…';
    const r = await _call('POST', `/api/telemetry/sources/${encodeURIComponent(source.id)}/test`);
    line.textContent = r.ok ? r.data.sentence : r.sentence;
    test.disabled = false;
  });
  test.classList.add('git-host-replace');
  row.appendChild(test);
  row.appendChild(_btn('Edit', () => _edit(source)));
  row.appendChild(_btn(source.enabled ? 'Turn off' : 'Turn on', async () => {
    const r = await _call('PATCH', `/api/telemetry/sources/${encodeURIComponent(source.id)}`,
      { enabled: !source.enabled });
    if (!r.ok) { _say(r.sentence, { error: true }); return; }
    _say('');
    await _load();
  }));
  row.appendChild(_btn('Unlink', async () => {
    if (!window.confirm(`Unlink “${source.name}” and forget its sign-in?`)) return;
    const r = await _call('DELETE', `/api/telemetry/sources/${encodeURIComponent(source.id)}`);
    if (!r.ok) { _say(r.sentence, { error: true }); return; }
    if (_editing && _editing.id === source.id) _resetForm();
    _say(`Unlinked “${source.name}”.`);
    await _load();
  }));
  row.appendChild(line);
  return row;
}

async function _load() {
  const list = $('telemetry-sources-list');
  if (!list) return;
  const r = await _call('GET', '/api/telemetry/sources');
  list.textContent = '';
  if (!r.ok) {
    list.appendChild(_el('p', 'git-hosts-empty', r.sentence));
    return;
  }
  const sources = r.data.sources || [];
  if (!sources.length) {
    list.appendChild(_el('p', 'git-hosts-empty',
      'Nothing is linked, so the agent has no telemetry tool. Link a source below.'));
    return;
  }
  sources.forEach((s) => list.appendChild(_row(s)));
}

async function _save() {
  const auth = $('telemetry-auth').value;
  const body = {
    name: $('telemetry-name').value.trim(),
    kind: $('telemetry-kind').value,
    url: $('telemetry-url').value.trim(),
    datasource_uid: $('telemetry-uid').value.trim(),
    auth,
    username: $('telemetry-username').value.trim(),
  };
  const secretBox = $('telemetry-secret');
  if (secretBox.value) body.secret = secretBox.value;
  secretBox.value = '';
  const save = $('telemetry-save');
  save.disabled = true;
  const r = _editing
    ? await _call('PATCH', `/api/telemetry/sources/${encodeURIComponent(_editing.id)}`, body)
    : await _call('POST', '/api/telemetry/sources', body);
  save.disabled = false;
  if (!r.ok) { _say(r.sentence, { error: true }); return; }
  const name = r.data.source.name;
  const was = _editing;
  _resetForm();
  _say(was ? `Saved “${name}”.` : `Linked “${name}”. Test it in the list above.`);
  await _load();
}

function _wire() {
  if (_wired) return;
  _wired = true;
  $('telemetry-kind')?.addEventListener('change', _showFields);
  $('telemetry-auth')?.addEventListener('change', _showFields);
  $('telemetry-save')?.addEventListener('click', _save);
  $('telemetry-cancel')?.addEventListener('click', () => { _resetForm(); _say(''); });
}

export async function open() {
  _wire();
  _showFields();
  await _load();
}

export const _test = { _row, _showFields, _resetForm };
