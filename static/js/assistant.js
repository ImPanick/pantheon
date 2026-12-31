// SPDX-License-Identifier: AGPL-3.0-or-later
// Personal Assistant — sidebar entry, settings modal, and chat-header extras.
//
// The Assistant is just a specially-flagged CrewMember whose pinned Session
// lives alongside normal chats. The sidebar button resolves the per-user
// singleton via /api/assistant/session and hands it to selectSession() so we
// reuse the full existing chat render path.

import uiModule from './ui.js';
import { getCurrentSessionId, getSessionNavigationToken, selectSession } from './sessions.js';
import { sortModelIds } from './modelSort.js';
import { toolPollMayAsk } from './ui_visibility.js';   // `B1542`

const API = '/api/assistant';

let _cachedSettings = null;   // most recent GET /api/assistant/settings payload
const LAST_CHAT_KEY = 'pan-last-chat';   // the last chat open that wasn't Apollo's (`modeSwitch.js`)
let _modalEl = null;

async function _fetchJSON(url, opts = {}) {
  const res = await fetch(url, { credentials: 'same-origin', ...opts });
  if (!res.ok) throw new Error(`${url} → ${res.status}`);
  return res.json();
}

// A late session or settings reply must never navigate away from a newer
// selection. The existing session events are the authority for navigation.
let _sessionChange = 0;

let _opening = null;
let _modeSwitch = null;  // the control returned by mountModeSwitch, when enabled
// Share only module promises, never a session, permission or response.
// Re-importing already loaded modules can wait behind the entire startup queue.
let _viewModules;
function _apolloModules() {
  if (!_viewModules) {
    _viewModules = Promise.all([
      import('./apolloView.js'), import('./apolloConversations.js'), import('./apolloSpaces.js'),
    ]).catch((err) => { _viewModules = null; throw err; });
  }
  return _viewModules;
}

function _prepareApollo() {
  _apolloModules().then(([view]) => view.prepareDeck?.())
    .catch((e) => console.warn('Could not prepare Apollo’s view', e));
}

export async function openAssistantChat() {
  const opening = getSessionNavigationToken();
  // sessions.js changes the current id before it loads history. The
  // session-changed event can still be pending when /session returns.
  const from = getCurrentSessionId();
  if (_opening?.token === opening && !_opening.cleared) return;
  const door = _opening = { token: opening };
  const button = Array.from(_modeSwitch?.querySelectorAll('.pan-mode-btn') || [])
    .find((el) => el.dataset.mode === 'apollo');
  if (button) {
    button.setAttribute('aria-busy', 'true');
    button.setAttribute('aria-label', 'Opening Apollo');
    button.textContent = 'Opening…';
  }
  _prepareApollo();
  const superseded = () => _opening !== door || door.cleared || getSessionNavigationToken() !== opening
    || (from && getCurrentSessionId() !== from);
  try {
    const info = await _fetchJSON(`${API}/session`);
    if (superseded()) return;
    if (!info?.session_id) {
      uiModule.showToast('The Apollo chat is not available');
      return;
    }
    // /session has just resolved the person's pinned session. Its own
    // selection event can use that answer without a second settings call.
    door.id = info.session_id;
    _cachedSettings = null;
    const selection = selectSession(info.session_id, { pinnedAssistant: true });
    door.token = getSessionNavigationToken();
    await selection;
  } catch (e) {
    if (_opening !== door || door.cleared || getSessionNavigationToken() !== door.token) return;
    console.error('openAssistantChat failed:', e);
    uiModule.showToast('Could not open assistant');
  } finally {
    if (_opening === door) {
      _opening = null;
      if (button) {
        button.setAttribute('aria-busy', 'false');
        button.setAttribute('aria-label', 'Apollo');
        button.textContent = 'Apollo';
      }
    }
  }
}

async function _getSettings(force = false) {
  if (!force && _cachedSettings) return _cachedSettings;
  _cachedSettings = await _fetchJSON(`${API}/settings`);
  return _cachedSettings;
}

