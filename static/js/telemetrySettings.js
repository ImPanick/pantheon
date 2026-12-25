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

import { invalidateSettings } from './appConfig.js';
import { RECIPES, recipe } from './telemetryRecipes.js';
const $ = (id) => document.getElementById(id);
const KIND_WORDS = { prometheus: 'Prometheus API', grafana: 'Grafana', influxdb: 'InfluxDB', graphite: 'Graphite', zabbix: 'Zabbix', datadog: 'Datadog', elasticsearch: 'Elasticsearch / OpenSearch', newrelic: 'New Relic', cloudwatch: 'Amazon CloudWatch', azuremonitor: 'Azure Monitor', gcp: 'Google Cloud Monitoring' };
const AUTH_WORDS = { none: 'no sign-in', bearer: 'bearer token', basic: 'user name and password' };
let _wired = false;
let _editing = null;   // the source being edited, or null when linking a new one
let _senderToken = '';  // `B2597`: a token just made, shown in the snippet once
let _alertToken = '';   // `B2598`: the same, for an Alertmanager or Grafana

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
  // `B2629`: an InfluxDB's version decides which of its fields show.
  const version = $('telemetry-influx-version')?.value || '1';
  const show = (id, on) => { const n = $(id); if (n) n.hidden = !on; };
  show('telemetry-influx-row', kind === 'influxdb');
  show('telemetry-influx-db-field', version !== '2');
  show('telemetry-influx-org-field', version === '2');
  show('telemetry-influx-bucket-field', version === '2');
  show('telemetry-influx-lang-field', version === '3');
  // `B2630`: Elasticsearch's flavour and index, New Relic's account, Datadog's second key.
  show('telemetry-es-row', kind === 'elasticsearch');
  show('telemetry-nr-row', kind === 'newrelic');
  show('telemetry-appkey-field', kind === 'datadog' && auth === 'bearer');
  const esLang = $('telemetry-es-lang');
  if (esLang) {
    const flavor = $('telemetry-es-flavor')?.value || 'elasticsearch';
    const allowed = flavor === 'opensearch' ? ['sql', 'ppl'] : ['esql', 'sql'];
    [...esLang.options].forEach((o) => { o.hidden = !allowed.includes(o.value); });
    if (!allowed.includes(esLang.value)) esLang.value = allowed[0];
  }
  // `B2631`: the clouds' own fields and names for their keys.
  show('telemetry-cloud-row', ['cloudwatch', 'azuremonitor', 'gcp'].includes(kind));
  show('telemetry-aws-region-field', kind === 'cloudwatch');
  show('telemetry-az-sub-field', kind === 'azuremonitor');
  show('telemetry-az-token-field', kind === 'azuremonitor');
  show('telemetry-gcp-project-field', kind === 'gcp');
  const userLabel = $('telemetry-username-label');
  if (userLabel) {
    userLabel.textContent = { cloudwatch: 'Access key id', azuremonitor: 'Client (application) id' }[kind] || 'User name';
  }
  const secretLabel = $('telemetry-secret-label');
  if (secretLabel) {
    secretLabel.textContent = { datadog: 'API key', newrelic: 'User API key',
      elasticsearch: auth === 'bearer' ? 'API key (encoded)' : 'Password',
      cloudwatch: 'Secret access key', azuremonitor: 'Client secret',
      gcp: 'Service account JSON key' }[kind] || 'Token or password';
  }
  const url = $('telemetry-url');
  if (url) {
    url.placeholder = { influxdb: 'http://192.168.1.20:8086', graphite: 'http://192.168.1.20:8080',
      zabbix: 'https://zabbix.lan/zabbix', datadog: "Your Datadog site's API address",
      elasticsearch: 'https://es.lan:9200', newrelic: "Your region's NerdGraph address",
      cloudwatch: "Your region's CloudWatch monitoring endpoint", azuremonitor: 'Azure Resource Manager address',
      gcp: 'Cloud Monitoring API address' }[kind] || 'http://192.168.1.20:9090';
  }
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
  ['telemetry-name', 'telemetry-url', 'telemetry-uid', 'telemetry-username', 'telemetry-secret',
    'telemetry-influx-db', 'telemetry-influx-org', 'telemetry-influx-bucket', 'telemetry-es-index',
    'telemetry-nr-account', 'telemetry-appkey', 'telemetry-aws-region', 'telemetry-az-sub', 'telemetry-az-token',
    'telemetry-gcp-project']
    .forEach((id) => { const n = $(id); if (n) n.value = ''; });
  const iv = $('telemetry-influx-version'); if (iv) iv.value = '1';
  const kind = $('telemetry-kind'); if (kind) kind.value = 'prometheus';
  const auth = $('telemetry-auth'); if (auth) auth.value = 'none';
  const title = $('telemetry-form-title'); if (title) title.textContent = 'Link a source';
  const save = $('telemetry-save'); if (save) save.textContent = 'Link it';
  const cancel = $('telemetry-cancel'); if (cancel) cancel.hidden = true;
  _showFields();
  _drawGroups([]);
}

