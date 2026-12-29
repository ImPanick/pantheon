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
//
// `B2663`. An SSH host keeps no token: it has an address, a port and the host
// key its owner pins (typed, or fetched and compared), and a setup script its
// owner reads and runs there. The CA card says which key exchanges this
// server offers; an admin makes or imports the CA there and rolls it over.
//
// `B2668`. A runner host has no address: its owner presses Enroll, copies
// the file shown once to the host, and starts `python3 -m netagent.runner`
// there. Its row says whether the runner is connected now.
import { drawJobs } from './hostJob.js';

let _runner = null;   // GET /api/hosts/runner: the listener's port and library

const $ = (id) => document.getElementById(id);
const BACKEND_WORDS = { netagent: 'network agent', ssh: 'SSH', runner: 'runner', tailscale: 'Tailscale SSH' };
let _wired = false;
let _editing = null;   // the host being edited, or null when adding one
let _admin = false;
let _groupsHere = [];     // `B2675`: the groups this person may set up hosts for
let _installWays = null; // the install's allowed ways in
let _catalogue = [];     // `B2678`: the starter playbooks
const LISTS = ['services', 'containers', 'vms', 'cts'];
const FAMILY_WORDS = { linux: 'Linux', proxmox: 'Proxmox', docker: 'Docker', windows: 'Windows' };

function _drawPlaybooks(host) {
  const box = $('hosts-playbook-list');
  if (!box) return;
  const on = new Set(((host || {}).options || {}).playbooks || []);
  box.textContent = '';
  Object.keys(FAMILY_WORDS).forEach((family) => {
    const books = _catalogue.filter((b) => b.family === family);
    if (!books.length) return;
    const group = _el('fieldset', 'hosts-playbook-family');
    group.appendChild(_el('legend', '', FAMILY_WORDS[family]));
    books.forEach((b) => {
      const label = _el('label', 'hosts-check');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.value = b.id;
      input.checked = on.has(b.id);
      label.title = b.steps.join('\n');
      label.appendChild(input);
      label.appendChild(_el('span', '', ` ${b.title}${b.destructive ? ' (removes things; never Autopilot)' : ''}`));
      group.appendChild(label);
    });
    box.appendChild(group);
  });
  const lists = ((host || {}).options || {}).lists || {};
  LISTS.forEach((k) => { const n = document.getElementById(`hosts-list-${k}`); if (n) n.value = (lists[k] || []).join(', '); });
  const own = $('hosts-own-playbooks');
  if (own) {
    const mine = ((host || {}).options || {}).own_playbooks || [];
    own.value = mine.length ? JSON.stringify(mine.map((b) => ({
      name: b.name, title: b.title, params: b.params, steps: b.steps, check: b.check, destructive: b.destructive,
    })), null, 2) : '';
  }
  // A host that offers playbooks opens on them; one that offers none keeps them folded.
  const section = $('hosts-playbooks');
  if (section) section.open = on.size > 0 || !!(own && own.value);
}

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

function _backend() {
  return ($('hosts-backend') && $('hosts-backend').value) || 'ssh';
}

// The form shows the fields of the backend picked: an SSH host's port and
// pinned key, or a network agent's URL and token.
function _showBackend() {
  const tailscale = _backend() === 'tailscale';
  const ssh = _backend() === 'ssh' || tailscale;
  $('hosts-login-field').hidden = !tailscale;
  $('hosts-change-login-field').hidden = !tailscale;
  $('hosts-change-row').hidden = !ssh;
  $('hosts-any-root-row').hidden = !ssh;
  $('hosts-root-reads-row').hidden = !ssh;
  const runner = _backend() === 'runner';
  $('hosts-address-row').hidden = runner;
  const note = $('hosts-runner-note');
  note.hidden = !runner;
  if (runner) note.textContent = _runnerSentence();
  $('hosts-port-field').hidden = !ssh;
  $('hosts-key-row').hidden = !ssh;
  $('hosts-secret-field').hidden = ssh || runner;
  $('hosts-address-label').textContent = ssh ? 'Address' : 'Network agent\u2019s address';
  $('hosts-address').placeholder = tailscale ? 'r430 (its tailnet name)' : ssh ? '10.0.0.5' : 'http://10.0.0.5:7010';
  if (!ssh) { const k = $('hosts-key-line'); if (k) k.hidden = true; }
}

