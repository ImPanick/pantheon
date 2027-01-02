// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/auditTrail.js — `B2745`, `B2747`. Settings → Audit trail.
//
// Two things an admin comes here for. To read what was done: the four audit
// trails together (`/api/admin/audit/trail`), whether each one's chain holds,
// and a CSV. And to have it kept somewhere else: the systems the trail is
// sent to (`/api/admin/audit/destinations`), a test that shows exactly what
// the far end answered, how far each has got and what stops it.
//
// A credential is typed into a password field, sent once and the field is
// emptied whatever the answer; it never comes back from the server. Built
// with DOM calls: names in a trail are whatever somebody signed up with.

import uiModule from './ui.js';

const $ = (id) => document.getElementById(id);
const TRAILS = { auth: 'Sign-ins and accounts', admin_audit: 'Admin changes', access_audit: 'Groups and shares', label_audit: 'Labeled chats' };
const KIND_WORDS = { syslog: 'Syslog', splunk: 'Splunk HEC', elastic: 'Elasticsearch / OpenSearch', otlp: 'OpenTelemetry logs', webhook: 'HTTPS POST' };
const OUTCOMES = { ok: 'ok', refused: 'refused', error: 'failed' };
const VIA = { browser: 'in the browser', token: 'with an API token', assistant: 'through their assistant', system: 'by Pantheon itself' };
/** What each kind asks for: [value, words] for the sign-in, the address's example, what the secret is called. */
const FORM = {
  syslog: { auth: [], address: 'siem.example.lan:6514' },
  splunk: { auth: [['splunk', 'HEC token']], address: 'https://splunk.example.lan:8088', secret: 'HTTP Event Collector token' },
  elastic: { auth: [['api_key', 'API key'], ['basic', 'User name and password'], ['none', 'None']], address: 'https://es.example.lan:9200' },
  otlp: { auth: [['none', 'None'], ['bearer', 'Bearer token'], ['basic', 'User name and password']], address: 'https://collector.example.lan:4318' },
  webhook: { auth: [['bearer', 'Bearer token'], ['none', 'None']], address: 'https://logs.example.lan/pantheon' },
};
const SECRET_WORDS = { api_key: 'API key (encoded)', basic: 'Password', bearer: 'Token' };

let _wired = false;
let _editing = null;    // the destination being changed, or null for a new one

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

function _say(text, bad = false) {
  const out = $('audit-result');
  if (!out) return;
  out.textContent = text || '';
  out.hidden = !text;
  out.classList.toggle('git-settings-error', !!bad);
}

// Every path is spelled whole where it is called, so `check-unreachable.py`
// sees each route's caller.
async function _call(method, path, body) {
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
  if (!res.ok) return { ok: false, sentence: (data && data.detail) || `That was not done (${res.status}).` };
  return { ok: true, data };
}

function _when(ts) {
  return ts ? String(ts).replace('T', ' ').replace(/\.\d+Z?$|Z$/, '') : '';
}

function _ago(ts) {
  const s = Math.max(0, (Date.now() - Date.parse(ts)) / 1000);
  if (s < 90) return 'just now';
  if (s < 5400) return `${Math.round(s / 60)} minutes ago`;
  if (s < 172800) return `${Math.round(s / 3600)} hours ago`;
  return `${Math.round(s / 86400)} days ago`;
}

// ── the trail ───────────────────────────────────────────────────────────────

/** One trail's chain, as a line a person reads. */
export function chainWords(kind, c, keptDays) {
  const name = TRAILS[kind] || kind;
  if (!c.ok) return { text: `${name}: changed at row ${c.broken_at}. ${c.why[0].toUpperCase()}${c.why.slice(1)}.`, bad: true };
  const parts = [c.checked ? `${c.checked} rows check out, none changed or removed` : 'nothing recorded yet'];
  if (c.unchained) parts.push(`${c.unchained} older rows are from before this check and cannot be vouched for`);
  if (c.erased) parts.push(`${c.erased} blanked when an account was erased or a label's retention ended, each on record`);
  // The sign-ins' window is the one an admin sets; the others are fixed.
  const where = kind === 'auth' ? ' (Settings, System sets how long)' : '';
  if (keptDays === 0) parts.push(`kept for ever${where}`);
  else if (keptDays) parts.push(`kept ${keptDays >= 730 ? `${Math.round(keptDays / 365)} years` : `${keptDays} days`}${where}`);
  if (c.unhashed_after) {
    return { text: `${name}: ${parts.join('; ')}; ${c.unhashed_after} rows without a hash were added since. An older copy of Pantheon does that during an upgrade; nothing else of Pantheon's does.`, bad: true };
  }
  return { text: `${name}: ${parts.join('; ')}.`, bad: false };
}