// `B2676`. The groups a source can be granted to, ticked as it stands.
let _groupList = null;

async function _drawGroups(granted = []) {
  const box = $('telemetry-groups');
  const row = $('telemetry-groups-row');
  if (!box || !row) return;
  if (_groupList === null) {
    const r = await _call('GET', '/api/groups?all=true');
    _groupList = r.ok ? (r.data.groups || []).filter((g) => !g.archived) : [];
  }
  row.hidden = !_groupList.length;
  box.querySelectorAll('label').forEach((n) => n.remove());
  _groupList.forEach((g) => {
    const label = _el('label', 'hosts-check');
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.value = g.id;
    input.checked = granted.includes(g.id);
    label.appendChild(input);
    label.appendChild(_el('span', '', ` ${g.name}`));
    box.appendChild(label);
  });
}

function _grantedNow() {
  const box = $('telemetry-groups');
  return box ? Array.from(box.querySelectorAll('input:checked')).map((n) => n.value) : [];
}

function _edit(source) {
  _editing = source;
  _drawGroups((source.options || {}).groups || []);
  $('telemetry-name').value = source.name;
  $('telemetry-kind').value = source.kind;
  $('telemetry-url').value = source.url;
  $('telemetry-uid').value = source.datasource_uid || '';
  const o = source.options || {};
  [['telemetry-influx-version', o.version || '1'], ['telemetry-influx-db', o.database || ''],
    ['telemetry-influx-org', o.org || ''], ['telemetry-influx-bucket', o.bucket || ''],
    ['telemetry-influx-lang', o.language || 'sql'], ['telemetry-es-flavor', o.flavor || 'elasticsearch'],
    ['telemetry-es-lang', o.language || 'esql'], ['telemetry-es-index', o.index || ''],
    ['telemetry-nr-account', o.account_id || ''], ['telemetry-aws-region', o.region || ''],
    ['telemetry-az-sub', o.subscription_id || ''], ['telemetry-az-token', o.token_endpoint || ''],
    ['telemetry-gcp-project', o.project_id || '']].forEach(([id, v]) => { const n = $(id); if (n) n.value = v; });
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

// `B2597`, `B2622`. What to paste: a recipe from `telemetryRecipes.js`, with
// this Pantheon's own address and the token just made (or a place to put
// one). A recipe for gear with nothing to install also picks that kind under
// Watch a device.
function _fillRecipes() {
  const sel = $('telemetry-snippet-kind');
  if (!sel || sel.dataset.filled) return;
  const keep = sel.value;
  sel.textContent = '';
  const groups = new Map();
  RECIPES.forEach((r) => {
    if (!groups.has(r.group)) {
      const g = document.createElement('optgroup');
      g.label = r.group;
      groups.set(r.group, g);
      sel.appendChild(g);
    }
    const o = document.createElement('option');
    o.value = r.id;
    o.textContent = r.title;
    groups.get(r.group).appendChild(o);
  });
  sel.value = RECIPES.some((r) => r.id === keep) ? keep : RECIPES[0].id;
  sel.dataset.filled = '1';
}

function _drawSnippet() {
  const box = $('telemetry-snippet');
  if (!box) return;
  const r = recipe($('telemetry-snippet-kind')?.value);
  const token = _senderToken || 'pan_your_sender_token';
  box.value = r.setup(window.location.origin, token);
  const note = $('telemetry-snippet-note');
  if (r.kind === 'watch') {
    const preset = $('telemetry-watch-preset');
    if (preset && r.watch && [...preset.options].some((o) => o.value === r.watch)) {
      preset.value = r.watch;
      _showWatchFields();
    }
    if (note) note.textContent = 'Nothing to install on it. Do the steps above on the device, then add it under Watch a device, which is set to this kind now.';
    return;
  }
  if (note) {
    note.textContent = _senderToken
      ? 'This token is shown once. Copy the configuration now; Settings → API tokens can delete it.'
      : 'Make a sender token to fill in the token. One token per sender: deleting it stops that sender.';
  }
}

function _ago(seconds) {
  if (seconds < 90) return `${Math.max(1, Math.round(seconds))} seconds ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} minutes ago`;
  return `${Math.round(seconds / 3600)} hours ago`;
}

async function _loadReceive() {
  const r = await _call('GET', '/api/telemetry/receive');
  const box = $('telemetry-receive');
  const line = $('telemetry-receive-status');
  const list = $('telemetry-senders');
  if (!r.ok) { if (line) line.textContent = r.sentence; return; }
  const d = r.data;
  if (box) box.checked = !!d.on;
  if (line) {
    if (!d.on) line.textContent = 'Off.';
    else if (d.problem) line.textContent = d.problem;
    else {
      const keep = d.retention && d.retention.time
        ? ` Keeps ${d.retention.time}${d.retention.size && d.retention.size !== '0B' ? `, up to ${d.retention.size}` : ''}.` : '';
      line.textContent = `On. ${d.answering || 'The store'} is answering at ${d.store}.${keep}`;
    }
  }
  if (list) {
    list.textContent = '';
    if (d.on && !(d.senders || []).length) {
      list.appendChild(_el('p', 'git-hosts-empty', 'Nothing has pushed since Pantheon started.'));
    }
    const now = Date.now() / 1000;
    (d.senders || []).forEach((s) => {
      const row = _el('div', 'git-host-row');
      row.appendChild(_el('span', 'git-host-name', s.name || `token ${s.token_id}`));
      row.appendChild(_el('span', 'git-host-user', `${s.door} · last ${_ago(now - s.at)} · ${s.pushes} pushes`));
      row.appendChild(_el('span', 'git-host-since', s.status < 300 ? 'stored' : `refused (${s.status})`));
      list.appendChild(row);
    });
  }
}

async function _setReceive(on) {
  let res;
  try {
    res = await fetch('/api/auth/settings', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ telemetry_receive: on }),
    });
    invalidateSettings();
  } catch (_) {
    _say("Pantheon's server did not answer. Nothing was changed.", { error: true });
    return;
  }
  if (!res.ok) {
    let data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    _say((data && data.detail) || 'That was not done.', { error: true });
  } else {
    _say('');
  }
  await _loadReceive();
  await _load();
}