function _resetForm() {
  _editing = null;
  ['hosts-name', 'hosts-address', 'hosts-secret', 'hosts-instances', 'hosts-owner', 'hosts-host-key', 'hosts-login',
    'hosts-change-login', 'hosts-elevate']
    .forEach((id) => { const n = $(id); if (n) n.value = ''; });
  $('hosts-any-root').checked = false;
  $('hosts-root-reads').checked = true;
  $('hosts-port').value = '22';
  $('hosts-backend').disabled = false;
  const keyLine = $('hosts-key-line'); if (keyLine) keyLine.hidden = true;
  const g = $('hosts-group'); if (g) g.value = '';
  const name = $('hosts-name'); if (name) name.disabled = false;
  $('hosts-form-title').textContent = 'Add a host';
  $('hosts-save').textContent = 'Add it';
  $('hosts-cancel').hidden = true;
  const secret = $('hosts-secret'); if (secret) secret.placeholder = '';
  _showBackend();
  _allowWays();
  _drawPlaybooks(null);
}

function _edit(host) {
  _editing = host;
  $('hosts-name').value = host.name;
  $('hosts-address').value = host.address;
  $('hosts-backend').value = host.backend;
  const options = host.options || {};
  $('hosts-port').value = String(options.port || 22);
  $('hosts-host-key').value = options.host_key || '';
  $('hosts-login').value = options.login || '';
  $('hosts-change-login').value = options.change_login || '';
  $('hosts-elevate').value = (options.elevate || []).join('\n');
  $('hosts-any-root').checked = options.any_root === true;
  $('hosts-root-reads').checked = options.root_reads === true;
  _showBackend();
  $('hosts-secret').value = '';
  $('hosts-secret').placeholder = host.has_secret ? 'Blank keeps the one stored' : '';
  $('hosts-instances').value = (host.instances || []).join(', ');
  _drawPlaybooks(host);
  if (_admin) $('hosts-owner').value = host.owner || '';
  if (_admin || _groupsHere.length) $('hosts-group').value = host.group_id || '';
  _allowWays();
  $('hosts-form-title').textContent = `Edit “${host.name}”`;
  $('hosts-save').textContent = 'Save';
  $('hosts-cancel').hidden = false;
  _say('');
  $('hosts-address').focus();
}