async function _saveSettings(payload) {
  const res = await fetch(`${API}/settings`, {
    method: 'PATCH',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`PATCH ${API}/settings → ${res.status}`);
  _cachedSettings = await res.json();
  return _cachedSettings;
}

async function _listTimezones() {
  try {
    const { timezones } = await _fetchJSON(`${API}/available-timezones`);
    return timezones || ['UTC'];
  } catch {
    return ['UTC'];
  }
}

async function _runCheckInNow(taskId) {
  try {
    await fetch(`${API}/run/${encodeURIComponent(taskId)}`, {
      method: 'POST',
      credentials: 'same-origin',
    });
    uiModule.showToast('Check-in running…');
  } catch (e) {
    console.error(e);
    uiModule.showToast('Could not run check-in');
  }
}

// ── Settings modal ─────────────────────────────────────────────────────────

function _closeModal() {
  if (_modalEl) {
    _modalEl.classList.add('hidden');
    _modalEl.style.display = '';
  }
}

function _ensureModalEl() {
  if (_modalEl) return _modalEl;
  const modal = document.createElement('div');
  modal.id = 'assistant-settings-modal';
  modal.className = 'modal hidden';
  modal.innerHTML = `
    <div class="modal-content" style="max-width:640px;width:96%;">
      <div class="modal-header">
        <h4>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:6px;"><circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/></svg>
          Apollo settings
        </h4>
        <button class="close-btn" id="assistant-settings-close" aria-label="Close">✖</button>
      </div>
      <div class="modal-body" id="assistant-settings-body">
        <div class="hwfit-loading">Loading…</div>
      </div>
    </div>`;
  document.body.appendChild(modal);
  modal.querySelector('#assistant-settings-close').addEventListener('click', _closeModal);
  modal.addEventListener('click', (e) => {
    if (e.target === modal) _closeModal();
  });
  _modalEl = modal;
  return modal;
}

function _esc(s) {
  return (s || '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

// Tool groups for the tool selector UI
const TOOL_GROUPS = {
  'Email': ['list_emails', 'read_email', 'send_email', 'reply_to_email', 'archive_email', 'delete_email', 'mark_email_read'],
  'Calendar & Notes': ['manage_calendar', 'manage_notes', 'manage_tasks'],
  'Knowledge': ['web_search', 'read_file', 'manage_memory', 'manage_rag', 'search_chats', 'read_chat', 'apollo'],
  'Code': ['bash', 'python', 'write_file'],
  'Documents': ['create_document', 'edit_document', 'update_document', 'suggest_document'],
  'AI & Models': ['chat_with_model', 'ask_teacher', 'pipeline', 'list_models', 'generate_image'],
  'System': ['manage_session', 'manage_endpoints', 'manage_mcp', 'manage_settings', 'manage_skills', 'manage_webhooks', 'manage_tokens', 'manage_documents', 'create_session', 'list_sessions', 'send_to_session', 'ui_control'],
};

async function _fetchEndpoints() {
  try {
    const eps = await _fetchJSON('/api/model-endpoints');
    return Array.isArray(eps) ? eps : [];
  } catch { return []; }
}

function _renderSettingsBody(body, data, tzList) {
  const crew = data.crew || {};
  const checkIns = data.check_ins || [];
  const enabledTools = new Set(crew.enabled_tools || []);
  const tzOptions = tzList.map((z) =>
    `<option value="${_esc(z)}"${z === crew.timezone ? ' selected' : ''}>${_esc(z)}</option>`
  ).join('');
  const checkInsHTML = checkIns.map((c) => `
    <div class="assistant-checkin-row" data-task-id="${_esc(c.id)}">
      <div class="assistant-checkin-head">
        <input type="checkbox" class="assistant-checkin-enabled" ${c.enabled ? 'checked' : ''} title="Enable this check-in" />
        <input type="text" class="assistant-checkin-name" value="${_esc(c.name)}" placeholder="Name" />
        <input type="time" class="assistant-checkin-time" value="${_esc(c.scheduled_time || '')}" />
        <button type="button" class="assistant-checkin-run" title="Run now">Run now</button>
      </div>
      <textarea class="assistant-checkin-prompt" rows="3" placeholder="Prompt for this check-in">${_esc(c.prompt || '')}</textarea>
      <div class="assistant-checkin-meta">
        ${c.next_run ? `next run: ${_esc(c.next_run)}` : ''}
        ${c.last_run ? ` · last run: ${_esc(c.last_run)}` : ''}
        ${typeof c.run_count === 'number' ? ` · ${c.run_count} runs` : ''}
      </div>
    </div>`).join('');

  // Tool selector grouped by category
  let toolsHTML = '';
  for (const [group, tools] of Object.entries(TOOL_GROUPS)) {
    toolsHTML += `<div class="assistant-tool-group"><span class="assistant-tool-group-label">${_esc(group)}</span>`;
    for (const t of tools) {
      const checked = enabledTools.has(t) ? ' checked' : '';
      const label = t.replace(/_/g, ' ');
      toolsHTML += `<label class="assistant-tool-item"><input type="checkbox" class="assistant-tool-cb" value="${_esc(t)}"${checked} /><span>${_esc(label)}</span></label>`;
    }
    toolsHTML += '</div>';
  }

  body.innerHTML = `
    <div class="assistant-settings-form">
      <label class="assistant-field">
        <span>Name</span>
        <input type="text" id="assistant-name" value="${_esc(crew.name)}" placeholder="Apollo" />
      </label>
      <div class="assistant-field">
        <span style="display:flex;align-items:center;gap:8px;">Personality
          <select id="assistant-character-pick" style="font-size:11px;padding:1px 6px;border:1px solid var(--border);border-radius:3px;background:var(--bg);color:var(--fg);max-width:180px;">
            <option value="">-- pick from persona --</option>
          </select>
        </span>
        <textarea id="assistant-personality" rows="6" placeholder="Describe the assistant's personality, tone, and behavior...">${_esc(crew.personality || '')}</textarea>
      </div>
      <div class="assistant-field-row">
        <label class="assistant-field">
          <span>Timezone</span>
          <select id="assistant-timezone">
            <option value=""${!crew.timezone ? ' selected' : ''}>(default -- UTC)</option>
            ${tzOptions}
          </select>
        </label>
      </div>
      <div class="assistant-field-row">
        <label class="assistant-field" style="flex:1;">
          <span>Model endpoint</span>
          <select id="assistant-endpoint" style="width:100%;">
            <option value="">(loading...)</option>
          </select>
        </label>
        <label class="assistant-field" style="flex:1;">
          <span>Model</span>
          <select id="assistant-model" style="width:100%;">
            <option value="${_esc(crew.model || '')}">${_esc(crew.model || '(default)')}</option>
          </select>
        </label>
      </div>
      <div class="assistant-field">
        <span style="display:flex;align-items:center;gap:8px;">Tools
          <button type="button" id="assistant-tools-all" class="assistant-tools-toggle" style="font-size:10px;opacity:0.5;cursor:pointer;background:none;border:1px solid var(--border);border-radius:3px;padding:1px 6px;">all</button>
          <button type="button" id="assistant-tools-none" class="assistant-tools-toggle" style="font-size:10px;opacity:0.5;cursor:pointer;background:none;border:1px solid var(--border);border-radius:3px;padding:1px 6px;">none</button>
        </span>
        <div class="assistant-tools-grid" id="assistant-tools-grid">
          ${toolsHTML}
        </div>
      </div>
      <div class="assistant-checkins">
        <h5>Daily check-ins</h5>
        ${checkInsHTML || '<div style="opacity:0.6;">No check-ins configured.</div>'}
      </div>
      <div class="assistant-settings-actions">
        <button type="button" class="cal-btn" id="assistant-settings-cancel">Cancel</button>
        <button type="button" class="cal-btn cal-btn-primary" id="assistant-settings-save">Save</button>
      </div>
    </div>
  `;

  // ── Populate model/endpoint dropdowns ──
  const epSelect = body.querySelector('#assistant-endpoint');
  const modelSelect = body.querySelector('#assistant-model');
  _fetchEndpoints().then(endpoints => {
    let epHTML = '<option value="">(default)</option>';
    for (const ep of endpoints) {
      if (!ep.is_enabled) continue;
      const url = ep.base_url || '';
      const name = ep.name || url;
      const sel = (crew.endpoint_url && url.includes(crew.endpoint_url.replace('/v1', '').replace(/\/$/, ''))) ? ' selected' : '';
      epHTML += `<option value="${_esc(url)}"${sel}>${_esc(name)}</option>`;
    }
    epSelect.innerHTML = epHTML;
    // When endpoint changes, load its models
    epSelect.addEventListener('change', async () => {
      const url = epSelect.value;
      if (!url) { modelSelect.innerHTML = '<option value="">(default)</option>'; return; }
      const ep = endpoints.find(e => e.base_url === url);
      if (!ep) return;
      modelSelect.innerHTML = '<option value="">loading...</option>';
      try {
        const models = await _fetchJSON(`/api/model-endpoints/${ep.id}/models`);
        let mHTML = '';
        const modelIds = (models.models || models || []).map(m => typeof m === 'string' ? m : (m.id || m.name || '')).filter(Boolean);
        for (const mid of sortModelIds(modelIds)) {
          const sel = mid === crew.model ? ' selected' : '';
          mHTML += `<option value="${_esc(mid)}"${sel}>${_esc(mid.split('/').pop())}</option>`;
        }
        modelSelect.innerHTML = mHTML || '<option value="">(no models)</option>';
      } catch { modelSelect.innerHTML = '<option value="">(failed)</option>'; }
    });
    // Trigger initial model load if endpoint is pre-selected
    if (epSelect.value) epSelect.dispatchEvent(new Event('change'));
  });

  // ── Tool toggle buttons ──
  body.querySelector('#assistant-tools-all')?.addEventListener('click', () => {
    body.querySelectorAll('.assistant-tool-cb').forEach(cb => { cb.checked = true; });
  });
  body.querySelector('#assistant-tools-none')?.addEventListener('click', () => {
    body.querySelectorAll('.assistant-tool-cb').forEach(cb => { cb.checked = false; });
  });

  // ── Character picker — populate from presets + templates ──
  const charPick = body.querySelector('#assistant-character-pick');
  const personalityEl = body.querySelector('#assistant-personality');
  if (charPick && personalityEl) {
    (async () => {
      try {
        const [presetsRaw, templates] = await Promise.all([
          _fetchJSON('/api/presets').catch(() => ({})),
          _fetchJSON('/api/presets/templates').catch(() => []),
        ]);
        // Presets API returns a dict keyed by preset ID, not an array
        const allPresets = [];
        if (presetsRaw && typeof presetsRaw === 'object' && !Array.isArray(presetsRaw)) {
          for (const [key, val] of Object.entries(presetsRaw)) {
            if (val && typeof val === 'object' && val.system_prompt) {
              allPresets.push({ ...val, _key: key });
            }
          }
        } else if (Array.isArray(presetsRaw)) {
          allPresets.push(...presetsRaw);
        }
        const allTemplates = Array.isArray(templates) ? templates : [];
        let opts = '<option value="">-- pick from persona --</option>';
        if (allPresets.length) {
          opts += '<optgroup label="Presets">';
          for (const p of allPresets) {
            if (!p.system_prompt) continue;
            const name = p.character_name || p.name || p._key || 'Unnamed';
            opts += `<option value="preset:${_esc(p._key || p.name || '')}">${_esc(name)}</option>`;
          }
          opts += '</optgroup>';
        }
        if (allTemplates.length) {
          opts += '<optgroup label="Personas">';
          for (const t of allTemplates) {
            if (!t.system_prompt && !t.personality) continue;
            const name = t.character_name || t.name || 'Unnamed';
            opts += `<option value="template:${_esc(t.id || t.name || '')}">${_esc(name)}</option>`;
          }
          opts += '</optgroup>';
        }
        charPick.innerHTML = opts;
        charPick._presets = allPresets;
        charPick._templates = allTemplates;
      } catch {}
    })();
    charPick.addEventListener('change', () => {
      const val = charPick.value;
      if (!val) return;
      const [type, id] = val.split(':', 2);
      let prompt = '';
      let name = '';
      if (type === 'preset') {
        const p = (charPick._presets || []).find(x => (x._key || x.name || x.id) === id);
        if (p) { prompt = p.system_prompt || p.personality || ''; name = p.character_name || p.name || p._key || ''; }
      } else if (type === 'template') {
        const t = (charPick._templates || []).find(x => (x.id || x.name) === id);
        if (t) { prompt = t.system_prompt || t.personality || ''; name = t.character_name || t.name || ''; }
      }
      if (prompt) personalityEl.value = prompt;
      const nameEl = body.querySelector('#assistant-name');
      if (name && nameEl) nameEl.value = name;
      charPick.selectedIndex = 0;
    });
  }

  // ── Event wiring ──
  body.querySelector('#assistant-settings-cancel').addEventListener('click', _closeModal);
  body.querySelector('#assistant-settings-save').addEventListener('click', async () => {
    const selectedTools = [];
    body.querySelectorAll('.assistant-tool-cb:checked').forEach(cb => selectedTools.push(cb.value));
    const payload = {
      name: body.querySelector('#assistant-name').value.trim(),
      personality: body.querySelector('#assistant-personality').value,
      timezone: body.querySelector('#assistant-timezone').value || null,
      model: body.querySelector('#assistant-model').value || null,
      endpoint_url: body.querySelector('#assistant-endpoint').value || null,
      enabled_tools: selectedTools,
      check_ins: Array.from(body.querySelectorAll('.assistant-checkin-row')).map((row) => ({
        id: row.dataset.taskId,
        name: row.querySelector('.assistant-checkin-name').value.trim(),
        scheduled_time: row.querySelector('.assistant-checkin-time').value,
        prompt: row.querySelector('.assistant-checkin-prompt').value,
        enabled: row.querySelector('.assistant-checkin-enabled').checked,
      })),
    };
    try {
      await _saveSettings(payload);
      uiModule.showToast('Apollo settings saved');
      _closeModal();
    } catch (e) {
      console.error(e);
      uiModule.showToast('Save failed');
    }
  });
  body.querySelectorAll('.assistant-checkin-run').forEach((btn) => {
    btn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const row = btn.closest('.assistant-checkin-row');
      if (!row?.dataset.taskId) return;
      const taskId = row.dataset.taskId;
      btn.disabled = true;
      btn.textContent = 'Running...';
      await _runCheckInNow(taskId);
      _closeModal();
      // Poll until done, then navigate to assistant chat
      const sid = _cachedSettings?.crew?.session_id;
      const _poll = setInterval(async () => {
        try {
          const res = await fetch(`${API}/run-status/${encodeURIComponent(taskId)}`, { credentials: 'same-origin' });
          if (!res.ok) return;
          const data = await res.json();
          if (data.status === 'done' || data.status === 'error') {
            clearInterval(_poll);
            // Hard navigate to force full reload of the session
            if (sid) {
              window.location.href = window.location.pathname + '#' + sid;
              window.location.reload();
            }
          }
        } catch {}
      }, 2000);
      setTimeout(() => clearInterval(_poll), 90000);
    });
  });
}

export async function openAssistantSettings() {
  const modal = _ensureModalEl();
  modal.classList.remove('hidden');
  modal.style.display = 'flex';
  const body = modal.querySelector('#assistant-settings-body');
  body.innerHTML = '<div class="hwfit-loading">Loading…</div>';
  try {
    const [data, tzList] = await Promise.all([_getSettings(true), _listTimezones()]);
    _renderSettingsBody(body, data, tzList);
  } catch (e) {
    console.error(e);
    body.innerHTML = '<div style="padding:12px;opacity:0.6;">Could not load assistant settings.</div>';
  }
}

// `H02`. What stood here said: "Sidebar wiring removed — Assistant chat +
// settings now live as Activity / Settings tabs inside the Tasks modal (see
// tasks.js). The exports below are still used by tasks.js to surface those
// views."
//
// None of that was true. `tasks.js` has never imported this module, and the
// exports were used by nothing at all. The migration was described and never
// performed — and the description is why nobody noticed the entry point had
// gone: a reader checking whether the assistant was reachable found a sentence
// saying it had moved, and stopped looking.
//
// A comment asserting a state of the world is a claim, and this project has now
// found four of them false in one audit (`H01`'s three, and this). The door is
// the rail button wired in `_wireRailButton`; the gear is built when the
// assistant session becomes the open one.

// ── Chat-header affordances when the assistant session is active ───────────

async function _ensureHeaderAffordances(sessionId) {
  const door = _opening;
  const token = getSessionNavigationToken();
  const change = ++_sessionChange;
  // `B1542`. Asked at load and on every chat switch, and with the Assistant
  // switched off for this person or everyone each ask was a 403 (and, failing,
  // was never cached, so the next switch asked again).
  if (!(await toolPollMayAsk('assistant'))) return;
  const resolved = door?.token === token && !door.cleared && door.id === sessionId;
  let isApollo = false;
  let space;            // a space's id when this is that space's Apollo chat
  try {
    isApollo = resolved || (await _getSettings())?.crew?.session_id === sessionId;
    if (!isApollo) {
      // Each of the person's spaces has its own Apollo chat (Spaces, phase 3).
      const Sp = await import('./apolloSpaces.js');
      space = await Sp.spaceOfSession(sessionId);
      isApollo = space !== undefined;
    }
  } catch {
    return;
  }
  if (change !== _sessionChange || getSessionNavigationToken() !== token || getCurrentSessionId() !== sessionId) return;
  _markApolloChat(isApollo);
  // A chat that isn't Apollo's is where the Chat side of the switch goes back to.
  if (!isApollo) _noteChat(sessionId);
  if (!isApollo) return;
  // Apollo's own page (`apolloView.js`): its bar, pane, controls and empty
  // state. The bar holds the Space switcher, the pane button and the gear that
  // used to be mounted into a chat header this page does not have.
  // Its bar also holds New conversation and Earlier (`apolloConversations.js`).
  _apolloModules().then(([V, Cv, Sp]) => {
    if (change !== _sessionChange || getSessionNavigationToken() !== token || getCurrentSessionId() !== sessionId) return;
    Sp.noteSpace(space || null);
    V.enterApolloView({
      openSettings: openAssistantSettings,
      // Drop settings naming the previous chat before opening the new one.
      extraButtons: Cv.barButtons({ onFresh: () => { _cachedSettings = null; } }),
    });
  }).catch((e) => console.error('Apollo view failed:', e));
}

// Apollo's pane (`apolloPane.js`) shows only from the Apollo chat (the
// outline's first settled call): the workspace dock gets its tab
// (`html.apollo-chat`), and leaving the chat puts the generic page back.
function _markApolloChat(isApollo) {
  const root = document.documentElement;
  if (!root || !root.classList) return;
  const was = root.classList.contains('apollo-chat');
  root.classList.toggle('apollo-chat', isApollo);
  // Apollo's orb floats over the page while its chat is open (phase 6).
  if (isApollo || was) import('./apolloOrb.js').then((o) => o.setApolloChat(isApollo)).catch(() => {});
  if (!isApollo && was) _apolloModules().then(([V, Cv]) => {
    if (!root.classList.contains('apollo-chat')) {
      Cv.closeEarlier?.();
      V.leaveApolloView();
    }
  }).catch(() => {});
}

// `H02`. The gear appears when the assistant session becomes the open one,
// driven by an event rather than by a poll.
//
// What was here spun `setInterval` every second for two minutes on every page
// load, testing `window.sessionModule?.getActiveSession?.()?.id` — and
// **`getActiveSession` occurs exactly once in this repository, at that call
// site.** It is not among `sessionModule`'s exports; the real one is
// `getCurrentSessionId()`. The fallback,
// `document.body.dataset.activeSessionId`, is likewise referenced nowhere else
// and set by nothing. So both branches were dead, the gear was never built, and
// the only observable effect of the whole mechanism was 120 wasted ticks per
// load.
function _watchForAssistantActivation() {
  document.addEventListener('pantheon:session-changed', (ev) => {
    const sessionId = ev?.detail?.sessionId;
    if (sessionId) _ensureHeaderAffordances(sessionId);
  });
  // `B3011`. A message moved between an agent and Apollo: the chat on screen,
  // when it is one of the two, is read again and picks up what runs there now.
  document.addEventListener('pantheon:passback', (ev) => {
    const { act, session, from_session: from } = ev?.detail || {};
    const open = window.sessionModule?.getCurrentSessionId?.();
    if (act === 'open') { if (session) selectSession(session); return; }
    if (open && (open === session || open === from)) selectSession(open);
  });
  // New chat, delete and archive clear the open chat without changing to
  // another one, so `session-changed` never fired and Apollo's page stayed up
  // over the chat (owner's test, 2026-11-24: "no way to leave apollo mode").
  document.addEventListener('pantheon:session-cleared', () => {
    _sessionChange++;
    if (_opening) _opening.cleared = true;
    _markApolloChat(false);
  });
  // And once at boot, for a reload that lands directly on the assistant
  // session — the event fires on a CHANGE and there is none on first paint.
  const current = window.sessionModule?.getCurrentSessionId?.();
  if (current) _ensureHeaderAffordances(current);
}

// ── Chat or Apollo (`modeSwitch.js`) ──────────────────────────────────────
//
// Pantheon serves both: the chat, which can call agents, and Apollo, the
// partner that runs the work. The switch at the end of the chat's top bar
// moves between them. Chat goes back to the last chat that wasn't Apollo's,
// or to a new one when there isn't one to go back to.

function _noteChat(sessionId) {
  try { localStorage.setItem(LAST_CHAT_KEY, String(sessionId)); } catch { /* private window */ }
}

function _lastChat() {
  try { return localStorage.getItem(LAST_CHAT_KEY); } catch { return null; }
}

async function _backToChat() {
  let S = null;
  try { S = await import('./sessions.js'); } catch { /* no chat list: a new chat below */ }
  const id = _lastChat();
  const there = id && S?.getSessions?.().some((s) => String(s.id) === id && !s.archived);
  if (there) {
    await S.selectSession(id);
    return;
  }
  _markApolloChat(false);
  (document.getElementById('rail-new-session') || document.getElementById('sidebar-new-chat-btn'))?.click();
}

async function _mountModeSwitch() {
  if (!(await toolPollMayAsk('assistant'))) return;   // Apollo off for this person: no switch
  try {
    const M = await import('./modeSwitch.js');
    _modeSwitch = M.mountModeSwitch({ toChat: _backToChat, toApollo: () => openAssistantChat() });
    if (_modeSwitch && !globalThis.navigator?.connection?.saveData) {
      globalThis.requestIdleCallback?.(_prepareApollo);
    }
  } catch (e) {
    console.error('Mode switch failed:', e);
  }
}

// ── The door (`H02`) ───────────────────────────────────────────────────────
//
// `openAssistantChat()` had **zero callers repo-wide**. 475 lines of frontend
// and six live routes — personality, timezone, endpoint, model, a grouped tool
// allow-list and three daily check-ins — behind a function nothing invoked.
//
// The comment where the sidebar wiring used to be says the views "now live as
// Activity / Settings tabs inside the Tasks modal (see tasks.js)". They do not:
// `tasks.js` never imports this module. That migration was described and never
// performed, which is why the entry point was removed and nothing replaced it.
// `B1044`. The rail is `display: none` whenever the sidebar is open — the
// default on a desktop — so a person who never collapses it never saw the
// rail's door. The Assistant gets the pair every tool has: its row in the
// sidebar's Tools, and the rail button. Both are wired here, to the same
// chat, rather than the rail pressing the row through `app.js:_railToolMap`:
// the rail's own wiring is `H02`'s, and a second route to it would open the
// chat twice.
function _wireDoor(id) {
  const btn = document.getElementById(id);
  if (!btn || btn.dataset.assistantWired === '1') return;
  btn.dataset.assistantWired = '1';
  btn.addEventListener('click', () => { openAssistantChat(); });
}

function _wireRailButton() {
  _wireDoor('rail-assistant');
  _wireDoor('tool-assistant-btn');
}

// ── Boot ───────────────────────────────────────────────────────────────────

function _boot() {
  _wireRailButton();
  _watchForAssistantActivation();
  _mountModeSwitch();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', _boot);
} else {
  _boot();
}

const assistantModule = {
  openAssistantChat,
  openAssistantSettings,
};

export default assistantModule;