// `B2599`. Hosts: one row per host, problems first, from the data the agent
// reads (`GET /api/telemetry/health`).
function _hostLine(h) {
  const r = h.readings || {};
  const parts = [];
  if (r.cpu != null) parts.push(`CPU ${Math.round(r.cpu)}%`);
  if (r.mem != null) parts.push(`memory ${Math.round(r.mem)}%`);
  if (h.fullest) parts.push(`${h.fullest[0]} ${Math.round(h.fullest[1])}%`);
  if (r.load != null) parts.push(`load ${r.load.toFixed(2)}/core`);
  if (r.temp != null) parts.push(`${Math.round(r.temp)}°C`);
  if (r.uptime != null) parts.push(`up ${Math.max(1, Math.round(r.uptime / 86400))}d`);
  return parts.join(' · ');
}

async function _loadHosts() {
  const pick = $('telemetry-hosts-source');
  const list = $('telemetry-hosts');
  const summary = $('telemetry-hosts-summary');
  if (!list) return;
  const chosen = pick && pick.value ? pick.value : '';
  const q = chosen ? `?source=${encodeURIComponent(chosen)}` : '';
  if (summary) summary.textContent = 'Reading…';
  const r = await _call('GET', `/api/telemetry/health${q}`);
  list.textContent = '';
  if (!r.ok) { if (summary) summary.textContent = r.sentence; return; }
  const d = r.data;
  if (pick) {
    const keep = d.source.name;
    pick.textContent = '';
    (d.sources || []).forEach((s) => {
      const o = document.createElement('option');
      o.value = s.name;
      o.textContent = s.name;
      pick.appendChild(o);
    });
    pick.value = keep;
  }
  if (d.summary) {
    // `B2629`: an InfluxDB, Graphite or Zabbix source, as the agent reads it.
    if (summary) summary.textContent = '';
    const pre = _el('pre', 'telemetry-backend-summary', d.summary);
    list.appendChild(pre);
    return;
  }
  const hosts = d.hosts || [];
  const down = hosts.filter((h) => h.up === false).length;
  const flagged = hosts.filter((h) => (h.attention || []).length || (h.alerts || []).length).length;
  if (summary) {
    summary.textContent = hosts.length
      ? `${hosts.length} hosts, ${down} down, ${flagged} needing attention.`
      : ((d.devices || []).length
        ? 'No host answered with an instance label; the devices below did.'
        : 'No host answered with an instance label. Is node_exporter or windows_exporter scraped?');
  }
  hosts.forEach((h) => {
    const reasons = (h.attention || []).concat((h.alerts || []).map((a) => `alert ${a.alertname}`));
    const row = _el('div', `git-host-row${reasons.length ? ' telemetry-host-attention' : ''}`);
    row.appendChild(_el('span', 'git-host-name', h.instance));
    row.appendChild(_el('span', 'git-host-user', h.up === false ? 'down' : _hostLine(h) || 'up'));
    if (reasons.length) row.appendChild(_el('span', 'git-host-since', reasons.join('; ')));
    list.appendChild(row);
  });
  // `B2620`: everything that is not a host, grouped by kind, problems first.
  const devices = d.devices || [];
  if (devices.length) {
    const needing = devices.filter((v) => (v.attention || []).length || (v.alerts || []).length).length;
    list.appendChild(_el('p', 'git-hosts-empty',
      `${devices.length} devices beyond hosts, ${needing} needing attention.`));
    let title = '';
    devices.slice().sort((a, b) => a.title.localeCompare(b.title)).forEach((v) => {
      if (v.title !== title) {
        title = v.title;
        list.appendChild(_el('p', 'telemetry-kind-title', title));
      }
      const reasons = (v.attention || []).concat((v.alerts || []).map((a) => `alert ${a.alertname}`));
      const row = _el('div', `git-host-row${reasons.length ? ' telemetry-host-attention' : ''}`);
      row.appendChild(_el('span', 'git-host-name', v.name));
      row.appendChild(_el('span', 'git-host-user', v.line || 'no readings'));
      if (reasons.length) row.appendChild(_el('span', 'git-host-since', reasons.join('; ')));
      list.appendChild(row);
    });
  }
}