function _runnerSentence() {
  if (!_runner) return '';
  if (!_runner.port) {
    return 'The runner listener is off. An admin sets PANTHEON_RUNNER_PORT (and publishes that port) and restarts Pantheon.';
  }
  if (!_runner.library_ok) return `${_runner.library} on this server has no ML-KEM; the runner listener needs OpenSSL 3.5.`;
  const where = _runner.address || `port ${_runner.port}`;
  const up = _runner.running ? `Listening on ${where}, ${_runner.group} required.` : `Not listening: ${_runner.problem || 'starting'}.`;
  return `${up} Save the host, press Enroll, copy the file to the host, and run python3 -m netagent.runner --enroll FILE, then python3 -m netagent.runner.`;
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
  let how = `${BACKEND_WORDS[host.backend] || host.backend} at ${host.address}`;
  if (host.backend === 'runner') {
    const link = host.runner || {};
    how = !host.enrolled ? 'runner, not enrolled yet'
      : link.connected ? `runner, connected${(link.about || {}).held ? ' and held by its owner' : ''}`
        : 'runner, not connected';
  }
  text.appendChild(_el('span', 'git-host-sub', `${how} · ${_whose(host)}${also}`));
  row.appendChild(text);
  (host.warnings || []).forEach((w) => row.appendChild(_el('p', 'hosts-test-line git-settings-error', w)));
  if (host.allowed_backends && !host.local && !host.allowed_backends.includes(host.backend)) {
    row.appendChild(_el('p', 'hosts-test-line git-settings-error',
      `${BACKEND_WORDS[host.backend] || host.backend} is turned off as a way in, so Apollo cannot reach it until it is turned back on or the host is moved to another.`));
  }
  if (host.people && host.people.length) row.appendChild(_rights(host));
  const line = _el('p', 'hosts-test-line', '');
  line.hidden = true;
  row.appendChild(_btn('Test', async () => {
    line.hidden = false;
    line.textContent = 'Asking\u2026';
    const r = await _call('POST', `/api/hosts/${encodeURIComponent(host.id)}/test`);
    line.textContent = r.ok ? r.data.sentence : r.sentence;
  }));
  // `B2685`. What was done to it: each command, who or what approved it,
  // how it ended; set-up, rights and Autopilot. Read from the audit.
  if (!host.local) {
    const past = _el('div', 'hosts-history');
    past.hidden = true;
    row.appendChild(_btn('History', async () => {
      if (!past.hidden) { past.hidden = true; return; }
      past.hidden = false;
      past.textContent = 'Reading\u2026';
      const r = await _call('GET', `/api/hosts/${encodeURIComponent(host.id)}/history`);
      past.textContent = '';
      if (!r.ok) { past.appendChild(_el('p', 'hosts-test-line git-settings-error', r.sentence)); return; }
      const rows = r.data.history || [];
      if (!rows.length) { past.appendChild(_el('p', 'hosts-test-line', 'Nothing has been done to this host yet.')); return; }
      rows.forEach((h) => {
        const when = h.at ? new Date(h.at).toLocaleString() : '';
        const line = _el('div', 'hosts-history-row' + (h.action === 'host_change' && (h.exit_code !== 0 || h.refused) ? ' hosts-history-failed' : ''));
        line.appendChild(_el('span', 'hosts-history-when', when));
        if (h.action === 'host_change') {
          line.appendChild(_el('code', '', h.command));
          const how = h.refused ? 'refused by the host' : (h.exit_code === 0 ? 'exit 0' : `failed (${h.error || `exit ${h.exit_code}`})`);
          line.appendChild(_el('span', 'hosts-history-who',
            `${how} \u00b7 approved by ${h.approved_by || h.actor}${h.playbook ? ` \u00b7 playbook ${h.playbook.split('#')[0]}` : ''}`));
        } else {
          const extra = h.decision ? ` (${h.decision === 'deny' ? 'dismissed' : 'approved'})` : (h.right ? ` (${h.subject}: ${h.right})` : '');
          line.appendChild(_el('span', 'hosts-history-who', `${h.actor || 'Pantheon'} ${h.words}${extra}`));
        }
        past.appendChild(line);
      });
    }));
    row.appendChild(past);
  }
  if (host.backend === 'runner' && !host.local) {
    const file = _el('pre', 'hosts-setup-script');
    file.hidden = true;
    row.appendChild(_btn(host.enrolled ? 'Enroll again' : 'Enroll', async () => {
      let res;
      try {
        res = await fetch(`/api/hosts/${encodeURIComponent(host.id)}/enroll`,
          { method: 'POST', credentials: 'same-origin' });
      } catch (_) {
        line.hidden = false;
        line.textContent = "Pantheon's server did not answer.";
        return;
      }
      if (!res.ok) {
        let detail = 'That was not done.';
        try { detail = (await res.json()).detail || detail; } catch (_) { /* not JSON */ }
        line.hidden = false;
        line.textContent = detail;
        return;
      }
      file.textContent = await res.text();
      file.hidden = false;
      line.hidden = false;
      line.textContent = `Shown once. Save it on \u201c${host.name}\u201d as pantheon-runner.txt, run `
        + 'python3 -m netagent.runner --enroll pantheon-runner.txt, delete the file, then keep '
        + 'python3 -m netagent.runner running. Any runner enrolled before is refused now.';
    }));
    row.appendChild(file);
  }
  if (host.backend === 'ssh' || host.backend === 'tailscale') {
    const script = _el('pre', 'hosts-setup-script');
    script.hidden = true;
    row.appendChild(_btn('Setup script', async () => {
      if (!script.hidden) { script.hidden = true; return; }
      let res;
      try {
        res = await fetch(`/api/hosts/${encodeURIComponent(host.id)}/setup`, { credentials: 'same-origin' });
      } catch (_) {
        line.hidden = false;
        line.textContent = "Pantheon's server did not answer.";
        return;
      }
      if (!res.ok) {
        let detail = 'That was not done.';
        try { detail = (await res.json()).detail || detail; } catch (_) { /* not JSON */ }
        line.hidden = false;
        line.textContent = detail;
        return;
      }
      script.textContent = await res.text();
      script.hidden = false;
      line.hidden = false;
      line.textContent = `Run this on \u201c${host.name}\u201d as root (save it, read it, then sh it).`
        + (host.backend === 'ssh' ? ' Run it again after the CA changes.' : '');
    }));
    row.appendChild(script);
  }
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

// `B2675`. The groups this person may give a host to: every open group for
// an admin, else those they own or manage. The list comes with `GET
// /api/hosts`, so it never asks the groups page for more than it shows.
function _groups() {
  const sel = $('hosts-group');
  if (!sel) return;
  const keep = sel.value;
  sel.textContent = '';
  const none = document.createElement('option');
  none.value = '';
  none.textContent = _admin ? 'No group' : 'Just me';
  sel.appendChild(none);
  _groupsHere.forEach((g) => {
    const o = document.createElement('option');
    o.value = g.id;
    o.textContent = g.name;
    sel.appendChild(o);
  });
  sel.value = keep;
}

// Only a way in this host's group (or the install) allows is offered.
function _allowWays() {
  const sel = $('hosts-backend');
  if (!sel || !_installWays) return;
  const gid = ($('hosts-group') || {}).value || '';
  const g = _groupsHere.find((x) => x.id === gid);
  const allowed = new Set(g ? g.allowed_backends : _installWays);
  Array.from(sel.options).forEach((o) => {
    o.disabled = !allowed.has(o.value) && !(_editing && _editing.backend === o.value);
  });
  if (sel.options[sel.selectedIndex] && sel.options[sel.selectedIndex].disabled) {
    const first = Array.from(sel.options).find((o) => !o.disabled);
    if (first) { sel.value = first.value; _showBackend(); }
  }
}

function _waysRow(title, allowed, onSave, { clear = null } = {}) {
  const box = _el('div', 'hosts-ways-row');
  box.appendChild(_el('p', 'git-host-name', title));
  const ticks = {};
  Object.keys(BACKEND_WORDS).forEach((b) => {
    const label = _el('label', 'hosts-check');
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.checked = allowed.includes(b);
    ticks[b] = input;
    label.appendChild(input);
    label.appendChild(_el('span', '', ` ${BACKEND_WORDS[b]}`));
    box.appendChild(label);
  });
  box.appendChild(_btn('Save', () => onSave(Object.keys(ticks).filter((b) => ticks[b].checked))));
  if (clear) box.appendChild(_btn('Use the install\u2019s', clear));
  return box;
}

async function _saveWays(backends, groupId) {
  const out = $('hosts-ways-result');
  const r = await _call('POST', '/api/hosts/backends', { backends, group_id: groupId || null });
  out.hidden = false;
  out.textContent = r.ok ? 'Saved.' : r.sentence;
  out.classList.toggle('git-settings-error', !r.ok);
  if (r.ok) await _load();
}

function _ways() {
  const card = $('hosts-ways-card');
  const box = $('hosts-ways');
  if (!card || !box) return;
  const mine = _groupsHere.filter((g) => g.runs);
  card.hidden = !(_admin || mine.length);
  box.textContent = '';
  if (_admin) box.appendChild(_waysRow('Every host', _installWays || [], (b) => _saveWays(b, null)));
  mine.forEach((g) => box.appendChild(_waysRow(`${g.name}\u2019s hosts`, g.allowed_backends,
    (b) => _saveWays(b, g.id), { clear: g.narrowed ? () => _saveWays(null, g.id) : null })));
}

// `B2681`. Autopilot: the windows this person may turn off, each with its
// hosts (and where it stopped itself), and, for someone who may turn it on,
// the form, its warning read in full and accepted with a tick each time.
let _autopilot = null;
let _hostsHere = [];

function _apSay(text, error = false) {
  const out = $('hosts-autopilot-result');
  if (!out) return;
  out.hidden = !text;
  out.textContent = text || '';
  out.classList.toggle('git-settings-error', !!error);
}

function _apWindow(w) {
  const row = _el('div', 'git-host-row' + (w.open ? '' : ' hosts-host-off'));
  const text = _el('div', 'git-host-text');
  const until = new Date(w.ends_at).toLocaleString();
  text.appendChild(_el('span', 'git-host-name', w.open ? `On until ${until}` : `Ended: ${w.end_reason || 'off'}`));
  const names = w.host_ids.map((id) => (_hostsHere.find((h) => h.id === id) || {}).name || 'a removed host');
  text.appendChild(_el('span', 'git-host-sub', `${names.join(', ')} \u00b7 turned on by ${w.created_by}${w.backup ? ` \u00b7 backup ${w.backup}` : ''}`));
  row.appendChild(text);
  if (w.open) {
    w.host_ids.forEach((id) => {
      const st = w.state[id] || {};
      const name = (_hostsHere.find((h) => h.id === id) || {}).name || id;
      if (st.halted) {
        row.appendChild(_el('p', 'hosts-test-line git-settings-error', `Stopped on ${name}: ${st.halted}.`));
        if (_autopilot.may_turn_on) {
          row.appendChild(_btn(`Turn back on for ${name}`, async () => {
            const r = await _call('POST', `/api/hosts/autopilot/${encodeURIComponent(w.id)}/hosts/${encodeURIComponent(id)}`, { on: true });
            _apSay(r.ok ? `Autopilot is back on for ${name}.` : r.sentence, !r.ok);
            await _loadAutopilot();
          }));
        }
      }
    });
    const off = _btn('Turn off', async () => {
      const r = await _call('POST', `/api/hosts/autopilot/${encodeURIComponent(w.id)}/off`);
      _apSay(r.ok ? 'Autopilot is off. Fixes ask you again.' : r.sentence, !r.ok);
      await _loadAutopilot();
    });
    off.classList.add('git-host-replace');
    row.appendChild(off);
  }
  return row;
}

async function _loadAutopilot() {
  const card = $('hosts-autopilot-card');
  if (!card) return;
  const r = await _call('GET', '/api/hosts/autopilot');
  if (!r.ok) { card.hidden = true; return; }
  _autopilot = r.data;
  const windows = r.data.windows || [];
  card.hidden = !(r.data.may_turn_on || windows.length || r.data.admin);
  $('hosts-autopilot-warning').textContent = r.data.may_turn_on ? r.data.warning.text : '';
  const list = $('hosts-autopilot-windows');
  list.textContent = '';
  windows.slice(0, 10).forEach((w) => list.appendChild(_apWindow(w)));
  if (!windows.length) list.appendChild(_el('div', 'admin-toggle-sub', 'Autopilot is off.'));
  const form = $('hosts-autopilot-form');
  const coverable = _hostsHere.filter((h) => !h.local && h.may_change);
  form.hidden = !(r.data.may_turn_on && coverable.length);
  const box = $('hosts-autopilot-hosts');
  box.querySelectorAll('label').forEach((n) => n.remove());
  coverable.forEach((h) => {
    const label = _el('label', 'hosts-check');
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.value = h.id;
    label.appendChild(input);
    const books = ((h.options || {}).playbooks || []).length + ((h.options || {}).own_playbooks || []).length;
    label.appendChild(_el('span', '', ` ${h.name}${books ? '' : ' (no playbooks yet, so nothing would run)'}`));
    box.appendChild(label);
  });
  $('hosts-autopilot-accept').checked = false;
  $('hosts-autopilot-admin').hidden = !(r.data.admin && windows.some((w) => w.open));
}

async function _autopilotOn() {
  const ids = Array.from($('hosts-autopilot-hosts').querySelectorAll('input:checked')).map((n) => n.value);
  if (!$('hosts-autopilot-accept').checked) { _apSay('Read the warning above and tick that you accept it first.', true); return; }
  const r = await _call('POST', '/api/hosts/autopilot', {
    host_ids: ids, hours: Number($('hosts-autopilot-hours').value),
    backup: $('hosts-autopilot-backup').value.trim(), accepted_warning: _autopilot.warning.id,
  });
  _apSay(r.ok ? `Autopilot is on until ${new Date(r.data.window.ends_at).toLocaleString()}. You are told of every change.` : r.sentence, !r.ok);
  await _loadAutopilot();
}

// On a group's host, its owner (or an admin) sees who may fix it and can
// raise a member or lower a manager. Default is what the role gives.
function _rights(host) {
  const box = _el('div', 'hosts-rights');
  box.appendChild(_el('p', 'hosts-test-line', 'Who may fix it (the rest may only diagnose):'));
  (host.people || []).forEach((p) => {
    const line = _el('label', 'hosts-right');
    line.appendChild(_el('span', '', `${p.username} (${p.role})${p.may_fix ? '' : ' \u00b7 needs \u201cFix hosts\u201d in Users'} `));
    const sel = document.createElement('select');
    [['default', `As the role gives (${p.role === 'member' ? 'diagnose' : 'fix'})`], ['change', 'May fix'], ['diag', 'Diagnose only']]
      .forEach(([v, t]) => { const o = document.createElement('option'); o.value = v; o.textContent = t; sel.appendChild(o); });
    sel.value = p.picked ? p.right : 'default';
    sel.setAttribute('aria-label', `What ${p.username} may do on ${host.name}`);
    sel.addEventListener('change', async () => {
      const r = await _call('POST', `/api/hosts/${encodeURIComponent(host.id)}/rights`, { username: p.username, right: sel.value });
      if (!r.ok) { _say(r.sentence, { error: true }); await _load(); }
    });
    line.appendChild(sel);
    box.appendChild(line);
  });
  return box;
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
  _groupsHere = r.data.groups || [];
  _catalogue = r.data.playbooks || [];
  if (!_editing) _drawPlaybooks(null);
  _installWays = r.data.allowed_backends || null;
  const ownerRow = $('hosts-owner-row');
  if (ownerRow) ownerRow.hidden = !(_admin || _groupsHere.length);
  const ownerField = $('hosts-owner-field');
  if (ownerField) ownerField.hidden = !_admin;
  const groupLabel = $('hosts-group-label');
  if (groupLabel) groupLabel.textContent = _admin ? 'Or a group' : 'For';
  _groups();
  _allowWays();
  _ways();
  if (!list) return;
  list.textContent = '';
  const hosts = r.data.hosts || [];
  _hostsHere = hosts;
  _loadAutopilot();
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
    backend: _backend(),
  };
  if (body.backend === 'ssh' || body.backend === 'tailscale') {
    body.port = Number($('hosts-port').value || 22);
    body.host_key = $('hosts-host-key').value.trim();
    if (body.backend === 'tailscale') {
      body.login = $('hosts-login').value.trim();
      body.change_login = $('hosts-change-login').value.trim();
    }
    body.any_root = $('hosts-any-root').checked;
    body.root_reads = $('hosts-root-reads').checked;
    body.elevate = $('hosts-elevate').value.split('\n').map((l) => l.trim()).filter(Boolean);
  } else if (body.backend === 'runner') {
    delete body.address;
  } else {
    const secret = $('hosts-secret').value;
    if (secret) body.secret = secret;
  }
  const books = $('hosts-playbook-list');
  if (books) body.playbooks = Array.from(books.querySelectorAll('input:checked')).map((n) => n.value);
  body.lists = {};
  LISTS.forEach((k) => { const n = document.getElementById(`hosts-list-${k}`); if (n) body.lists[k] = n.value; });
  const own = ($('hosts-own-playbooks') || {}).value || '';
  body.own_playbooks = own.trim() ? own : [];
  if (_admin) {
    body.owner = $('hosts-owner').value.trim();
    body.group_id = $('hosts-group').value;
  } else if (_groupsHere.length) {
    body.group_id = $('hosts-group').value;
  }
  const r = _editing
    ? await _call('PATCH', `/api/hosts/${encodeURIComponent(_editing.id)}`, body)
    : await _call('POST', '/api/hosts', body);
  $('hosts-secret').value = '';
  if (!r.ok) { _say(r.sentence, { error: true }); return; }
  const next = {
    ssh: 'Press Setup script, run it there as root, then press Test.',
    tailscale: 'Press Setup script and run it there as root, allow tag:pantheon in your tailnet policy, then press Test.',
    runner: 'Press Enroll and follow the steps it shows.',
  }[r.data.host.backend] || 'Press Test to ask it what it answers.';
  const added = `Added \u201c${r.data.host.name}\u201d. ${next}`;
  _say(_editing ? `Saved \u201c${r.data.host.name}\u201d.` : added);
  _resetForm();
  await _load();
}