async function _loadHealth() {
  const box = $('audit-health');
  if (!box) return;
  const r = await _call('GET', '/api/admin/audit/health');
  box.replaceChildren();
  if (!r.ok) { box.append(_el('div', 'admin-toggle-sub git-settings-error', r.sentence)); return; }
  Object.keys(TRAILS).forEach((kind) => {
    const said = chainWords(kind, r.data.chains[kind], (r.data.kept_days || {})[kind]);
    box.append(_el('div', `admin-toggle-sub${said.bad ? ' git-settings-error' : ''}`, said.text));
  });
}

/** What a row says beyond who, whom and when. */
export function detailWords(row) {
  const d = { ...(row.detail || {}) };
  if (d.erased) return 'The person was erased; what is left is that it happened.';
  const out = [];
  if (Array.isArray(d.changes)) {
    out.push(d.changes.map((c) => ('to' in c ? `${c.setting}: ${c.from ?? 'unset'} → ${c.to ?? 'unset'}` : c.setting)).join(', '));
    delete d.changes;
  }
  if (Array.isArray(d.ids)) { out.push(d.ids.join(', ')); delete d.ids; }
  if (row.kind === 'admin_audit') {
    if (d.via) out.push(VIA[d.via] || d.via);
    ['via', 'route', 'gate', 'request'].forEach((k) => delete d[k]);
    if (d.status && d.status < 400) delete d.status;
  }
  Object.entries(d).forEach(([k, v]) => {
    if (v === null || v === '' || (Array.isArray(v) && !v.length)) return;
    out.push(`${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`);
  });
  return out.join(' · ');
}

function _filters() {
  const qs = new URLSearchParams();
  const kind = $('audit-kind')?.value;
  const party = ($('audit-party')?.value || '').trim();
  if (kind) qs.set('kinds', kind);
  if ($('audit-outcome')?.value === 'failures') qs.set('outcome', 'failures');
  if (party) qs.set('party', party);
  return qs;
}

// An edit supersedes a read immediately, including the time before its
// debounced request starts. Refresh and a select change absorb that timer.
let trailVersion = 0;
let trailTimer;
function _loadTrail({ debounce = false } = {}) {
  const body = $('audit-body');
  if (!body) return;
  const version = ++trailVersion;
  clearTimeout(trailTimer);
  if (body.contains(document.activeElement)) $('audit-refresh')?.focus({ preventScroll: true });
  body.setAttribute('aria-busy', 'true');
  body.replaceChildren();
  $('audit-summary').textContent = 'Loading audit entries…';
  const qs = _filters();
  const csv = $('audit-csv');
  if (csv) csv.href = `/api/admin/audit/trail.csv?${qs}`;
  const filtered = [...qs.keys()].length > 0;
  qs.set('limit', $('audit-limit')?.value || '100');
  if (debounce) {
    trailTimer = setTimeout(() => _readTrail(body, version, qs, filtered), 300);
    return;
  }
  return _readTrail(body, version, qs, filtered);
}