// `B2598`. Where Alertmanager or Grafana hands alerts in.
function _drawAlertSnippet() {
  const box = $('telemetry-alert-snippet');
  if (!box) return;
  const url = `${window.location.origin}/api/telemetry/alerts/incoming`;
  const token = _alertToken || 'pan_your_alert_token';
  box.value = `# Alertmanager (alertmanager.yml)\nreceivers:\n  - name: pantheon\n    webhook_configs:\n      - url: ${url}\n        http_config:\n          authorization:\n            credentials: ${token}\n\n`
    + `# Grafana: Alerting → Contact points → Webhook\n#   URL: ${url}\n#   Authorization header: Bearer ${token}\n`;
}

async function _loadAlerts() {
  const r = await _call('GET', '/api/telemetry/alerts');
  if (!r.ok) return;
  const d = r.data;
  const pick = $('telemetry-alert-goals');
  if (pick) pick.value = d.mode || 'off';
  const list = $('telemetry-alerts-firing');
  if (!list) return;
  list.textContent = '';
  const firing = d.firing || [];
  if (!firing.length) {
    const when = d.last_round && d.last_round.at ? ' as of the last look' : '';
    list.appendChild(_el('p', 'git-hosts-empty', `Nothing is firing${when}.`));
  }
  firing.forEach((a) => {
    const row = _el('div', 'git-host-row');
    row.appendChild(_el('span', 'git-host-name', a.alertname));
    row.appendChild(_el('span', 'git-host-user', [a.severity, a.instance, a.source].filter(Boolean).join(' · ')));
    if (a.summary) row.appendChild(_el('span', 'git-host-since', a.summary));
    list.appendChild(row);
  });
  (d.last_round && d.last_round.problems || []).forEach((p) => {
    list.appendChild(_el('p', 'git-hosts-empty', p));
  });
}