// The host's keys as it offers them now, for its owner to compare with what
// the machine itself shows (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`)
// before saving. The first one fills the field.
async function _fetchKey() {
  const line = $('hosts-key-line');
  line.hidden = false;
  line.textContent = 'Asking the host for its key\u2026';
  const r = await _call('POST', '/api/hosts/ssh/scan', {
    address: $('hosts-address').value.trim(), port: Number($('hosts-port').value || 22), backend: _backend(),
  });
  if (!r.ok) { line.textContent = r.sentence; return; }
  const keys = r.data.keys || [];
  $('hosts-host-key').value = keys[0].key;
  line.textContent = `It offered ${keys.map((k) => k.fingerprint).join('; ')}. Compare the first with `
    + 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub on the machine before you save.';
}

function _caSay(text, { error = false } = {}) {
  const out = $('hosts-ca-result');
  out.textContent = text || '';
  out.hidden = !text;
  out.classList.toggle('git-settings-error', !!error);
}

function _drawCa(data) {
  const card = $('hosts-ca-card');
  card.hidden = false;
  const ca = data.ca || {};
  const where = ca.imported ? 'imported' : 'made here';
  let state = ca.present
    ? `Signing with ${ca.fingerprint} (${where}).`
    : 'No certificate authority yet, so no SSH host can be reached.'
      + (data.admin ? ' Make one or import your own below.' : ' An admin sets one up here.');
  if (ca.next_fingerprint) {
    state += ` A new key, ${ca.next_fingerprint}, is waiting: re-run each SSH host\u2019s setup script, then finish the change.`;
  }
  if ((ca.retired || []).length) state += ` ${ca.retired.length} retired key(s) are refused by every set-up host.`;
  $('hosts-ca-state').textContent = state;
  const ssh = data.openssh || {};
  const kex = data.kex || [];
  $('hosts-kex-line').textContent = kex.length
    ? `${ssh.sentence || ''} Calls offer ${kex.join(', ')}; a host that agrees to none of these is refused rather than reached without one.`
    : (data.kex_sentence || ssh.sentence || 'OpenSSH is not installed on the machine Pantheon runs on.');
  const admin = $('hosts-ca-admin');
  admin.hidden = !data.admin;
  if (!data.admin) return;
  $('hosts-ca-generate').hidden = !!ca.present;
  $('hosts-ca-rollover').hidden = !ca.present || !!ca.next_fingerprint;
  $('hosts-ca-finish').hidden = !ca.next_fingerprint;
  $('hosts-ca-sources').value = ca.source_addresses || '';
  $('hosts-ca-mlkem').checked = !!ca.mlkem_only;
}