async function _readTrail(body, version, qs, filtered) {
  const r = await _call('GET', `/api/admin/audit/trail?${qs}`);
  if (version !== trailVersion) return;
  const summary = $('audit-summary');
  summary.textContent = '';
  body.setAttribute('aria-busy', 'false');
  if (!r.ok || !Array.isArray(r.data?.rows)) {
    uiModule.renderEmptyState(body, { kind: 'error', className: 'usage-empty', title: 'Could not load the audit trail',
      reason: r.ok ? 'The server returned an unreadable response.' : r.sentence, onRetry: _loadTrail });
    return;
  }
  const rows = r.data.rows;
  if (!rows.length) {
    uiModule.renderEmptyState(body, filtered
      ? { kind: 'filtered', className: 'usage-empty', title: 'Nothing recorded with this filter',
        action: { label: 'Show everything', onClick: () => {
          ['audit-kind', 'audit-party'].forEach((id) => { const n = $(id); if (n) n.value = ''; });
          if ($('audit-outcome')) $('audit-outcome').value = 'all';
          _loadTrail();
        } } }
      : { kind: 'empty', className: 'usage-empty', title: 'Nothing recorded yet',
        message: 'Sign-ins, admin changes, shares and labeled chats appear here as they happen.' });
    return;
  }
  const table = _el('table', 'usage-table auth-audit-table');
  const head = _el('tr');
  summary.textContent = `Showing ${rows.length} ${rows.length === 1 ? 'entry' : 'entries'}${filtered ? ' matching these filters' : ''}`;
  const labels = ['When (UTC)', 'What', 'By', 'To', 'Outcome', 'Detail'];
  labels.forEach((h) => {
    const th = _el('th', '', h);
    th.scope = 'col';
    head.append(th);
  });
  const thead = _el('thead');
  thead.append(head);
  const tbody = _el('tbody');
  rows.forEach((row) => {
    const bad = row.outcome !== 'ok';
    const tr = _el('tr', bad ? 'is-failure' : '');
    const values = [_when(row.ts), row.action, row.actor || '', row.subject || '',
      OUTCOMES[row.outcome] || row.outcome, detailWords(row)];
    values.forEach((value, column) => {
      const cell = _el('td', column === 4 && bad ? 'is-failure' : '');
      // The mobile caption is visual. Keep the actual value intact for copying
      // and let the column header supply its name to assistive technology.
      const label = _el('span', 'audit-field');
      label.dataset.label = labels[column];
      label.setAttribute('aria-hidden', 'true');
      cell.append(label, document.createTextNode(value ?? ''));
      tr.append(cell);
    });
    tbody.append(tr);
  });
  table.append(thead, tbody);
  body.append(table);
}

// ── where it is sent ────────────────────────────────────────────────────────

/** How one destination is doing, as a line a person reads. */
export function sentWords(d) {
  if (!d.enabled) return 'Off. Rows recorded meanwhile are sent when it is turned on again, as far back as they are kept.';
  const waiting = d.waiting ? `${d.waiting} rows waiting` : 'nothing waiting';
  if (d.failing_since) return `Not taking rows since ${_when(d.failing_since)} UTC; ${waiting}, kept here until it does. ${d.last_error}`;
  if (!d.last_sent_at) return d.waiting ? `Starting; ${waiting}.` : 'On. Nothing to send yet.';
  return `Up to ${_ago(d.last_sent_at)}: ${d.sent_rows} rows sent, ${waiting}.`;
}

function _where(d) {
  const o = d.options || {};
  if (d.kind !== 'syslog') return `${KIND_WORDS[d.kind]} at ${d.address}`;
  return `Syslog to ${d.address} over ${String(o.transport).toUpperCase()}, ${String(o.format).toUpperCase()}`;
}

function _destination(d) {
  const row = _el('div', `git-host-row${d.enabled ? '' : ' telemetry-source-off'}`);
  const status = _el('p', `telemetry-test-line${d.failing_since && d.enabled ? ' git-settings-error' : ''}`, sentWords(d));
  const test = _btn('Send a test event', async () => {
    test.disabled = true;
    status.classList.remove('git-settings-error');
    status.textContent = 'Sending…';
    const r = await _call('POST', '/api/admin/audit/destinations/test', { id: d.id });
    status.textContent = r.ok ? r.data.sentence : r.sentence;
    status.classList.toggle('git-settings-error', !(r.ok && r.data.ok));
    test.disabled = false;
  });
  test.classList.add('git-host-replace');
  const change = async (body, said) => {
    const r = await _call('PATCH', `/api/admin/audit/destinations/${encodeURIComponent(d.id)}`, body);
    if (!r.ok) { _say(r.sentence, true); return; }
    _say(said);
    await _loadDestinations();
  };
  row.append(
    _el('span', 'git-host-name', d.name), _el('span', 'git-host-user', _where(d)), test,
    _btn('Edit', () => _edit(d)),
    _btn(d.enabled ? 'Turn off' : 'Turn on', () => change({ enabled: !d.enabled },
      d.enabled ? `Nothing more is sent to “${d.name}”.` : `Sending to “${d.name}”.`)),
    _btn('Send it all again', async () => {
      if (!await uiModule.styledConfirm(`Send “${d.name}” every row this Pantheon still keeps, from the oldest? Rows it already has arrive a second time, with the same row_hash.`, { title: 'Send it all again', confirmText: 'Send again' })) return;
      await change({ start: 'all' }, `Sending “${d.name}” everything from the start.`);
    }),
    _btn('Remove', async () => {
      if (!await uiModule.styledConfirm(`Stop sending to “${d.name}” and forget its sign-in? What it already has stays there.`, { title: 'Remove', confirmText: 'Remove', danger: true })) return;
      const r = await _call('DELETE', `/api/admin/audit/destinations/${encodeURIComponent(d.id)}`);
      if (!r.ok) { _say(r.sentence, true); return; }
      if (_editing && _editing.id === d.id) _reset();
      _say(`Removed “${d.name}”.`);
      await _loadDestinations();
    }),
    status,
  );
  return row;
}