async function _setAlertGoals(mode) {
  let res;
  try {
    res = await fetch('/api/auth/settings', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_alert_goals: mode }),
    });
    invalidateSettings();
  } catch (_) {
    _say("Pantheon's server did not answer. Nothing was changed.", { error: true });
    return;
  }
  if (!res.ok) {
    let data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    _say((data && data.detail) || 'That was not done.', { error: true });
  } else {
    _say(mode === 'off' ? 'Alerts open no goals.' : 'Saved. The next alert of that kind opens a goal.');
  }
  await _loadAlerts();
}

async function _makeAlertSender() {
  const name = ($('telemetry-alert-sender-name')?.value || '').trim();
  if (!name) { _say('Name the Alertmanager or Grafana first.', { error: true }); return; }
  const form = new FormData();
  form.append('name', `alerts: ${name}`);
  form.append('profile', 'alert_sender');
  let res;
  try {
    res = await fetch('/api/tokens', { method: 'POST', credentials: 'same-origin', body: form });
  } catch (_) {
    _say("Pantheon's server did not answer. No token was made.", { error: true });
    return;
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok || !data || !data.token) {
    _say((data && data.detail) || 'No token was made.', { error: true });
    return;
  }
  _alertToken = data.token;
  $('telemetry-alert-sender-name').value = '';
  _say(`Made an alert token for “${name}”. It is shown once, in the webhook below.`);
  _drawAlertSnippet();
}

async function _makeSender() {
  const name = ($('telemetry-sender-name')?.value || '').trim();
  if (!name) { _say('Name the sender first, like “nas node_exporter”.', { error: true }); return; }
  const form = new FormData();
  form.append('name', `telemetry: ${name}`);
  form.append('profile', 'telemetry_sender');
  let res;
  try {
    res = await fetch('/api/tokens', { method: 'POST', credentials: 'same-origin', body: form });
  } catch (_) {
    _say("Pantheon's server did not answer. No token was made.", { error: true });
    return;
  }
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok || !data || !data.token) {
    _say((data && data.detail) || 'No token was made.', { error: true });
    return;
  }
  _senderToken = data.token;
  $('telemetry-sender-name').value = '';
  _say(`Made a sender token for “${name}”. It can push telemetry and nothing else.`);
  _drawSnippet();
}