async function _loadRunner() {
  const r = await _call('GET', '/api/hosts/runner');
  _runner = r.ok ? r.data.runner : null;
  _showBackend();
}

async function _loadCa() {
  const r = await _call('GET', '/api/hosts/ssh');
  if (!r.ok) { $('hosts-ca-card').hidden = true; return; }
  _drawCa(r.data);
}

async function _caAction(body, done) {
  const r = await _call('POST', '/api/hosts/ssh/ca', body);
  if (!r.ok) { _caSay(r.sentence, { error: true }); return; }
  _caSay(done);
  await _loadCa();
}

async function _caOptions() {
  const r = await _call('POST', '/api/hosts/ssh/options', {
    source_addresses: $('hosts-ca-sources').value.trim(), mlkem_only: $('hosts-ca-mlkem').checked,
  });
  if (!r.ok) { _caSay(r.sentence, { error: true }); return; }
  _caSay('Saved. Certificates signed from now on carry it.');
  await _loadCa();
}

async function _caImport() {
  const key = $('hosts-ca-private');
  const pass = $('hosts-ca-passphrase');
  const body = { action: 'import', private_key: key.value, passphrase: pass.value };
  key.value = '';
  pass.value = '';
  await _caAction(body, 'Imported. Re-run each SSH host\u2019s setup script so it trusts this CA.');
}