async function _loadDestinations() {
  const list = $('audit-destinations');
  if (!list) return;
  const r = await _call('GET', '/api/admin/audit/destinations');
  list.replaceChildren();
  if (!r.ok) { list.append(_el('p', 'git-hosts-empty', r.sentence)); return; }
  const all = r.data.destinations || [];
  if (!all.length) list.append(_el('p', 'git-hosts-empty', 'It is not sent anywhere. The only copy is on this machine.'));
  all.forEach((d) => list.append(_destination(d)));
}

// ── the form ────────────────────────────────────────────────────────────────

/** The sign-ins `kind` takes. A choice made for another kind is not carried
 *  over: "None" picked for one is not an answer about the next. */
function _options(select, pairs, kind) {
  const keep = select.dataset.kind === kind ? select.value : '';
  select.dataset.kind = kind;
  select.replaceChildren(...pairs.map(([value, words]) => {
    const o = _el('option', '', words);
    o.value = value;
    return o;
  }));
  if (pairs.some(([v]) => v === keep)) select.value = keep;
}

function _showFields() {
  const kind = $('audit-dest-kind')?.value || 'syslog';
  const f = FORM[kind];
  const show = (id, on) => { const n = $(id); if (n) n.hidden = !on; };
  const auth = $('audit-dest-auth');
  if (auth) _options(auth, f.auth, kind);
  const how = f.auth.length ? auth.value : 'none';
  const transport = $('audit-dest-transport')?.value || 'tls';
  const address = $('audit-dest-address');
  const typed = (address?.value || '').trim();
  show('audit-dest-transport-field', kind === 'syslog');
  show('audit-dest-format-field', kind === 'syslog');
  show('audit-dest-framing-field', kind === 'syslog' && transport !== 'udp');
  show('audit-dest-index-field', kind === 'elastic' || kind === 'splunk');
  show('audit-dest-auth-field', f.auth.length > 1);
  show('audit-dest-username-field', how === 'basic');
  show('audit-dest-secret-field', how !== 'none');
  show('audit-dest-signin', f.auth.length > 0);
  show('audit-dest-ca-row', kind === 'syslog' ? transport === 'tls' : !typed.startsWith('http://'));
  show('audit-dest-start-field', !_editing);
  if (address) address.placeholder = kind === 'syslog' && transport !== 'tls' ? 'siem.example.lan:514' : f.address;
  const index = $('audit-dest-index');
  if (index) index.placeholder = kind === 'elastic' ? 'pantheon-audit' : "The token's own";
  const label = $('audit-dest-secret-label');
  if (label) label.textContent = f.secret || SECRET_WORDS[how] || 'Token';
  const secret = $('audit-dest-secret');
  if (secret) secret.placeholder = _editing && _editing.has_secret && _editing.auth === how ? 'Blank keeps the one stored' : '';
  const note = $('audit-dest-note');
  if (note) {
    const open = kind === 'syslog' ? transport !== 'tls' : typed.startsWith('http://');
    note.textContent = kind === 'syslog' && transport === 'udp'
      ? 'UDP is not encrypted and says nothing back: rows can be lost on the way and nobody would know. Use it only if the log server takes nothing else.'
      : (open ? 'Not encrypted: anyone on the way can read the rows' + (how !== 'none' ? ' and the sign-in' : '') + '.' : '');
    note.hidden = !note.textContent;
  }
}