function _row(source) {
  const row = _el('div', `git-host-row${source.enabled ? '' : ' telemetry-source-off'}`);
  if (source.bundled) {
    // `B2597`: the bundled store has no address or sign-in to edit; Receive
    // turns it on and off.
    row.appendChild(_el('span', 'git-host-name', source.name));
    row.appendChild(_el('span', 'git-host-user', `bundled Prometheus at ${source.url}`));
    row.appendChild(_el('span', 'git-host-since', 'Receive turns it on and off'));
    return row;
  }
  row.appendChild(_el('span', 'git-host-name', source.name));
  const where = source.url + (source.kind === 'grafana' ? ` · datasource ${source.datasource_uid}` : '');
  row.appendChild(_el('span', 'git-host-user', `${KIND_WORDS[source.kind] || source.kind} at ${where}`));
  row.appendChild(_el('span', 'git-host-since',
    AUTH_WORDS[source.auth] + (source.auth !== 'none' && !source.has_secret ? ' (none stored)' : '')
    + (source.enabled ? '' : ' · off')
    + (((source.options || {}).groups || []).length ? ` · ${_grantWords(source.options.groups)}` : '')));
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

function _grantWords(ids) {
  const names = ids.map((id) => ((_groupList || []).find((g) => g.id === id) || {}).name).filter(Boolean);
  return names.length ? `read by ${names.join(', ')}` : `read by ${ids.length} group${ids.length === 1 ? '' : 's'}`;
}

async function _load() {
  const list = $('telemetry-sources-list');
  if (!list) return;
  const r = await _call('GET', '/api/telemetry/sources');
  if (_groupList === null && r.ok) await _drawGroups([]);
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
  if (!($('telemetry-groups-row') || {}).hidden) body.groups = _grantedNow();
  const v = (id) => (($(id) || {}).value || '').trim();
  if (body.kind === 'influxdb') {
    body.options = { version: v('telemetry-influx-version') || '1', database: v('telemetry-influx-db'),
      org: v('telemetry-influx-org'), bucket: v('telemetry-influx-bucket'), language: v('telemetry-influx-lang') };
  }
  if (body.kind === 'elasticsearch') {
    body.options = { flavor: v('telemetry-es-flavor'), language: v('telemetry-es-lang'), index: v('telemetry-es-index') };
  }
  if (body.kind === 'newrelic') body.options = { account_id: v('telemetry-nr-account') };
  if (body.kind === 'cloudwatch') body.options = { region: v('telemetry-aws-region') };
  if (body.kind === 'azuremonitor') {
    body.options = { subscription_id: v('telemetry-az-sub'), token_endpoint: v('telemetry-az-token') };
  }
  if (body.kind === 'gcp') body.options = { project_id: v('telemetry-gcp-project') };
  const secretBox = $('telemetry-secret');
  const appKey = $('telemetry-appkey');
  // Datadog signs with two keys, kept as one secret: "API key:application key".
  if (body.kind === 'datadog' && (secretBox.value || (appKey && appKey.value))) {
    body.secret = `${secretBox.value}:${appKey ? appKey.value : ''}`;
  } else if (secretBox.value) body.secret = secretBox.value;
  secretBox.value = '';
  if (appKey) appKey.value = '';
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

// `B2621`. Watch a device: gear with nothing to install, polled by the
// bundled store's collectors (`GET/POST/PATCH/DELETE /api/telemetry/watch`).
// A password or token is sent once and the field is emptied whatever the
// answer; it never comes back from the server.
let _watchKinds = {};

function _watchPreset() {
  const [kind, modules] = (($('telemetry-watch-preset') || {}).value || 'snmp|').split('|');
  return { kind, modules };
}

function _showWatchFields() {
  const { kind, modules } = _watchPreset();
  const v3 = kind === 'snmp' && ($('telemetry-watch-version') || {}).value === '3';
  const level = ($('telemetry-watch-level') || {}).value || 'authPriv';
  const show = (id, on) => { const n = $(id); if (n) n.hidden = !on; };
  show('telemetry-watch-snmp', kind === 'snmp');
  show('telemetry-watch-v3', v3);
  show('telemetry-watch-login', ['snmp', 'ipmi', 'redfish', 'proxmox', 'scrape'].includes(kind));
  show('telemetry-watch-user-field', (kind !== 'snmp' && kind !== 'scrape') || v3);
  show('telemetry-watch-token-field', kind === 'proxmox');
  show('telemetry-watch-tls-field', kind === 'proxmox' || kind === 'scrape');
  show('telemetry-watch-secret-field', kind !== 'scrape' && !(v3 && level === 'noAuthNoPriv'));
  show('telemetry-watch-secret2-field', v3 && level === 'authPriv');
  const userLabel = $('telemetry-watch-user-label');
  if (userLabel) userLabel.textContent = kind === 'proxmox' ? 'User (user@realm)' : 'User name';
  const secretLabel = $('telemetry-watch-secret-label');
  if (secretLabel) {
    secretLabel.textContent = kind === 'proxmox' ? 'Token secret'
      : kind === 'snmp' ? (v3 ? 'Auth password' : 'Community (read-only)') : 'Password';
  }
  const mods = $('telemetry-watch-modules');
  if (mods && modules) mods.value = modules;
  const address = $('telemetry-watch-address');
  if (address) {
    address.placeholder = kind === 'http' ? 'https://cyberknox.net'
      : kind === 'tcp' ? '10.10.0.30:443' : kind === 'proxmox' ? '10.10.0.10:8006'
      : kind === 'scrape' ? 'http://10.10.0.1:9100/metrics' : '10.10.0.2';
  }
}

function _fillWatchLists(d) {
  _watchKinds = d.kinds || {};
  const list = $('telemetry-watch-module-list');
  if (list && !list.childElementCount) {
    (d.snmp_modules || []).forEach((m) => { const o = document.createElement('option'); o.value = m; list.appendChild(o); });
  }
  [['telemetry-watch-authproto', d.snmp_auth || [], 'SHA'], ['telemetry-watch-privproto', d.snmp_priv || [], 'AES']]
    .forEach(([id, values, pick]) => {
      const sel = $(id);
      if (!sel || sel.childElementCount) return;
      values.forEach((v) => { const o = document.createElement('option'); o.value = v; o.textContent = v; sel.appendChild(o); });
      sel.value = pick;
    });
}

function _sayWatch(text, { error = false } = {}) {
  const out = $('telemetry-watch-result');
  if (!out) return;
  out.textContent = text || '';
  out.classList.toggle('git-settings-error', !!error);
}

function _appliedWords(applied) {
  if (!applied) return '';
  if (!applied.written) return applied.problem || '';
  const stopped = Object.entries(applied.collectors || {}).filter(([, v]) => v === 'not running').length;
  return stopped ? 'The collectors are not running yet; start them with docker compose --profile telemetry up -d.' : '';
}

async function _loadWatch() {
  const list = $('telemetry-watch-list');
  if (!list) return;
  const r = await _call('GET', '/api/telemetry/watch');
  list.textContent = '';
  if (!r.ok) { _sayWatch(r.sentence, { error: true }); return; }
  _fillWatchLists(r.data);
  const targets = r.data.targets || [];
  if (!targets.length) {
    list.appendChild(_el('p', 'git-hosts-empty', 'No device is watched.'));
    return;
  }
  targets.forEach((t) => {
    const scrape = t.scrape;
    const state = !t.enabled ? 'off'
      : !scrape ? 'waiting for the first poll'
      : scrape.health === 'up' ? 'answering' : `not answering: ${scrape.last_error || scrape.health}`;
    const row = _el('div', `git-host-row${t.enabled && scrape && scrape.health !== 'up' ? ' telemetry-host-attention' : ''}`);
    row.appendChild(_el('span', 'git-host-name', t.name));
    row.appendChild(_el('span', 'git-host-user', `${_watchKinds[t.kind] || t.kind} · ${t.address}`));
    row.appendChild(_el('span', 'git-host-since', state));
    row.appendChild(_btn(t.enabled ? 'Turn off' : 'Turn on', async () => {
      const res = await _call('PATCH', `/api/telemetry/watch/${encodeURIComponent(t.id)}`, { enabled: !t.enabled });
      _sayWatch(res.ok ? _appliedWords(res.data.applied) : res.sentence, { error: !res.ok });
      await _loadWatch();
    }));
    row.appendChild(_btn('Remove', async () => {
      const res = await _call('DELETE', `/api/telemetry/watch/${encodeURIComponent(t.id)}`);
      _sayWatch(res.ok ? `Stopped watching ${t.name}.` : res.sentence, { error: !res.ok });
      await _loadWatch();
    }));
    list.appendChild(row);
  });
}

async function _addWatch() {
  const { kind } = _watchPreset();
  const val = (id) => (($(id) || {}).value || '').trim();
  const options = {};
  if (kind === 'snmp') {
    options.version = val('telemetry-watch-version') || '2c';
    options.modules = val('telemetry-watch-modules') || 'if_mib,system';
    if (options.version === '3') {
      options.security_level = val('telemetry-watch-level');
      options.auth_protocol = val('telemetry-watch-authproto');
      options.priv_protocol = val('telemetry-watch-privproto');
    }
  }
  if (kind === 'proxmox') {
    options.token_name = val('telemetry-watch-token');
    options.verify_tls = !!($('telemetry-watch-tls') || {}).checked;
  }
  if (kind === 'scrape') options.verify_tls = !!($('telemetry-watch-tls') || {}).checked;
  const body = {
    kind, name: val('telemetry-watch-name'), address: val('telemetry-watch-address'),
    username: val('telemetry-watch-user'), secret: ($('telemetry-watch-secret') || {}).value || '',
    secret2: ($('telemetry-watch-secret2') || {}).value || '', options,
  };
  ['telemetry-watch-secret', 'telemetry-watch-secret2'].forEach((id) => { const n = $(id); if (n) n.value = ''; });
  const r = await _call('POST', '/api/telemetry/watch', body);
  if (!r.ok) { _sayWatch(r.sentence, { error: true }); return; }
  const more = _appliedWords(r.data.applied);
  _sayWatch(`Watching ${r.data.target.name}. The first poll lands within a minute.${more ? ' ' + more : ''}`);
  ['telemetry-watch-name', 'telemetry-watch-address'].forEach((id) => { const n = $(id); if (n) n.value = ''; });
  await _loadWatch();
}

function _wire() {
  if (_wired) return;
  _wired = true;
  $('telemetry-kind')?.addEventListener('change', _showFields);
  $('telemetry-influx-version')?.addEventListener('change', _showFields);
  $('telemetry-es-flavor')?.addEventListener('change', _showFields);
  $('telemetry-auth')?.addEventListener('change', _showFields);
  $('telemetry-save')?.addEventListener('click', _save);
  $('telemetry-cancel')?.addEventListener('click', () => { _resetForm(); _say(''); });
  $('telemetry-receive')?.addEventListener('change', (e) => _setReceive(!!e.target.checked));
  $('telemetry-sender-make')?.addEventListener('click', _makeSender);
  $('telemetry-snippet-kind')?.addEventListener('change', _drawSnippet);
  $('telemetry-alert-goals')?.addEventListener('change', (e) => _setAlertGoals(e.target.value));
  $('telemetry-alert-sender-make')?.addEventListener('click', _makeAlertSender);
  $('telemetry-hosts-refresh')?.addEventListener('click', _loadHosts);
  $('telemetry-hosts-source')?.addEventListener('change', _loadHosts);
  $('telemetry-watch-preset')?.addEventListener('change', _showWatchFields);
  $('telemetry-watch-version')?.addEventListener('change', _showWatchFields);
  $('telemetry-watch-level')?.addEventListener('change', _showWatchFields);
  $('telemetry-watch-add')?.addEventListener('click', _addWatch);
}

export async function open() {
  _wire();
  _showFields();
  _fillRecipes();
  _drawSnippet();
  _drawAlertSnippet();
  _showWatchFields();
  await Promise.all([_load(), _loadReceive(), _loadAlerts(), _loadWatch()]);
  await _loadHosts();
}

export const _test = { _row, _showFields, _resetForm, RECIPES };