/** `B3063`. The jobs that run on hosts now, with their Stop, for as long as this is on the page. */
let _jobsNext = 0;
async function _loadJobs() {
  const box = $('hosts-jobs');
  if (!box) return;
  clearTimeout(_jobsNext);
  const r = await _call('GET', '/api/hosts/jobs');
  const jobs = (r.ok && r.data.jobs) || [];
  if (r.ok) drawJobs(box, jobs);
  box.hidden = !box.childElementCount;
  _jobsNext = setTimeout(() => { if (box.closest('[data-settings-panel]')?.offsetParent) _loadJobs(); }, jobs.length ? 2000 : 15000);
}

export async function open() {
  if (!_wired) {
    _wired = true;
    $('hosts-save')?.addEventListener('click', _save);
    $('hosts-cancel')?.addEventListener('click', () => { _resetForm(); _say(''); });
    $('hosts-backend')?.addEventListener('change', _showBackend);
    $('hosts-group')?.addEventListener('change', _allowWays);
    $('hosts-autopilot-on')?.addEventListener('click', _autopilotOn);
    $('hosts-autopilot-all-off')?.addEventListener('click', async () => {
      if (!window.confirm('Turn every Autopilot window off?')) return;
      const r = await _call('POST', '/api/hosts/autopilot/off');
      _apSay(r.ok ? `Turned ${r.data.ended} window(s) off.` : r.sentence, !r.ok);
      await _loadAutopilot();
    });
    $('hosts-fetch-key')?.addEventListener('click', _fetchKey);
    $('hosts-ca-generate')?.addEventListener('click',
      () => _caAction({ action: 'generate' }, 'Made. Add an SSH host and run its setup script there.'));
    $('hosts-ca-rollover')?.addEventListener('click',
      () => _caAction({ action: 'rollover' }, 'A new key is waiting beside the old one.'));
    $('hosts-ca-finish')?.addEventListener('click',
      () => _caAction({ action: 'finish' }, 'The new key signs now, and the old one is refused.'));
    $('hosts-ca-import')?.addEventListener('click', _caImport);
    $('hosts-ca-options-save')?.addEventListener('click', _caOptions);
    _showBackend();
  }
  await _load();
  if (!$('hosts-body').hidden) {
    _loadJobs();
    await _loadCa();
    await _loadRunner();
  }
}