function _reset() {
  _editing = null;
  ['name', 'address', 'index', 'username', 'secret', 'source', 'ca'].forEach((k) => { const n = $(`audit-dest-${k}`); if (n) n.value = ''; });
  const set = (id, v) => { const n = $(id); if (n) n.value = v; };
  set('audit-dest-kind', 'syslog');
  set('audit-dest-transport', 'tls');
  set('audit-dest-format', 'json');
  set('audit-dest-framing', 'length');
  set('audit-dest-start', 'all');
  $('audit-form-title').textContent = 'Send it to a SIEM or log server';
  $('audit-dest-save').textContent = 'Start sending';
  $('audit-dest-cancel').hidden = true;
  _showFields();
}

function _edit(d) {
  _editing = d;
  const o = d.options || {};
  const set = (id, v) => { const n = $(id); if (n) n.value = v || ''; };
  set('audit-dest-name', d.name);
  set('audit-dest-kind', d.kind);
  set('audit-dest-address', d.address);
  set('audit-dest-transport', o.transport || 'tls');
  set('audit-dest-format', o.format || 'json');
  set('audit-dest-framing', o.framing || 'length');
  set('audit-dest-index', o.index);
  set('audit-dest-source', o.source);
  set('audit-dest-ca', o.ca_pem);
  set('audit-dest-username', d.username);
  set('audit-dest-secret', '');
  _showFields();
  if (FORM[d.kind].auth.length) set('audit-dest-auth', d.auth);
  _showFields();
  $('audit-form-title').textContent = `Edit “${d.name}”`;
  $('audit-dest-save').textContent = 'Save';
  $('audit-dest-cancel').hidden = false;
  _say('');
  $('audit-dest-name').focus();
}

/** The form as the server takes it. */
function _typed() {
  const v = (k) => ($(`audit-dest-${k}`)?.value || '').trim();
  const kind = v('kind');
  const options = { source: v('source'), ca_pem: v('ca') };
  if (kind === 'syslog') Object.assign(options, { transport: v('transport'), format: v('format'), framing: v('framing') });
  if (kind === 'elastic' || kind === 'splunk') options.index = v('index');
  const body = { name: v('name'), kind, address: v('address'), options,
    auth: FORM[kind].auth.length ? v('auth') : 'none', username: v('username') };
  const secret = $('audit-dest-secret').value;
  if (secret) body.secret = secret;
  return body;
}

async function _test() {
  const btn = $('audit-dest-test');
  btn.disabled = true;
  _say('Sending…');
  const body = _typed();
  if (_editing) body.id = _editing.id;
  body.name = body.name || 'That address';     // the server's sentence names it
  const r = await _call('POST', '/api/admin/audit/destinations/test', body);
  _say(r.ok ? r.data.sentence : r.sentence, !(r.ok && r.data.ok));
  btn.disabled = false;
}

async function _save() {
  const btn = $('audit-dest-save');
  const body = _typed();
  if (!_editing) body.start = $('audit-dest-start')?.value || 'all';
  btn.disabled = true;
  const r = _editing
    ? await _call('PATCH', `/api/admin/audit/destinations/${encodeURIComponent(_editing.id)}`, body)
    : await _call('POST', '/api/admin/audit/destinations', body);
  btn.disabled = false;
  if (!r.ok) { _say(r.sentence, true); return; }   // what was typed stays, to be put right
  $('audit-dest-secret').value = '';
  const was = _editing;
  _reset();
  _say(was ? `Saved “${r.data.destination.name}”.` : `Sending to “${r.data.destination.name}” now. Its line above says how far it has got.`);
  await _loadDestinations();
}

function _wire() {
  if (_wired) return;
  _wired = true;
  ['audit-kind', 'audit-outcome', 'audit-limit'].forEach((id) => $(id)?.addEventListener('change', _loadTrail));
  $('audit-party')?.addEventListener('input', () => _loadTrail({ debounce: true }));
  $('audit-refresh')?.addEventListener('click', () => { _loadHealth(); _loadTrail(); _loadDestinations(); });
  ['audit-dest-kind', 'audit-dest-transport', 'audit-dest-auth'].forEach((id) => $(id)?.addEventListener('change', _showFields));
  $('audit-dest-address')?.addEventListener('input', _showFields);
  $('audit-dest-test')?.addEventListener('click', _test);
  $('audit-dest-save')?.addEventListener('click', _save);
  $('audit-dest-cancel')?.addEventListener('click', () => { _reset(); _say(''); });
  _reset();
}

/** Settings opened this page. */
export async function open() {
  _wire();
  await Promise.all([_loadHealth(), _loadTrail(), _loadDestinations()]);
}
